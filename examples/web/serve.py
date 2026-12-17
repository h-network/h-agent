#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Same-origin local host for the web demo. Python 3.10+, standard library.

Serves the demo files and the built SDK, and forwards /api/ and /healthz to a
loopback h-agent service so the page and the API share one origin. It holds no
token, stores nothing and adds no CORS headers. The service's own bind address
and authentication are unchanged.
"""

import argparse
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sys
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
TYPES = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".mjs": "text/javascript; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".map": "application/json"}
FORWARD = ("authorization", "content-type", "idempotency-key", "last-event-id", "accept")
RETURN = ("content-type", "cache-control", "retry-after")
SECURITY = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "connect-src 'self'; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}
MAX_BODY = 1 << 20


def resolve(root, relative):
    """A regular file under root, or None. Never follows a path out of root."""
    if not relative or "\0" in relative or "\\" in relative:
        return None
    try:
        path = (root / relative).resolve(strict=True)
        path.relative_to(root.resolve())
    except (OSError, ValueError):
        return None
    return path if path.is_file() and path.suffix in TYPES else None


class Handler(BaseHTTPRequestHandler):
    server_version = "h-agent-web-demo"

    def log_message(self, *_):
        pass  # request lines can carry run and conversation ids

    def refuse(self, status, text):
        body = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        """Reject other Host names (DNS rebinding) and cross-origin callers."""
        own = {f"{h}:{self.server.server_port}" for h in ("127.0.0.1", "localhost", "[::1]")}
        if self.headers.get("Host") not in own:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {f"http://{h}" for h in own}

    def route(self):
        if not self.allowed():
            return self.refuse(403, "forbidden")
        path = urlsplit(self.path).path
        if path == "/healthz" or path.startswith("/api/"):
            return self.forward()
        if self.command not in ("GET", "HEAD"):
            return self.refuse(405, "method not allowed")
        if path == "/":
            path = "/index.html"
        if path.startswith("/sdk/") and self.server.sdk:
            target = resolve(self.server.sdk, path[len("/sdk/"):])
        else:
            target = resolve(HERE, path.lstrip("/")) if "/" not in path.strip("/") else None
        if target is None or target.name == "serve.py":
            return self.refuse(404, "not found")
        body = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", TYPES[target.suffix])
        self.send_header("Content-Length", str(len(body)))
        for name, value in SECURITY.items():
            self.send_header(name, value)
        self.end_headers()
        if self.command == "GET":
            self.wfile.write(body)

    def forward(self):
        body, started = None, False
        if self.command not in ("GET", "POST", "DELETE"):
            return self.refuse(405, "method not allowed")
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self.refuse(400, "bad request")
        if not 0 <= size <= MAX_BODY:
            return self.refuse(413, "request too large")
        if size:
            body = self.rfile.read(size)
        headers = {k: v for k, v in self.headers.items() if k.lower() in FORWARD}
        conn = http.client.HTTPConnection(*self.server.upstream, timeout=30)
        try:
            conn.connect()
            conn.sock.settimeout(None)  # a stream idles between heartbeats
            conn.request(self.command, self.path, body, headers)
            res = conn.getresponse()
            started = True
            self.send_response(res.status)
            for name in RETURN:
                if res.getheader(name):
                    self.send_header(name, res.getheader(name))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()  # HTTP/1.0 reply: the body ends when we close
            while chunk := res.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the reader left; the job keeps running on the service
        except (OSError, http.client.HTTPException):
            if not started:
                self.refuse(502, "service unavailable")
        finally:
            conn.close()

    do_GET = do_POST = do_DELETE = do_HEAD = do_PUT = do_PATCH = route


def make_server(upstream, port=8080, sdk=None):
    host, _, up_port = upstream.rpartition(":")
    if host.strip("[]") not in LOOPBACK or not up_port.isdigit():
        raise ValueError("the service must be a loopback host:port")
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    server.upstream = (host.strip("[]"), int(up_port))
    server.sdk = Path(sdk).resolve() if sdk else None
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--service", default="127.0.0.1:8765", help="loopback h-agent service")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--sdk", help="directory with the built SDK, served at /sdk/")
    args = parser.parse_args()
    try:
        server = make_server(args.service, args.port, args.sdk)
    except (ValueError, OSError) as exc:
        sys.exit(f"error: {exc}")
    print(f"demo at http://127.0.0.1:{server.server_port}/ (service {args.service})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
