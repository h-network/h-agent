# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

import serve


class Fake(BaseHTTPRequestHandler):
    seen = []
    release = threading.Event()

    def log_message(self, *_):
        pass

    def do_GET(self):
        Fake.seen.append((self.command, self.path, dict(self.headers)))
        if self.path.startswith("/api/stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Set-Cookie", "leak=1")
            self.end_headers()
            self.wfile.write(b"id: 1\ndata: first\n\n")
            self.wfile.flush()
            Fake.release.wait(5)
            self.wfile.write(b"id: 2\ndata: second\n\n")
            return
        body = b'{"ok": true}'
        self.send_response(401 if "bad" in self.path else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        data = self.rfile.read(int(self.headers["Content-Length"]))
        Fake.seen.append((self.command, self.path, dict(self.headers), data))
        self.send_response(202)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_DELETE = do_GET


class Base(unittest.TestCase):
    def setUp(self):
        Fake.seen, Fake.release = [], threading.Event()
        self.up = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.sdk = tempfile.TemporaryDirectory()
        Path(self.sdk.name, "index.js").write_text("export const x = 1\n")
        Path(self.sdk.name, "secret.txt").write_text("no")
        self.demo = serve.make_server(f"127.0.0.1:{self.up.server_port}", 0, self.sdk.name)
        for server in (self.up, self.demo):
            threading.Thread(target=server.serve_forever, args=(.05,), daemon=True).start()
        self.addCleanup(self.stop)
        self.port = self.demo.server_port

    def stop(self):
        Fake.release.set()
        for server in (self.up, self.demo):
            server.shutdown()
            server.server_close()
        self.sdk.cleanup()

    def get(self, path, method="GET", headers=None, body=None, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        headers = dict(headers or {})
        headers["Host"] = host or f"127.0.0.1:{self.port}"
        conn.request(method, path, body, headers)
        res = conn.getresponse()
        data = res.read()
        conn.close()
        return res, data


class StaticTests(Base):
    def test_page_and_sdk_are_served_with_safe_headers(self):
        for path, kind in (("/", "text/html"), ("/index.html", "text/html"),
                           ("/sdk/index.js", "text/javascript")):
            res, data = self.get(path)
            self.assertEqual(res.status, 200, path)
            self.assertTrue(res.getheader("Content-Type").startswith(kind))
            self.assertIn("default-src 'none'", res.getheader("Content-Security-Policy"))
            self.assertEqual(res.getheader("X-Content-Type-Options"), "nosniff")
            self.assertIsNone(res.getheader("Access-Control-Allow-Origin"))
            self.assertTrue(data)

    def test_nothing_else_is_served(self):
        for path in ("/serve.py", "/test_serve.py", "/sdk/secret.txt", "/sdk/../serve.py",
                     "/sdk/%2e%2e/serve.py", "/..%2fserve.py", "/sdk/", "/missing.js",
                     "/%5c..%5cserve.py", "/sdk/index.js%00.txt"):
            self.assertEqual(self.get(path)[0].status, 404, path)

    def test_write_methods_are_refused_for_static_paths(self):
        self.assertEqual(self.get("/index.html", "POST", body=b"x")[0].status, 405)

    def test_sdk_prefix_is_off_without_a_directory(self):
        self.demo.sdk = None
        self.assertEqual(self.get("/sdk/index.js")[0].status, 404)


class ProxyTests(Base):
    def test_api_is_forwarded_with_only_needed_headers(self):
        res, data = self.get("/api/runs/abc", headers={
            "Authorization": "Bearer T0KEN", "Cookie": "c=1", "Last-Event-ID": "4",
            "X-Other": "1"})
        self.assertEqual((res.status, json.loads(data)), (200, {"ok": True}))
        _, _, headers = Fake.seen[0]
        self.assertEqual(headers["Authorization"], "Bearer T0KEN")
        self.assertEqual(headers["Last-Event-ID"], "4")
        for dropped in ("Cookie", "X-Other"):
            self.assertNotIn(dropped, headers)

    def test_post_body_and_status_pass_through(self):
        res, _ = self.get("/api/v1/runs", "POST", {"Content-Type": "application/json",
                                                 "Idempotency-Key": "k"}, b'{"a":1}')
        self.assertEqual(res.status, 202)
        self.assertEqual(Fake.seen[0][3], b'{"a":1}')
        self.assertEqual(Fake.seen[0][2]["Idempotency-Key"], "k")
        self.assertEqual(self.get("/api/bad")[0].status, 401)
        self.assertEqual(self.get("/api/runs/x", "DELETE")[0].status, 200)
        self.assertEqual(self.get("/healthz")[0].status, 200)

    def test_stream_arrives_before_the_upstream_finishes(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/stream", headers={"Host": f"127.0.0.1:{self.port}"})
        res = conn.getresponse()
        self.assertEqual(res.getheader("Content-Type"), "text/event-stream")
        self.assertIsNone(res.getheader("Set-Cookie"))
        self.assertIn(b"data: first", res.read1(100))
        Fake.release.set()
        self.assertIn(b"data: second", res.read())
        conn.close()

    def test_reader_leaving_does_not_break_the_proxy(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        conn.request("GET", "/api/stream", headers={"Host": f"127.0.0.1:{self.port}"})
        conn.getresponse().read1(100)
        conn.close()
        Fake.release.set()
        time.sleep(.2)
        self.assertEqual(self.get("/api/runs/x")[0].status, 200)

    def test_only_api_paths_and_methods_are_forwarded(self):
        self.assertEqual(self.get("/other")[0].status, 404)
        self.assertEqual(self.get("/api/runs", "PUT")[0].status, 405)
        self.assertEqual(self.get("/api/runs", "POST", {"Content-Length": str(serve.MAX_BODY + 1)})[0].status, 413)
        self.assertEqual(self.get("/api/runs", "POST", {"Content-Length": "-1"})[0].status, 413)
        self.assertEqual(Fake.seen, [])

    def test_service_down_is_a_clean_502(self):
        self.up.shutdown()
        self.up.server_close()
        self.assertEqual(self.get("/api/runs/x")[0].status, 502)


class OriginTests(Base):
    def test_foreign_host_and_origin_are_refused(self):
        self.assertEqual(self.get("/", host="evil.example")[0].status, 403)
        self.assertEqual(self.get("/", host=f"127.0.0.1:{self.port + 1}")[0].status, 403)
        res, _ = self.get("/api/runs/x", headers={"Origin": "http://evil.example"})
        self.assertEqual(res.status, 403)
        self.assertEqual(Fake.seen, [])

    def test_own_origin_and_localhost_name_are_accepted(self):
        own = f"http://127.0.0.1:{self.port}"
        self.assertEqual(self.get("/api/runs/x", headers={"Origin": own})[0].status, 200)
        self.assertEqual(self.get("/", host=f"localhost:{self.port}")[0].status, 200)


class SetupTests(unittest.TestCase):
    def test_service_must_be_loopback(self):
        for bad in ("10.0.0.5:8765", "example.com:80", "127.0.0.1", "127.0.0.1:x", ""):
            with self.assertRaises(ValueError, msg=bad):
                serve.make_server(bad, 0)

    def test_listens_on_loopback_only(self):
        server = serve.make_server("127.0.0.1:1", 0)
        self.addCleanup(server.server_close)
        self.assertEqual(server.server_address[0], "127.0.0.1")


if __name__ == "__main__":
    unittest.main()
