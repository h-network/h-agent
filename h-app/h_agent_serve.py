# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Loopback HTTP facade for a single h-agent run --session conversation."""

from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import json
from pathlib import Path
import re
import subprocess
import threading
import time

from h_agent_context import _validate_name


START_TIMEOUT = 10
MAX_BODY = 64 * 1024
MAX_RUNS = 4
MAX_EVENTS = 512
MAX_REPLAY = 4 * 1024 * 1024
LAUNCHER = str(Path(__file__).resolve().with_name("h-agent"))


class Run:
    def __init__(self, server, prompt):
        self.server = server
        self.run_id = self.result = None
        self.events = deque()
        self.size = 0
        self.sequence = 0
        self.worker = threading.Thread(target=self.read, args=(prompt,))
        self.process = subprocess.Popen(
            [LAUNCHER, "run", server.provider, "--session", server.session, "--stream", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=server.child_env, start_new_session=True)

    def publish(self, event):
        # Called with the server condition held. Never wait for subscribers.
        line = json.dumps(event, separators=(",", ":")).encode()
        self.sequence = event["sequence"]
        self.events.append(line)
        self.size += len(line)
        while len(self.events) > MAX_EVENTS or (self.size > MAX_REPLAY and len(self.events) > 1):
            self.size -= len(self.events.popleft())
        self.server.changed.notify_all()

    def read(self, prompt):
        server = self.server
        started = time.monotonic()
        terminal = None
        try:
            with self.process.stdin as pipe:
                pipe.write(prompt)
            for line in self.process.stdout:
                event = json.loads(line)
                if (event["sequence"] != self.sequence + 1 or event["provider"] != server.provider
                        or (self.run_id and event["run_id"] != self.run_id)):
                    raise ValueError
                with server.changed:
                    if not self.run_id:
                        if event["type"] != "run.started":
                            raise ValueError
                        self.run_id = event["run_id"]
                        server.runs[self.run_id] = self
                        if len(server.runs) > MAX_RUNS:
                            del server.runs[next(iter(server.runs))]
                    elif event["type"] in ("run.completed", "run.failed", "run.cancelled"):
                        terminal = event
                        break
                    self.publish(event)
        except (OSError, ValueError, KeyError, TypeError):
            self.process.terminate()
        finally:
            self.process.stdout.close()
            self.process.wait()
            with server.changed:
                if self.run_id:
                    self.result = terminal or {
                        "run_id": self.run_id, "provider": server.provider,
                        "sequence": self.sequence + 1, "type": "run.failed", "status": "failed",
                        "duration_ms": int((time.monotonic() - started) * 1000),
                        "error": {"code": "runner_failed", "message": "The runner stopped unexpectedly."}}
                    self.publish(self.result)
                server.active = None
                server.changed.notify_all()

    def snapshot(self):
        if self.result is None:
            return {"run_id": self.run_id, "status": "running"}
        return {"run_id": self.run_id, "status": self.result["status"], "result": self.result}


class Server(ThreadingHTTPServer):
    def __init__(self, session, port, token, child_env):
        _validate_name(session)
        self.session = session
        self.provider = child_env.get("AGENT_CLI") or "claude"
        if self.provider not in ("claude", "codex", "agy", "grok"):
            raise ValueError("invalid AGENT_CLI")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("invalid port")
        if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
            raise ValueError("invalid service token")
        self.authorization = "Bearer " + token
        self.child_env = child_env.copy()
        for key in ("H_AGENT_SERVE_TOKEN", "BACKEND_URL", "BACKEND_TOKEN", "TELEGRAM_BOT_TOKEN",
                    "TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_API_BASE"):
            self.child_env.pop(key, None)
        self.changed = threading.Condition()
        self.runs = {}
        self.active = None
        self.closing = False
        super().__init__(("127.0.0.1", port), Handler)

    def start(self, prompt):
        with self.changed:
            if self.closing:
                return 503, "stopping"
            if self.active:
                return 409, "busy"
            try:
                run = Run(self, prompt)
            except OSError:
                return 503, "runner_unavailable"
            self.active = run
            run.worker.start()
            # run.started carries the ID used for the durable row. Another
            # process may hold this session's lock before the ID is emitted.
            if not self.changed.wait_for(lambda: run.run_id or self.active is not run, START_TIMEOUT):
                run.process.terminate()
                return 503, "startup_timeout"
            if not run.run_id:
                return 503, "runner_unavailable"
            return 202, {"run_id": run.run_id, "status": "running"}

    def server_close(self):
        with self.changed:
            self.closing = True
            active = self.active
            if active:
                active.process.terminate()
        if active:
            active.worker.join()
        super().server_close()


def create_server(session, port, token, child_env):
    return Server(session, port, token, child_env)


def unique_object(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError
    return dict(pairs)


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass  # URLs and native diagnostics can contain sensitive text.

    def reply(self, status, value):
        if isinstance(value, str):
            value = {"error": {"code": value}}
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def events(self, run, after):
        condition = self.server.changed
        with condition:
            stale = after < run.sequence - len(run.events)
        if stale:
            return self.reply(410, "replay_expired")
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        while True:
            with condition:
                if after < run.sequence - len(run.events):
                    return  # A slow reader can reconnect or poll the result.
                if after < run.sequence:
                    line = run.events[after - run.sequence]
                    after += 1
                elif run.result:
                    return
                else:
                    if condition.wait(10):
                        continue
                    line = None
            if line is None:
                self.wfile.write(b": keepalive\n\n")
            else:
                self.wfile.write(b"id: %d\ndata: %s\n\n" % (after, line))

    def dispatch(self):
        server = self.server
        get = self.command == "GET"
        if get and self.path == "/healthz":
            return self.reply(200, {"ok": True})
        auth = self.headers.get_all("Authorization", [])
        if len(auth) != 1 or not auth[0].isascii() or not hmac.compare_digest(auth[0], server.authorization):
            return self.reply(401, "unauthorized")
        if self.command not in ("GET", "POST"):
            return self.reply(405, "method_not_allowed")
        if get and self.path == "/api/v1/capabilities":
            return self.reply(200, {"session": server.session, "provider": server.provider})
        if not get:
            sizes = self.headers.get_all("Content-Length", ["0"])
            if ("Transfer-Encoding" in self.headers or len(sizes) != 1
                    or not re.fullmatch("[0-9]+", sizes[0])):
                return self.reply(400, "invalid_body")
            if len(sizes[0]) > 10 or int(sizes[0]) > MAX_BODY:
                return self.reply(413, "body_too_large")
            size = int(sizes[0])
            if self.path == "/api/v1/runs":
                if self.headers.get_content_type() != "application/json":
                    return self.reply(415, "expected_json")
                body = self.rfile.read(size)
                try:
                    data = json.loads(body.decode(), object_pairs_hook=unique_object)
                    if (len(body) != size or not isinstance(data, dict) or set(data) != {"prompt"}
                            or not isinstance(data["prompt"], str) or not data["prompt"].strip()
                            or "\0" in data["prompt"]):
                        raise ValueError
                    prompt = data["prompt"].encode()
                except (ValueError, RecursionError):
                    return self.reply(400, "invalid_prompt")
                return self.reply(*server.start(prompt))
            if size:
                return self.reply(400, "invalid_body")
        path, sep, query = self.path.partition("?")
        match = re.fullmatch(r"/api/v1/runs/([0-9a-f]{32})(/cancel|/events)?", path)
        if not match:
            return self.reply(404, "not_found")
        run_id, action = match.groups()
        if sep and (action != "/events" or not re.fullmatch("after=[0-9]{1,18}", query)):
            return self.reply(400, "invalid_query")
        with server.changed:
            run = server.runs.get(run_id)
            if not run:
                reply = 404, "not_found"
            elif get and not action:
                reply = 200, run.snapshot()
            elif not get and action == "/cancel":
                if run.result:
                    reply = 409, "finished"
                else:
                    run.process.terminate()
                    reply = 202, run.snapshot()
            elif get and action == "/events":
                reply = None
            else:
                reply = 404, "not_found"
        if reply:
            return self.reply(*reply)
        return self.events(run, int(query[6:] or 0))

    def do_GET(self):
        try:
            self.dispatch()
        except (ConnectionError, TimeoutError):
            pass

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET
