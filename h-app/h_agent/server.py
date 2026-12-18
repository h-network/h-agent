# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Loopback HTTP interface for h-agent serve."""

import argparse
import hashlib
import json
import os
import re
import signal
import sys
import threading
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, unquote

from . import history, profiles, sessions
from .history import unique
from .jobs import Jobs, Problem
from .policy import ACCOUNT, MODEL, PROFILE, Policy
from .runner import EFFORTS

TOKEN_ENV = "H_AGENT_SERVE_TOKENS"
TOKEN = r"[A-Za-z0-9._~+/-]{32,512}={0,2}"
ROUTE = re.compile(r"/runs/([a-f0-9]{32})(?:/(cancel|events))?")


def credentials(raw):
    mapping = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(mapping, dict) or not mapping:
        raise ValueError
    callers = {}
    for token, scope in mapping.items():
        if not (re.fullmatch(TOKEN, token) and isinstance(scope, str)
                and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", scope)):
            raise ValueError
        callers[hashlib.sha256(token.encode()).digest()] = scope
    return callers


def validate(data, *, v1=False):
    allowed = {"provider", "conversation_id", "prompt", "model", "effort"} | history.FIELDS
    if v1:
        allowed |= {"account", "profile"}
    if not isinstance(data, dict) or data.keys() - allowed or (v1 and None in data.values()):
        raise ValueError
    for key, pattern in (("account", ACCOUNT), ("profile", PROFILE)):
        if key in data and (not isinstance(data[key], str) or not pattern.fullmatch(data[key])):
            raise ValueError
    provider = data.get("provider")
    sessions.filename(data.get("conversation_id"))
    history.options(data)
    prompt = data.get("prompt")
    model = data.setdefault("model", None)
    effort = data.setdefault("effort", None)
    if not isinstance(provider, str) or provider not in EFFORTS:
        raise ValueError
    if not isinstance(prompt, str) or not prompt.strip() or "\0" in prompt:
        raise ValueError
    if len(prompt.encode()) > 65536:
        raise Problem(413, "prompt_too_large")
    if model is not None and not (isinstance(model, str) and MODEL.fullmatch(model)):
        raise ValueError
    if effort is not None and (not isinstance(effort, str) or effort not in EFFORTS[provider]):
        raise ValueError
    return data


def history_page(name, scope, query):
    params = unique(parse_qsl(query, keep_blank_values=True, strict_parsing=True,
                              max_num_fields=2, errors="strict"))
    if params.keys() - {"limit", "before"}:
        raise ValueError
    if "limit" in params:
        if not re.fullmatch(r"[1-9][0-9]{0,2}", params["limit"]):
            raise ValueError
        params["limit"] = int(params["limit"])
        if params["limit"] > 100:
            raise ValueError
    if "before" in params and not params["before"]:
        raise Problem(400, "invalid_cursor")
    try:
        return sessions.history_page(name, scope, **params)
    except sessions.InvalidCursorError:
        raise Problem(400, "invalid_cursor") from None
    except sessions.ExchangeTooLargeError:
        raise Problem(413, "exchange_too_large") from None


class Handler(BaseHTTPRequestHandler):
    timeout = 15

    def log_message(self, *args):
        pass

    def send_error(self, code, message=None, explain=None):
        self.reply(code, {"error": "invalid_request"})

    def headers_for(self, code, mime, size=None):
        self.send_response(code)
        self.send_header("Content-Type", mime)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if code == 401:
            self.send_header("WWW-Authenticate", "Bearer")
        if size is not None:
            self.send_header("Content-Length", str(size))
        self.end_headers()

    def reply(self, code, obj, *, compact=False):
        data = json.dumps(obj, ensure_ascii=not compact, separators=(",", ":")).encode()
        self.headers_for(code, "application/json", len(data))
        self.wfile.write(data)

    def single(self, name, default=""):
        values = self.headers.get_all(name, [])
        if len(values) > 1:
            raise ValueError
        return values[0] if values else default

    def submission(self, v1):
        self.single("Content-Type")
        if self.headers.get_content_type() != "application/json":
            raise Problem(415, "expected_json")
        length = self.single("Content-Length")
        if not re.fullmatch("[0-9]{1,10}", length):
            raise ValueError
        if int(length) > 131072:
            raise Problem(413, "body_too_large")
        body = self.rfile.read(int(length))
        if len(body) != int(length):
            raise ValueError
        return validate(json.loads(body.decode(), object_pairs_hook=unique), v1=v1)

    def route(self):
        if self.command == "GET" and self.path == "/healthz":
            return self.reply(200, {"status": "ok"})
        match = re.fullmatch("(?i:Bearer) (" + TOKEN + ")", self.single("Authorization"))
        if not match:
            raise Problem(401, "unauthorized")
        owner = hashlib.sha256(match[1].encode()).digest()
        scope = self.server.callers.get(owner)
        if scope is None:
            raise Problem(401, "unauthorized")
        if "Transfer-Encoding" in self.headers:
            raise ValueError
        jobs = self.server.jobs
        path, sep, query = self.path.partition("?")
        v1 = path.startswith("/api/v1/")
        if not path.startswith("/api/"):
            raise Problem(404, "not_found")
        path = path.removeprefix("/api/v1" if v1 else "/api")
        if v1 and not sep and self.command == "GET" and path == "/capabilities":
            return self.reply(200, self.server.policy.capabilities(scope))
        if not sep and self.command == "POST" and path == "/runs":
            key = self.single("Idempotency-Key", None)
            if key is not None and not re.fullmatch("[!-~]{1,128}", key):
                raise ValueError
            params = self.submission(v1)
            return self.reply(202, jobs.submit(owner, scope, key, params, legacy=not v1))

        if path == "/sessions" or path.startswith("/sessions/"):
            return self.session_request(scope, path, sep, query, v1)
        match = ROUTE.fullmatch(path)
        if not match:
            raise Problem(404, "not_found")
        rid, action = match.groups()
        with jobs.changed:
            run = jobs.runs.get(rid)
            if not run or run.owner != owner:
                raise Problem(404, "not_found")
            state = run.snapshot()
        if action == "events" and self.command == "GET":
            if sep:
                value = query[6:] if query.startswith("after=") else ""
            else:
                value = self.single("Last-Event-ID", "0")
            if not re.fullmatch("[0-9]{1,18}", value):
                raise Problem(400, "invalid_cursor" if v1 else "invalid_request")
            if not self.server.viewers.acquire(False):
                raise Problem(429, "busy")
            try:
                return self.stream(run, int(value))
            finally:
                self.server.viewers.release()
        if not sep and action == "cancel" and self.command == "POST":
            state = jobs.cancel(run)
            return self.reply(200 if "result" in state else 202, state)
        if not sep and not action and self.command == "GET":
            return self.reply(200, state)
        raise Problem(404, "not_found")

    def session_request(self, scope, path, sep, query, v1):
        try:
            if not sep and self.command == "GET" and path == "/sessions":
                return self.reply(200, {"sessions": sessions.names(scope)})
            match = re.fullmatch(r"/sessions/([^/]+)(/history)?", path)
            if not match:
                raise Problem(404, "not_found")
            if re.search(r"%(?![0-9a-fA-F]{2})", match[1]):
                raise ValueError
            name = unquote(match[1], errors="strict")
            sessions.filename(name)
            if v1 and match[2] and self.command == "GET":
                return self.reply(200, history_page(name, scope, query), compact=True)
            if not sep and not match[2] and self.command == "DELETE":
                with self.server.jobs.deleting_session(scope, name) if v1 else nullcontext():
                    sessions.forget(name, scope)
                return self.reply(200, {"forgotten": name})
        except BlockingIOError:
            raise Problem(409, "session_busy") from None
        except FileNotFoundError:
            raise Problem(404, "not_found") from None
        except OSError:
            raise Problem(503, "history_unavailable") from None
        raise Problem(404, "not_found")

    def stream(self, run, cursor):
        changed = self.server.jobs.changed
        with changed:
            run.check_cursor(cursor)
        self.headers_for(200, "text/event-stream")
        while True:
            with changed:
                changed.wait_for(lambda: run.sequence > cursor or run.result, timeout=10)
                index = cursor - (run.sequence - len(run.events))
                if index < 0:
                    frame = b'event: gap\ndata: {"error":"replay_gap"}\n\n'
                elif cursor < run.sequence:
                    cursor += 1
                    frame = f"id: {cursor}\ndata: ".encode() + run.events[index] + b"\n\n"
                elif run.result:
                    return
                else:
                    frame = b": heartbeat\n\n"
            self.wfile.write(frame)
            if index < 0:
                return

    def do_GET(self):
        try:
            self.route()
        except Problem as exc:
            self.reply(exc.status, {"error": exc.code})
        except (ValueError, RecursionError):
            self.send_error(400)
        except OSError:
            return

    do_POST = do_GET
    do_DELETE = do_GET


class Server(ThreadingHTTPServer):
    def __init__(self, port, callers, cwd, policy):
        super().__init__(("127.0.0.1", port), Handler)
        self.callers = callers
        self.policy = policy
        self.jobs = Jobs(cwd, policy)
        self.slots = threading.BoundedSemaphore(32)
        self.viewers = threading.BoundedSemaphore(24)

    def process_request(self, request, address):
        if self.slots.acquire(False):
            super().process_request(request, address)
        else:
            self.shutdown_request(request)

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def handle_error(self, request, address):
        pass  # Avoid traceback output on malformed input and disconnects.

    def server_close(self):
        super().server_close()
        if hasattr(self, "jobs"):
            self.jobs.close()


def main(argv):
    parser = argparse.ArgumentParser(prog="h-agent serve", allow_abbrev=False,
                                     description="Local file sessions on loopback. Configure H_AGENT_SERVE_TOKENS.")
    parser.add_argument("--allow-launch", action="store_true", required=True,
                        help="allow agent execution in an externally isolated environment")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8765)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return exc.code
    try:
        policy = Policy.load()
        callers = credentials(os.environ.pop(TOKEN_ENV, ""))
        history.Limits.resolve(os.environ, {}, service=True, profile=profiles.selected(os.environ))
        if not args.workspace.is_dir() or not 1 <= args.port <= 65535:
            raise ValueError
        if os.environ.get("AGENT_SKIP_PERMISSIONS") != "1":
            os.environ["AGENT_SKIP_PERMISSIONS"] = "0"
        with Server(args.port, callers, str(args.workspace.resolve()), policy) as server:
            # TERM from a service manager must also cancel isolated vendor
            # process groups and release conversation locks.
            previous = signal.signal(signal.SIGTERM, signal.default_int_handler)
            try:
                server.serve_forever()
            finally:
                signal.signal(signal.SIGTERM, previous)
    except KeyboardInterrupt:
        return 0
    except (ValueError, OSError, RuntimeError):
        print("serve: check tokens, grants, workspace, port and history settings", file=sys.stderr)
        return 2
    return 0
