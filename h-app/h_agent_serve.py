# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""HTTP facade for one agent and its scoped conversations."""

from collections import deque
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import hmac
import ipaddress
import json
from pathlib import Path
import re
import socket
import ssl
import subprocess
import threading
import time
from urllib.parse import parse_qsl, unquote

from h_agent_context import ServedSessions, TurnNotFound, _external, _validate_name
from h_agent_messages import BATCH_SIZE, prompt_text
from h_agent_serve_options import Launch, RequestError, capabilities, manage, selectors


HANDSHAKE_TIMEOUT = 5
START_TIMEOUT = 8
MAX_BODY = 128 * 1024
MAX_PROMPT = 64 * 1024
HISTORY = {
    "turns": {"default": 3, "max": 64},
    "budget_bytes": {"default": 30720, "max": 1048576},
    "age_seconds": {"default": None, "max": 999999999 * 86400},
}
SELECTORS = {"provider", "model", "effort", "profile", "account"}
LIMIT_FLAGS = {"history_turns": "--history-turns", "history_budget_bytes": "--history-bytes",
               "history_age": "--history-age"}
MAX_RUNS = 4
MAX_KEY = 128
MAX_EVENTS = 512
MAX_REPLAY = 4 * 1024 * 1024
LAUNCHER = str(Path(__file__).resolve().with_name("h-agent"))


class Run:
    def __init__(self, server, launch, provider, submission):
        self.provider = provider
        self.submission = submission
        self.server = server
        self.run_id = self.result = None
        self.events = deque()
        self.size = 0
        self.sequence = 0
        self.worker = threading.Thread(target=self.read, args=(launch.stdin_bytes,))
        self.process = subprocess.Popen(
            launch.argv,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=launch.env, start_new_session=True)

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
                if (event["sequence"] != self.sequence + 1
                        or (self.provider and event["provider"] != self.provider)
                        or (self.run_id and event["run_id"] != self.run_id)):
                    raise ValueError
                with server.changed:
                    if not self.run_id:
                        if (event["type"] != "run.started" or not re.fullmatch("[0-9a-f]{32}", event["run_id"])
                                or event["run_id"] in server.runs):
                            raise ValueError
                        self.provider = event["provider"]
                        if not self.provider:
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
                        "run_id": self.run_id, "provider": self.provider,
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


def _authorization(token):
    if not isinstance(token, str) or not re.fullmatch(r"[!-~]+", token):
        raise ValueError("invalid service token")
    return "Bearer " + token


class Server(ThreadingHTTPServer):
    def __init__(self, session, port, token, child_env, bind="127.0.0.1", tls_context=None):
        _validate_name(session)
        self.session = session
        self.provider = child_env.get("AGENT_CLI") or "claude"
        if self.provider not in ("claude", "codex", "agy", "grok"):
            raise ValueError("invalid AGENT_CLI")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("invalid port")
        address = ipaddress.IPv4Address(bind)
        if tls_context is None and not address.is_loopback:
            raise ValueError("non-loopback listeners require TLS")
        if tls_context is not None and not isinstance(tls_context, ssl.SSLContext):
            raise ValueError("invalid TLS context")
        self.tls_context = tls_context
        self.handshakes = set()
        self.agent = self
        self.authorization = _authorization(token)
        self.pairing = None
        self.child_env = child_env.copy()
        for key in ("H_AGENT_SERVE_TOKEN", "BACKEND_URL", "BACKEND_TOKEN", "TELEGRAM_BOT_TOKEN",
                    "TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_API_BASE", "H_UI_WEB_BIND",
                    "H_UI_WEB_LAUNCH_TOKEN", "_H_AGENT_SESSION_SCOPE"):
            self.child_env.pop(key, None)
        self.sessions = ServedSessions(self.child_env.get("HOME"), session)
        self.changed = threading.Condition()
        self.runs = {}
        self.active = None
        self.closing = False
        super().__init__((str(address), port), Handler)

    def finish_request(self, request, client_address):
        # ThreadingHTTPServer calls this in the worker, never in accept().
        if self.tls_context is None:
            return super().finish_request(request, client_address)
        try:
            with self.tls_context.wrap_socket(request, server_side=True,
                                              do_handshake_on_connect=False) as conn:
                conn.settimeout(HANDSHAKE_TIMEOUT)
                with self.changed:
                    if self.closing:
                        return
                    self.handshakes.add(conn)
                try:
                    conn.do_handshake()
                finally:
                    with self.changed:
                        self.handshakes.remove(conn)
                if self.closing:
                    return
                super().finish_request(conn, client_address)
                # Send FIN before close even when an early 401 left unread input.
                conn.shutdown(socket.SHUT_WR)
        except OSError:
            # Failed handshake, timeout or disconnect. Never retry as HTTP.
            return

    def loopback_listener(self, token, port=0):
        """Share agent state with the local client, keeping auth listener-specific."""
        authorization = _authorization(token)
        if hmac.compare_digest(authorization, self.authorization):
            raise ValueError("loopback listener requires a distinct token")
        if type(port) is not int or not 0 <= port <= 65535:
            raise ValueError("invalid port")
        listener = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        listener.agent = self
        listener.authorization = authorization
        return listener

    def admission(self, run, *, owner):
        # Only the launching request can time out the worker. A retry may
        # arrive while another process still holds this session's lock.
        if not self.changed.wait_for(lambda: run.run_id or self.active is not run, START_TIMEOUT):
            if owner:
                run.process.terminate()
            return 503, "startup_timeout"
        if not run.run_id:
            return 503, "runner_unavailable"
        return 202, {"run_id": run.run_id, "status": "running"}

    def replay(self, submission):
        # Caller holds changed. The active job reserves the key even before
        # run.started. Afterwards the job cache also bounds the key lifetime.
        if submission:
            for run in (self.active, *self.runs.values()):
                if run and run.submission and run.submission[0] == submission[0]:
                    if run.submission[1] != submission[1]:
                        return 409, "idempotency_conflict"
                    return self.admission(run, owner=False)
        return None

    def start(self, launch, provider=None, submission=None):
        with self.changed:
            if self.closing:
                return 503, "stopping"
            # Recheck under the admission lock after selector resolution.
            previous = self.replay(submission)
            if previous:
                return previous
            if self.active:
                return 409, "busy"
            try:
                run = Run(self, launch, provider, submission)
            except OSError:
                return 503, "runner_unavailable"
            self.active = run
            run.worker.start()
            return self.admission(run, owner=True)

    def server_close(self):
        with self.changed:
            self.closing = True
            for conn in self.handshakes:
                try:
                    socket.socket.shutdown(conn, socket.SHUT_RDWR)
                except OSError:
                    pass
            active = self.active
            if active:
                active.process.terminate()
        if active:
            active.worker.join()
        super().server_close()


def create_server(session, port, token, child_env, bind="127.0.0.1", tls_context=None):
    return Server(session, port, token, child_env, bind, tls_context)


def unique_object(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError
    return dict(pairs)


def submission_key(headers, authorization, data):
    keys = headers.get_all("Idempotency-Key", [])
    if not keys:
        return None
    if len(keys) != 1 or not re.fullmatch(r"[a-zA-Z0-9._:-]{1,%d}" % MAX_KEY, keys[0]):
        raise RequestError(400, "invalid_idempotency_key")
    # Keep neither the bearer nor a second copy of the prompt on the job.
    scoped = sha256((authorization + "\0" + keys[0]).encode()).digest()
    body = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return scoped, sha256(body.encode()).digest()


def prompt_run(server, data, submission=None):
    if submission:
        # Profiles and accounts may have changed since the original run.
        with server.changed:
            previous = server.replay(submission)
            if previous:
                return previous
    if data.keys() - SELECTORS - LIMIT_FLAGS.keys() - {"prompt", "messages", "conversation_id", "store", "history"}:
        raise ValueError
    try:
        prompt = prompt_text(data)
        stdin = prompt.encode()
    except ValueError:
        raise RequestError(400, "invalid_prompt") from None
    if len(stdin) > MAX_PROMPT:
        raise RequestError(413, "prompt_too_large")

    external = "history" in data
    store = data.get("store", not external)
    if type(store) is not bool or (external and store) or (not store and "conversation_id" in data):
        raise ValueError
    args = []
    for key, flag in LIMIT_FLAGS.items():
        if key not in data:
            continue
        value = data[key]
        if not (external or store):
            raise ValueError
        if key == "history_age":
            if not ((type(value) is int and value == 0) or
                    (isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,8}[smhd]", value))):
                raise ValueError
        elif type(value) is not int or not 0 <= value <= HISTORY[key[len("history_"):]]["max"]:
            raise ValueError
        args.extend([flag, str(value)])

    scope = None
    if external:
        stdin = json.dumps({"prompt": prompt, "history": data["history"]}, ensure_ascii=False).encode()
        _external(stdin, data.get("history_age", 0) not in (0, "0"))
        args.extend(["--input-format", "json"])
    elif store:
        name = data.get("conversation_id", server.session)
        scope = server.sessions.scope(name)
        args.extend(["--session", name])

    selected = {k: data[k] for k in SELECTORS if k in data}
    provider, extra, env = selectors(selected, server.child_env.copy())
    env = {k: v for k, v in env.items() if not k.startswith("H_AGENT_SERVE_")}
    if scope:
        env["_H_AGENT_SESSION_SCOPE"] = scope
    argv = [LAUNCHER, "run", provider, *extra, *args, "--stream", "-"]
    return server.start(Launch(argv, env, stdin), provider, submission)


def session_request(store, method, match, data):
    name, action = match.groups()
    if name is None and method == "GET":
        if data:
            raise ValueError
        return 200, {"sessions": store.names()}
    if not name:
        raise RequestError(404, "not_found")
    name = unquote(name, errors="strict")
    _validate_name(name)
    if method == "GET" and action == "history":
        limit = data.get("limit", "20")
        if data.keys() - {"limit", "before"} or not re.fullmatch("[1-9][0-9]?|100", limit):
            raise ValueError
        try:
            return 200, store.history(name, int(limit), data.get("before"))
        except ValueError:
            raise RequestError(400, "invalid_cursor") from None
        except OverflowError:
            raise RequestError(413, "exchange_too_large") from None
    if method == "DELETE" and not action:
        if data:
            raise ValueError
        store.forget(name)
        return 200, {"forgotten": name}
    if method == "POST" and action in ("rename", "fork"):
        allowed = {"conversation_id"}
        if action == "fork":
            allowed.update(("turn", "run_id"))
        if "conversation_id" not in data or data.keys() - allowed or None in data.values():
            raise ValueError
        target = data["conversation_id"]
        store.transfer(name, target, copy=action == "fork", turn=data.get("turn"), run_id=data.get("run_id"))
        return 200, {"conversation_id": target}
    raise RequestError(404, "not_found")


class Handler(BaseHTTPRequestHandler):
    timeout = 15
    device = None

    def log_message(self, *args):
        pass  # URLs and native diagnostics can contain sensitive text.

    def reply(self, status, value):
        if isinstance(value, str):
            value = {"error": {"code": value}}
        body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def events(self, run, after):
        condition = self.server.agent.changed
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
                if self.device and self.connection not in self.server.pairing.connections:
                    return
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

    def parameters(self, path, query):
        if self.command == "GET":
            try:
                return unique_object(parse_qsl(query, strict_parsing=True, keep_blank_values=True,
                                               max_num_fields=16, errors="strict"))
            except ValueError:
                raise RequestError(400, "invalid_query") from None
        if query:
            raise RequestError(400, "invalid_query")
        sizes = self.headers.get_all("Content-Length", ["0"])
        if ("Transfer-Encoding" in self.headers or len(sizes) != 1
                or not re.fullmatch("[0-9]+", sizes[0])):
            raise RequestError(400, "invalid_body")
        if len(sizes[0]) > 10 or int(sizes[0]) > MAX_BODY:
            raise RequestError(413, "body_too_large")
        size = int(sizes[0])
        if path == "/api/v1/pair" and size > 1024:
            raise RequestError(413, "body_too_large")
        if not size and path != "/api/v1/runs":
            return {}
        if re.fullmatch(r"/api/v1/runs/[0-9a-f]{32}/cancel", path):
            raise RequestError(400, "invalid_body")
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "expected_json")
        body = self.rfile.read(size)
        data = json.loads(body.decode(), object_pairs_hook=unique_object)
        if len(body) != size or not isinstance(data, dict):
            raise ValueError
        # Reject lone surrogate escapes and non-JSON numbers before dispatch.
        json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        return data

    def job(self, match, data):
        run_id, action = match.groups()
        get = self.command == "GET"
        if get and action == "/events":
            after = data.get("after", self.headers.get("Last-Event-ID", "0"))
            if data.keys() - {"after"} or not re.fullmatch("[0-9]{1,18}", after):
                raise RequestError(400, "invalid_query")
        elif data:
            raise RequestError(400, "invalid_query" if get else "invalid_body")
        with self.server.agent.changed:
            run = self.server.agent.runs.get(run_id)
            if not run or (self.device and run.provider == "h-agent"):
                return 404, "not_found"
            if get and not action:
                return 200, run.snapshot()
            if self.command == "POST" and action == "/cancel":
                if run.result:
                    return 409, "finished"
                run.process.terminate()
                return 202, run.snapshot()
            if not get or action != "/events":
                return 404, "not_found"
        return self.events(run, int(after))

    def dispatch(self):
        server = self.server.agent
        if self.command == "GET" and self.path == "/healthz":
            return 200, {"ok": True}
        pairing = getattr(self.server, "pairing", None)
        if self.command == "POST" and self.path == "/api/v1/pair":
            if self.server is not server or server.tls_context is None:
                return 404, "not_found"
            if not pairing:
                return 503, "pairing_unavailable"
            return pairing.redeem(self.parameters(self.path, ""))
        auth = self.headers.get_all("Authorization", [])
        if len(auth) != 1 or not auth[0].isascii():
            return 401, "unauthorized"
        if not hmac.compare_digest(auth[0], self.server.authorization):
            self.device = pairing.attach(auth[0], self.connection) if pairing else None
            if not self.device:
                return 401, "unauthorized"
        if self.command not in ("GET", "POST", "DELETE"):
            return 405, "method_not_allowed"
        path, _, query = self.path.partition("?")
        data = self.parameters(path, query)
        env = server.child_env.copy()
        if self.device:
            with server.changed:
                if self.connection not in pairing.connections:
                    return 401, "unauthorized"
            env["H_AGENT_SERVE_MANAGE"] = ""
        if self.command == "GET" and path == "/api/v1/capabilities":
            if data:
                raise ValueError
            return 200, {**capabilities(env), "session": server.session,
                         "provider": server.provider, "limits": {
                             "messages": BATCH_SIZE, "prompt_bytes": MAX_PROMPT, "body_bytes": MAX_BODY,
                             "idempotency_key_bytes": MAX_KEY, "history": HISTORY}}
        if self.command == "POST" and path == "/api/v1/runs":
            return prompt_run(server, data, submission_key(self.headers, auth[0], data))
        match = re.fullmatch(r"/api/v1/runs/([0-9a-f]{32})(/cancel|/events)?", path)
        if match:
            return self.job(match, data)
        match = re.fullmatch(r"/api/v1/sessions(?:/([^/]+)(?:/(history|rename|fork))?)?", path)
        if match:
            try:
                return session_request(server.sessions, self.command, match, data)
            except BlockingIOError:
                return 409, "busy"
            except FileExistsError:
                return 409, "session_exists"
            except TurnNotFound:
                return 404, "turn_not_found"
            except FileNotFoundError:
                return 404, "not_found"
            except OSError:
                return 503, "history_unavailable"
        action = manage(self.command, path, data, env)
        if isinstance(action, Launch):
            return server.start(action)
        return action or (404, "not_found")

    def do_GET(self):
        try:
            try:
                result = self.dispatch()
            except RequestError as exc:
                result = exc.status, exc.code
            except (ValueError, RecursionError):
                result = 400, "invalid_request"
            if result is not None:  # SSE writes its own headers and frames.
                self.reply(*result)
        except (ConnectionError, TimeoutError, ssl.SSLError):
            pass
        finally:
            if self.device:
                self.server.pairing.detach(self.connection)
                self.device = None

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_GET
