"""Shared harness: install the checkout to a temporary prefix and drive the installed service.

Standard library only. Every service runs with a private HOME, fake vendor CLIs and a generated
set of tokens (alpha: a1 a2, beta: b1). No real vendor, account, network or Redis is used.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
CHECKOUT = Path(os.environ.get("H_AGENT_CHECKOUT", HERE.parents[2]))
VENDORS = ("claude", "codex", "agy", "grok")
TERMINAL = ("run.completed", "run.failed", "run.cancelled")
_install = {}


def installed():
    """Install once per process with `make install`; return (prefix, fakebin, tmp)."""
    if not _install:
        if not shutil.which("make"):
            raise unittest.SkipTest("make is required to install the checkout")
        tmp = tempfile.mkdtemp(prefix="rest-v1-")
        prefix, fakebin = Path(tmp) / "prefix", Path(tmp) / "fakebin"
        fakebin.mkdir()
        result = subprocess.run(["make", "-C", str(CHECKOUT), "install", f"PREFIX={prefix}"],
                                capture_output=True, text=True)
        if result.returncode:
            raise RuntimeError("make install failed:\n" + result.stdout + result.stderr)
        for vendor in VENDORS:
            (fakebin / vendor).symlink_to(HERE / "fixtures/fake-vendor")
        _install.update(prefix=prefix, fakebin=fakebin, tmp=tmp)
    return _install["prefix"], _install["fakebin"], _install["tmp"]


def cleanup_install():
    if _install:
        shutil.rmtree(_install["tmp"], ignore_errors=True)
        _install.clear()


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Response:
    def __init__(self, status, headers, raw):
        self.status, self.headers, self.raw = status, headers, raw
        try:
            self.json = json.loads(raw) if raw else None
        except ValueError:
            self.json = None


def parse_frames(text):
    """Parse SSE text into frames: dicts with id, event, data (parsed), comment."""
    frames = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        frame = {"id": None, "event": None, "data": None, "comments": []}
        for line in block.split("\n"):
            if line.startswith(":"):
                frame["comments"].append(line[1:].strip())
            elif line.startswith("id:"):
                frame["id"] = line[3:].strip()
            elif line.startswith("event:"):
                frame["event"] = line[6:].strip()
            elif line.startswith("data:"):
                frame["data"] = json.loads(line[5:].strip())
        frames.append(frame)
    return frames


class Service:
    """One installed `h-agent serve` with private HOME and a fake-vendor log."""

    def __init__(self, extra_env=None, history_env=None):
        self.prefix, self.fakebin, _ = installed()
        self.root = Path(tempfile.mkdtemp(prefix="svc-", dir=_install["tmp"]))
        self.home = self.root / "home"
        self.work = self.root / "work"
        self.home.mkdir()
        self.work.mkdir()
        self.log = self.root / "vendor.log"
        self.tokens = {"a1": secrets.token_hex(32), "a2": secrets.token_hex(32), "b1": secrets.token_hex(32)}
        self.scopes = {"a1": "alpha", "a2": "alpha", "b1": "beta"}
        self.extra_env = dict(extra_env or {})
        self.base = "/api"
        self.process = None
        self.port = None

    # --- lifecycle ---------------------------------------------------------
    def environment(self):
        env = dict(HOME=str(self.home), PATH=f"{self.prefix}/bin:{self.fakebin}:/usr/local/bin:/usr/bin:/bin",
                   LANG="C.UTF-8", TZ="UTC", AGENT_MCP="0", AGENT_CAPTURE="0",
                   FAKE_VENDOR_LOG=str(self.log), XDG_CONFIG_HOME=str(self.home / ".config"),
                   H_AGENT_SERVE_TOKENS=json.dumps({self.tokens[k]: self.scopes[k] for k in self.tokens}))
        env.update(self.extra_env)
        return env

    def start(self):
        for _ in range(5):
            self.port = free_port()
            with (self.root / "service.err").open("ab") as errors:
                self.process = subprocess.Popen(
                    [str(self.prefix / "bin/h-agent"), "serve", "--workspace", str(self.work),
                     "--allow-launch", "--port", str(self.port)],
                    env=self.environment(), stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL, stderr=errors, start_new_session=True)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and self.process.poll() is None:
                try:
                    if self.request(None, "GET", "/healthz").status == 200:
                        return self
                except OSError:
                    time.sleep(0.1)
            self.stop()
        raise RuntimeError("service did not start")

    def stop(self, sig=signal.SIGTERM):
        process, self.process = self.process, None
        if process is None:
            return
        for s in (sig, signal.SIGKILL):
            try:
                os.killpg(process.pid, s)
                process.wait(timeout=10)
                break
            except (ProcessLookupError, subprocess.TimeoutExpired):
                continue
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def restart(self):
        self.stop()
        return self.start()

    def close(self):
        self.stop()
        shutil.rmtree(self.root, ignore_errors=True)

    # --- HTTP --------------------------------------------------------------
    def request(self, who, method, path, body=None, headers=None, raw_body=None, timeout=20):
        path = self.path(path)
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        hdrs = dict(headers or {})
        if who:
            hdrs["Authorization"] = "Bearer " + (self.tokens.get(who) or who)
        data = raw_body
        if body is not None:
            data = json.dumps(body).encode()
            hdrs.setdefault("Content-Type", "application/json")
        try:
            conn.request(method, path, body=data, headers=hdrs)
            res = conn.getresponse()
            return Response(res.status, dict(res.getheaders()), res.read())
        except ConnectionRefusedError:
            if self.process is not None and self.process.poll() is not None:
                err = (self.root / "service.err").read_bytes()[-400:].decode("utf-8", "replace")
                raise AssertionError(f"the service exited (status {self.process.returncode}) before {method} {path}: {err}")
            raise
        finally:
            conn.close()

    def path(self, path):
        """Rewrite /api/... to the base under test (/api or /api/v1)."""
        return self.base + path[4:] if path.startswith("/api/") and self.base != "/api" else path

    def submit(self, who, provider, conversation, prompt, key=None, **extra):
        body = dict(provider=provider, conversation_id=conversation, prompt=prompt, **extra)
        res = self.request(who, "POST", "/api/runs", body, headers={"Idempotency-Key": key} if key else None)
        return res

    def wait(self, who, run_id, timeout=30, until=("completed", "failed", "cancelled")):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            res = self.request(who, "GET", f"/api/runs/{run_id}")
            if res.status == 200 and res.json["status"] in until:
                return res.json
            time.sleep(0.05)
        raise AssertionError(f"run {run_id} did not reach {until}")

    def run(self, who, provider, conversation, prompt, **extra):
        res = self.submit(who, provider, conversation, prompt, **extra)
        assert res.status == 202, (res.status, res.raw)
        return self.wait(who, res.json["run_id"])

    def events(self, who, run_id, after=0, stop_after=None, timeout=20, headers=None, use_query=True):
        """Read SSE frames. Stop at the terminal event, or after `stop_after` data frames."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        hdrs = {"Authorization": "Bearer " + self.tokens[who]}
        hdrs.update(headers or {})
        path = self.path(f"/api/runs/{run_id}/events") + (f"?after={after}" if use_query else "")
        conn.request("GET", path, headers=hdrs)
        res = conn.getresponse()
        if res.status != 200:
            raw = res.read()
            conn.close()
            return Response(res.status, dict(res.getheaders()), raw), []
        buffer, frames, seen = b"", [], 0
        try:
            while True:
                chunk = res.read1(65536) if hasattr(res, "read1") else res.read(1)
                if not chunk:
                    break
                buffer += chunk
                while b"\n\n" in buffer:
                    block, buffer = buffer.split(b"\n\n", 1)
                    frames.extend(parse_frames(block.decode("utf-8") + "\n\n"))
                data = [f for f in frames if f["data"] is not None]
                seen = len(data)
                if stop_after is not None and seen >= stop_after:
                    break
                if data and data[-1]["data"].get("type") in TERMINAL:
                    break
        except (TimeoutError, OSError):
            pass
        finally:
            conn.close()
        return Response(200, dict(res.getheaders()), b""), frames

    # --- fixtures ----------------------------------------------------------
    def launches(self, vendor=None):
        if not self.log.exists():
            return []
        rows = [json.loads(line) for line in self.log.read_text().splitlines() if line.strip()]
        return [r for r in rows if r["event"] == "start" and (vendor is None or r["vendor"] == vendor)]

    def terminations(self):
        rows = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return [r for r in rows if r["event"] == "terminated"]

    def session_file(self, scope, name):
        digest = hashlib.sha256(scope.encode()).hexdigest()
        from urllib.parse import quote
        return self.home / ".h-agent/sessions/http" / digest / (quote(name, safe="") + ".jsonl")

    def stored(self, scope, name):
        path = self.session_file(scope, name)
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


class ServiceCase(unittest.TestCase):
    """Base: one fresh service per test class; tests use unique conversation names."""
    env = None
    base = "/api"

    @classmethod
    def setUpClass(cls):
        installed()
        cls.svc = Service(extra_env=cls.env)
        cls.svc.base = cls.base
        cls.prepare(cls.svc)
        cls.svc.start()

    @classmethod
    def tearDownClass(cls):
        cls.svc.close()

    @classmethod
    def prepare(cls, svc):
        """Hook: create files under the private HOME before the service starts."""

    def conv(self, label="c"):
        return f"{label}-{secrets.token_hex(4)}"


class V1Gate:
    """Mixin for /api/v1 classes. A missing v1 surface skips locally but FAILS when
    REST_V1_REQUIRED=1 (set it in CI) so a required check cannot pass by skipping."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        probe = cls.svc.request("a1", "GET", "/api/capabilities")
        if probe.status == 404:
            cls.svc.close()
            message = "/api/v1 is not implemented in this revision"
            if os.environ.get("REST_V1_REQUIRED") == "1":
                raise AssertionError(message + " (REST_V1_REQUIRED=1)")
            raise unittest.SkipTest(message)
