# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the installed host command and device credentials over real TLS."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import http.client
import json
import os
from pathlib import Path
import pty
import ssl
import stat
import subprocess
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parent))
import serve_tls_test as tls

sys.path.insert(0, str(tls.ROOT / "h-app"))
import h_agent_pair as pair


class Devices(tls.TLSHarness):
    def setUp(self):
        super().setUp()
        self.owner = self.setup_token()
        self.directory = self.saved.parent / "pair/demo"
        self.registry = self.directory / "devices.json"
        # Capture the renderer's stdin without installing a QR dependency in CI.
        self.env["PATH"] = str(self.home) + ":" + self.env["PATH"]
        self.renderer = self.home / "qrencode"
        self.renderer.write_text('#!/bin/sh\n[ "$#" -eq 6 ] || exit 1\ncat\necho\n')
        self.renderer.chmod(0o700)

    def cli(self, *args, status=0, tty=False):
        master, slave = pty.openpty() if tty else (None, subprocess.PIPE)
        try:
            proc = subprocess.run([self.bin / "h-agent", "pair", "demo", *args],
                                  **self.opts, stdout=slave, stderr=subprocess.PIPE, timeout=8)
            self.assertEqual(proc.returncode, status)
            return os.read(master, 4096) if tty and not status else proc.stdout
        finally:
            if tty:
                os.close(master)
                os.close(slave)

    def invite(self, url=None):
        data = self.cli(*(["--url", url] if url else []), tty=True)
        self.assertNotIn(self.owner.encode(), data)
        qr = json.loads(data.splitlines()[0])
        self.assertEqual(set(qr), {"v", "url", "cert_sha256", "code"})
        self.assertEqual(qr["v"], 1)
        self.assertEqual(qr["url"], url or f"https://127.0.0.1:{self.port}")
        der = ssl.PEM_cert_to_DER_cert(self.cert.read_text())
        self.assertEqual(qr["cert_sha256"], hashlib.sha256(der).hexdigest())
        self.assertRegex(qr["code"], "^[A-HJ-NP-Z2-9]{10}$")
        self.assertIn((qr["code"][:5] + "-" + qr["code"][5:]).encode(), data)
        return qr["code"]

    def post(self, code, name="Phone", *, plain=None, extra=None):
        conn = (http.client.HTTPConnection(tls.LOCAL, plain, timeout=5) if plain else
                http.client.HTTPSConnection(tls.LOCAL, self.port, context=self.trust, timeout=5))
        try:
            body = json.dumps(dict(code=code, name=name, **(extra or {})))
            conn.request("POST", "/api/v1/pair", body, {"Content-Type": "application/json"})
            result = conn.getresponse()
            self.assertEqual(result.headers["Cache-Control"], "no-store")
            return result.status, json.loads(result.read())
        finally:
            conn.close()

    def enroll(self):
        code = self.invite()
        status, device = self.post(code[:5].lower() + "-" + code[5:])
        self.assertEqual(status, 201)
        return device

    def test_isolation_validation_and_replacement(self):
        _, self.port, private, internal, _ = self.client(*self.tls, "--manage", "read")
        self.cli(status=2)
        for url in ["http://localhost", "https://a@b", "https://0.0.0.0:8765",
                    "https://a/a", "https://a:0", "https://a?x", "https://host:99999"]:
            self.cli("--url", url, tty=True, status=1)
        first = self.invite("https://agent.example:8743")
        code = self.invite()
        self.assertEqual(self.post(first)[0], 410)
        self.assertEqual(self.post(code, plain=private)[0], 404)
        for bad in ["", " ", "name ", "a\nb", "x" * 65, "a🚫", None]:
            self.assertEqual(self.post(code, bad)[0], 400)
        self.assertEqual(self.post(code, extra={"group": "read"})[0], 400)
        self.assertEqual(self.post(code, "A" * 1024)[0], 413)
        status, device = self.post(code)
        self.assertEqual(status, 201)
        token = device["token"]
        self.request(private, token, plain=True, status=401)
        self.request(private, internal, plain=True)
        caps = self.request(self.port, token)
        self.assertEqual(caps["management"]["enabled"], [])
        self.request(self.port, self.owner, "/api/v1/mcp")
        self.request(self.port, token, "/api/v1/mcp", 403)
        job = self.request(self.port, token, tls.RUNS, 202, prompt="test question")
        self.request(self.port, token, tls.RUNS + "/" + job["run_id"] + "/events")
        self.assertTrue(all(k not in self.log.read_text() for k in (code, token, internal, self.owner)))

    def test_single_winner_restart_and_revoke(self):
        proc, self.port = self.start("--port", "0", *self.tls)
        code = self.invite()
        with ThreadPoolExecutor(4) as pool:
            outcomes = list(pool.map(self.post, [code] * 4))
        self.assertEqual(sorted(status for status, _ in outcomes), [201, 410, 410, 410])
        first = next(body for status, body in outcomes if status == 201)
        second = self.enroll()
        self.assertEqual(second["name"], "Phone (2)")
        listing = self.cli("--devices").decode()
        self.assertEqual(stat.S_IMODE(self.registry.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.directory.stat().st_mode), 0o700)
        for row in [first, second]:
            self.assertIn(row["device_id"], listing)
            self.assertTrue(row["token"] not in listing + self.registry.read_text())
            self.assertIn(pair.digest(row["token"]), self.registry.read_text())
        old = self.invite()
        self.stop(proc, self.port)
        self.assertFalse((self.directory / "operator.sock").exists())
        self.cli("--devices", status=1)
        proc, self.port = self.start("--port", "0", *self.tls)
        self.assertEqual(self.post(old)[0], 401)
        self.request(self.port, first["token"])
        self.cli("--revoke", first["device_id"])
        self.cli("--revoke", first["device_id"], status=1)
        self.stop(proc, self.port)
        _, self.port = self.start("--port", "0", *self.tls)
        self.request(self.port, first["token"], status=401)
        self.request(self.port, second["token"])
        self.request(self.port, self.owner)

    def test_unsafe_registry_fails_closed(self):
        proc, self.port = self.start("--port", "0", *self.tls)
        first = self.enroll()
        self.stop(proc, self.port)
        self.registry.chmod(0o644)
        _, self.port = self.start("--port", "0", *self.tls)
        self.request(self.port, self.owner)
        self.request(self.port, first["token"], status=401)
        self.assertEqual(self.post("ABCDEFGHI2")[0], 503)

    def test_revoke_cuts_only_that_stream(self):
        stub = self.home / "claude"
        stub.write_text("#!/bin/sh\nexec sleep 30\n")
        stub.chmod(0o700)
        _, self.port = self.start("--port", "0", *self.tls)
        phone = self.enroll()
        job = self.request(self.port, phone["token"], tls.RUNS, 202, prompt="test question")
        path = tls.RUNS + "/" + job["run_id"]
        streams = []
        for bearer in [phone["token"], self.owner]:
            conn = http.client.HTTPSConnection(tls.LOCAL, self.port, context=self.trust, timeout=4)
            self.addCleanup(conn.close)
            conn.request("GET", path + "/events", headers={"Authorization": "Bearer " + bearer})
            events = conn.getresponse()
            self.addCleanup(events.close)
            self.assertEqual(events.readline().strip(), b"id: 1")
            self.assertIn(b"run.started", events.readline())
            streams.append(events)
        self.cli("--revoke", phone["device_id"])
        self.assertFalse(streams[0].read().strip())
        self.request(self.port, phone["token"], status=401)
        self.assertEqual(self.request(self.port, self.owner, path)["status"], "running")
        conn = http.client.HTTPSConnection(tls.LOCAL, self.port, context=self.trust, timeout=5)
        self.addCleanup(conn.close)
        conn.request("POST", path + "/cancel", headers={"Authorization": "Bearer " + self.owner})
        self.assertEqual(conn.getresponse().status, 202)
        self.assertIn(b"run.cancelled", streams[1].read())

    def test_expiration_and_cooldown(self):
        server = SimpleNamespace(server_address=("0.0.0.0", 8765), changed=threading.Condition())
        self.directory.mkdir(parents=True)
        fd = os.open(self.directory, os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        state = pair.Pairing(fd, server, "0" * 64)
        with self.assertRaises(ValueError):
            state.issue("")
        with patch.object(pair.time, "monotonic", return_value=10) as clock:
            url = "https://agent.example"
            code = state.issue(url)["code"]
            clock.return_value += 120
            self.assertEqual(state.redeem(dict(code=code, name="a")), (410, "code_spent"))
            wrong = dict(code="A" * 10, name="a")
            self.assertEqual(state.redeem(wrong), (401, "invalid_code"))
            actual = dict(code=state.issue(url)["code"], name="a")
            for _ in range(3):
                self.assertEqual(state.redeem(wrong), (401, "invalid_code"))
            self.assertEqual(state.redeem(wrong), (429, "pairing_throttled"))
            self.assertEqual(state.redeem(actual)[0], 429)
            with self.assertRaises(ValueError):
                state.issue(url)
            clock.return_value += 60
            self.assertEqual(state.redeem(actual)[0], 410)
            self.assertEqual(state.redeem(dict(code=state.issue(url)["code"], name="a"))[0], 201)


if __name__ == "__main__":
    unittest.main()
