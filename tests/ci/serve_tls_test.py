# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Installed serve boundaries. Only use synthetic credentials and loopback clients."""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import select
import socket
import ssl
import stat
import subprocess
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[2]
LOCAL = "127.0.0.1"
CAPS = "/api/v1/capabilities"
RUNS = "/api/v1/runs"

# The private FIFO lets the test act as the client without logging its bearer.
CLIENT = '''import json, os, time
assert not any(k.startswith("H_AGENT_SERVE_") for k in os.environ)
assert os.environ["TELEGRAM_ALLOWED_CHAT_IDS"] == "42"
assert os.environ["TELEGRAM_BOT_TOKEN"].startswith("42:")
with open(os.environ["HOME"] + "/ready", "w") as out:
    json.dump([os.environ["BACKEND_URL"], os.environ["BACKEND_TOKEN"], os.getpid()], out)
time.sleep(60)
'''

CLAUDE = '''#!/usr/bin/env python3
import json, os, sys
assert not any(k.startswith(("H_AGENT_SERVE_", "BACKEND_", "TELEGRAM_")) for k in os.environ)
assert "test question" in sys.stdin.read()
print(json.dumps(dict(type="result", subtype="success", is_error=False, result="test answer")))
'''


class TLSHarness(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        root = Path(tmp.name)
        env = dict(HOME=tmp.name, PATH=os.environ["PATH"])
        subprocess.run(["make", "-s", "install", "PREFIX=" + str(root / "install")],
                       cwd=ROOT, env=env, check=True, timeout=30)
        cls.bin = root / "install/bin"
        (cls.bin / "claude").write_text(CLAUDE)
        (cls.bin / "claude").chmod(0o700)
        cls.ui = root / "ui"
        pkg = cls.ui / "h_ui/surfaces/telegram"
        pkg.mkdir(parents=True)
        for directory in (pkg, pkg.parent, pkg.parent.parent):
            (directory / "__init__.py").touch()
        (pkg / "__main__.py").write_text(CLIENT)
        cls.cert, cls.key = root / "server.crt", root / "server.key"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", "/CN=localhost", "-addext", "subjectAltName=IP:127.0.0.1",
                        "-keyout", cls.key, "-out", cls.cert], cwd=root, env=env,
                       stderr=subprocess.DEVNULL, check=True, timeout=30)
        cls.tls = ("--tls-cert", cls.cert, "--tls-key", cls.key)
        cls.trust = ssl.create_default_context(cafile=str(cls.cert))

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(HOME=tmp.name, TMPDIR=tmp.name, PATH=f"{self.bin}:{os.environ['PATH']}",
                        H_AGENT_UI_PATH=str(self.ui), AGENT_CLI="claude", AGENT_MCP="0",
                        TELEGRAM_ALLOWED_CHAT_IDS="42", TELEGRAM_BOT_TOKEN="42:" + secrets.token_hex(),
                        TELEGRAM_API_BASE="http://127.0.0.1:9")
        self.opts = dict(cwd=self.home, env=self.env, stdin=subprocess.DEVNULL)
        self.saved = self.home / ".config/h-agent/serve/demo.token"
        self.log = self.home / "startup"

    def setup_token(self, *args):
        result = subprocess.run([self.bin / "h-agent", "setup", "serve", "demo", *args],
                                **self.opts, capture_output=True, timeout=10)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(stat.S_IMODE(self.saved.stat().st_mode), 0o600)
        token = self.saved.read_text().strip()
        self.assertGreaterEqual(len(token), 16)
        self.assertFalse(token.encode() in result.stdout + result.stderr)
        return token

    def start(self, *args, error=None, code=2):
        with self.log.open("wb") as out:
            proc = subprocess.Popen([self.bin / "h-agent", "serve", "demo", *args],
                                    **self.opts, stdout=out, stderr=out)
        self.addCleanup(self.stop, proc)
        if error:
            self.assertEqual(proc.wait(10), code)
            self.assertTrue(error.lower() in self.log.read_text().lower())
            self.assertFalse(list(self.home.glob("*.token")))
            return
        deadline = time.monotonic() + 10
        while proc.poll() is None and time.monotonic() < deadline:
            match = re.search(r"session demo on (https?)://[0-9.]+:(\d+)", self.log.read_text())
            if match:
                self.assertEqual(match[1], "https" if "--tls-cert" in args else "http")
                return proc, int(match[2])
            time.sleep(.025)
        self.fail("serve did not announce a listener")

    def stop(self, proc, *ports):
        if proc.poll() is None:
            proc.terminate()
            try:
                self.assertEqual(proc.wait(12), 0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise
        for port in ports:
            with self.assertRaises(ConnectionRefusedError):
                socket.create_connection((LOCAL, port), timeout=2).close()
        self.assertFalse(list(self.home.glob("*.token")))

    def request(self, port, token=None, path=CAPS, status=200, *, plain=False, prompt=None):
        conn = (http.client.HTTPConnection(LOCAL, port, timeout=10) if plain else
                http.client.HTTPSConnection(LOCAL, port, context=self.trust, timeout=10))
        try:
            headers = {"Authorization": "Bearer " + token} if token else {}
            if prompt:
                headers["Content-Type"] = "application/json"
                conn.request("POST", path, json.dumps({"prompt": prompt}), headers)
            else:
                conn.request("GET", path, headers=headers)
            response = conn.getresponse()
            self.assertEqual(response.status, status)
            body = response.read()
            if status == 200 and path.endswith("/events"):
                self.assertEqual(response.headers.get_content_type(), "text/event-stream")
                lines = body.splitlines()
                events = [json.loads(line[6:]) for line in lines if line.startswith(b"data: ")]
                ids = [int(line[4:]) for line in lines if line.startswith(b"id: ")]
                self.assertEqual(ids, list(range(1, len(events) + 1)))
                self.assertEqual(ids, [event["sequence"] for event in events])
                self.assertEqual(events[0]["type"], "run.started")
                self.assertEqual(events[-1]["type"], "run.completed")
                self.assertEqual(events[-1]["response"], "test answer")
                return events
            return json.loads(body)
        finally:
            conn.close()

    def client(self, *args):
        pipe = self.home / "ready"
        os.mkfifo(pipe, 0o600)
        fd = os.open(pipe, os.O_RDWR | os.O_NONBLOCK)
        try:
            proc, port = self.start("--port", "0", "--client", "telegram", *args)
            self.assertTrue(select.select([fd], [], [], 10)[0], "Telegram stub did not start")
            url, token, pid = json.loads(os.read(fd, 4096))
        finally:
            os.close(fd)
        self.assertRegex(url, r"^http://127\.0\.0\.1:\d+$")
        self.assertTrue(bool(token))
        return proc, port, int(url.rsplit(":", 1)[1]), token, pid


class ServeTLS(TLSHarness):
    def test_setup_rotation_and_precedence(self):
        old = self.setup_token()
        saved = self.setup_token("--rotate")
        self.assertTrue(old != saved)
        proc, port = self.start(*self.tls)
        self.assertTrue(8765 <= port <= 8799)
        self.request(port, old, status=401)
        self.request(port, saved)
        next_token = self.setup_token("--rotate")
        self.request(port, saved)
        self.request(port, next_token, status=401)
        self.stop(proc, port)
        proc, port = self.start("--port", "0", *self.tls)
        self.request(port, saved, status=401)
        self.request(port, next_token)
        self.stop(proc, port)
        saved = next_token
        override = secrets.token_urlsafe()
        self.env["H_AGENT_SERVE_TOKEN"] = override
        proc, port = self.start("--port", "0", *self.tls)
        self.request(port, saved, status=401)
        self.request(port, override)
        self.stop(proc, port)
        self.assertTrue(self.saved.read_text().strip() == saved)
        self.assertFalse(any(value in self.log.read_text() for value in (saved, override)))

    def test_invalid_startup(self):
        for args in (self.tls[:2], self.tls[2:], ("--tls-cert", self.key, "--tls-key", self.key)):
            self.start("--port", "0", *args, error="TLS")
        self.env["H_AGENT_SERVE_TOKEN"] = "short"
        self.start("--port", "0", *self.tls, error="token")
        del self.env["H_AGENT_SERVE_TOKEN"]
        with socket.socket() as busy:
            busy.bind((LOCAL, 0))
            busy.listen()
            self.start("--port", str(busy.getsockname()[1]), *self.tls, error="listen", code=1)

    def test_non_loopback_requires_both(self):
        # Only exercise wildcard binding in a loopback-only network namespace.
        isolated = {name for _, name in socket.if_nameindex()} == {"lo"}
        args = ("--bind", "0.0.0.0" if isolated else "192.0.2.1", "--port", "0")
        self.start(*args, error="TLS")
        self.start(*args, *self.tls, error="token")
        self.env["H_AGENT_SERVE_TOKEN"] = secrets.token_urlsafe()
        self.start(*args, error="TLS")

        if isolated:
            del self.env["H_AGENT_SERVE_TOKEN"]
            token = self.setup_token()
            proc, port = self.start(*args, *self.tls)
            self.request(port, token)
            self.stop(proc, port)

    def test_verified_tls(self):
        token = self.setup_token()
        proc, port = self.start("--port", "0", *self.tls)
        with socket.create_connection((LOCAL, port), timeout=5) as conn:
            with self.trust.wrap_socket(conn, server_hostname=LOCAL) as tls:
                digest = hashlib.sha256(tls.getpeercert(binary_form=True)).hexdigest()
                self.assertIn("SHA-256 " + digest, self.log.read_text())
        with socket.create_connection((LOCAL, port), timeout=5) as conn:
            with self.assertRaises(ssl.SSLCertVerificationError):
                self.trust.wrap_socket(conn, server_hostname="wrong.invalid").close()
        with self.assertRaises((ConnectionResetError, http.client.BadStatusLine)):
            self.request(port, path="/healthz", plain=True)
        self.assertTrue(self.request(port, path="/healthz")["ok"])
        self.request(port, status=401)
        self.request(port, secrets.token_urlsafe(), status=401)
        self.assertEqual(self.request(port, token)["session"], "demo")
        self.stop(proc, port)

    def test_local_client_without_setup(self):
        proc, port, internal, token, pid = self.client()
        self.assertFalse(token in self.log.read_text())
        self.request(internal, plain=True, status=401)
        self.request(internal, token, plain=True)
        self.stop(proc, port, internal)
        self.assertFalse(self.saved.exists())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)

    def test_tls_and_client_share_job_only(self):
        public = self.env["H_AGENT_SERVE_TOKEN"] = secrets.token_urlsafe()
        proc, port, internal, private, pid = self.client(*self.tls)
        self.assertNotEqual(port, internal)
        self.assertTrue(public != private)
        self.request(internal, public, status=401, plain=True)
        self.request(port, private, status=401)
        job = self.request(port, public, RUNS, 202, prompt="test question")
        path = RUNS + "/" + job["run_id"]
        self.request(internal, public, path + "/events", 401, plain=True)
        events = self.request(internal, private, path + "/events", plain=True)
        self.assertEqual(self.request(port, public, path + "/events"), events)
        self.assertEqual(self.request(port, public, path)["result"], events[-1])
        self.assertTrue(all(event["run_id"] == job["run_id"] for event in events))
        self.stop(proc, port, internal)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        self.assertFalse(any(value in self.log.read_text() for value in (private, public)))


if __name__ == "__main__":
    unittest.main()
