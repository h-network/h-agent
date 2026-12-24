# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Start h-agent serve through the launcher, with stub Telegram and web clients."""
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import sys
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

LAUNCHER = str(Path(__file__).resolve().parents[2] / "h-app" / "h-agent")
sys.path.insert(0, str(Path(LAUNCHER).parent))
import h_agent_serve_cli as cli
# Records the client's environment by key or class only, then waits or exits.
STUB = '''import json, os, signal, sys, time
keep = ("BACKEND_URL", "TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_API_BASE", "TELEGRAM_VOICE_DIR",
        "TELEGRAM_VOICE_MAX_CHARS", "HOME")
seen = {k: (os.environ[k] if k in keep else "<set>") for k in os.environ}
if os.environ["TELEGRAM_BOT_TOKEN"].startswith("42:"):
    assert os.environ["TELEGRAM_BOT_TOKEN"] == "42:SYNTHETIC_" + seen["TELEGRAM_ALLOWED_CHAT_IDS"]
with open(os.environ["HOME"] + "/client.json", "w") as f:
    json.dump({"env": seen, "pid": os.getpid()}, f)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
if os.path.exists(os.environ["HOME"] + "/exit-now"):
    sys.exit(2)
time.sleep(60)
'''


class Serve(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = tmp.name
        ui = Path(self.home) / "ui" / "h_ui" / "surfaces"
        ui.mkdir(parents=True)
        for pkg in (ui.parent, ui):
            (pkg / "__init__.py").write_text("")
        telegram = ui / "telegram"
        telegram.mkdir()
        (telegram / "__init__.py").write_text("")
        (telegram / "__main__.py").write_text(STUB)
        self.env = {"HOME": self.home, "PATH": os.environ["PATH"], "LANG": "C.UTF-8",
                    "TMPDIR": self.home, "H_AGENT_UI_PATH": str(Path(self.home) / "ui")}

    def start(self, *args, **extra):
        env = dict(self.env, **extra)
        proc = subprocess.Popen([LAUNCHER, "serve", *args], env=env, cwd=self.home, text=True,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(self.reap, proc)
        lines = []
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            line = proc.stderr.readline()
            if not line:
                break
            lines.append(line)
            match = re.search(r"on (http://[0-9.]+:[0-9]+)", line)
            if match:
                return proc, match.group(1), lines
        proc.kill()
        self.fail("serve did not start: " + "".join(lines) + proc.stderr.read())

    @staticmethod
    def reap(proc):
        if proc.poll() is None:
            proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()

    def run_serve(self, *args, **extra):
        return subprocess.run([LAUNCHER, "serve", *args], env=dict(self.env, **extra), cwd=self.home,
                              capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)

    def get(self, url, token=None):
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"} if token else {})
        try:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(request, timeout=10) as response:
                return response.status
        except urllib.error.HTTPError as exc:
            return exc.code

    def test_usage_errors(self):
        for args in ((), ("a", "b"), ("--port", "70000", "s"), ("--client", "slack", "s"), ("--host", "x", "s")):
            result = self.run_serve(*args)
            self.assertEqual(result.returncode, 2, (args, result.stderr))
        help_text = self.run_serve("--help")
        self.assertEqual(help_text.returncode, 0)
        self.assertIn("--bind", help_text.stdout)
        self.assertIn("8765-8799", help_text.stdout)

    def test_bind_rejects_bad_addresses_before_startup(self):
        for args in (("--bind",), ("--bind=", "s"), ("--bind", "localhost", "s"),
                     ("s", "--bind=::1"), ("s", "--bind=127.1"), ("s", "--bind=999.0.0.1"),
                     ("s", "--bind=255.255.255.255"), ("s", "--bind=224.0.0.1"),
                     ("s", "--bind=127.0.0.1", "--bind=0.0.0.0")):
            result = self.run_serve(*args)
            self.assertEqual(result.returncode, 2, args)
            self.assertIn("--bind", result.stderr)
            self.assertNotIn("bearer token in", result.stderr)

    def test_default_ports_increase_and_reuse_gaps(self):
        first, url, _ = self.start("first")
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        second, other, _ = self.start("second")
        self.assertTrue(8765 <= int(url.rsplit(":", 1)[1]) < int(other.rsplit(":", 1)[1]) <= 8799)
        first.terminate()
        self.assertEqual(first.wait(10), 0)
        third, reused, _ = self.start("third", "--bind=127.0.0.1")
        self.assertEqual(reused, url)
        self.assertEqual(self.get(other + "/healthz"), 200)
        for proc in (second, third):
            proc.terminate()
            self.assertEqual(proc.wait(10), 0)

    def test_only_busy_ports_advance_and_the_range_is_bounded(self):
        with patch("h_agent_serve.create_server") as create:
            for error, port, expected in ((errno.EADDRINUSE, None, list(range(8765, 8800))),
                                          (errno.EADDRINUSE, 0, [0]), (errno.EADDRINUSE, 9001, [9001]),
                                          (errno.EACCES, None, [8765]), (errno.EADDRNOTAVAIL, None, [8765])):
                create.reset_mock()
                create.side_effect = OSError(error, os.strerror(error))
                with self.assertRaises(OSError) as exc:
                    cli.listen("demo", "127.0.0.1", port, "synthetic", {}, None)
                self.assertEqual([call.args[1] for call in create.call_args_list], expected)
                if len(expected) > 1:
                    self.assertIn("8765-8799", str(exc.exception))

    def test_wildcard_telegram_refuses_plaintext(self):
        result = self.run_serve("--bind", "0.0.0.0", "demo", "--port=0", "--client=telegram",
                                TELEGRAM_BOT_TOKEN="synthetic", TELEGRAM_ALLOWED_CHAT_IDS="42",
                                H_AGENT_SERVE_TOKEN="given-token-0123456789")
        self.assertEqual(result.returncode, 2)
        self.assertIn("TLS", result.stderr)
        self.assertFalse(Path(self.home, "client.json").exists())
        self.assertFalse(list(Path(self.home).glob("*.token")))

    @unittest.skipUnless(sys.platform.startswith("linux"), "uses Linux's 127/8 loopback route")
    def test_specific_address_with_telegram_gets_independent_listener(self):
        with socket.socket() as held:
            held.bind(("127.0.0.1", 0))
            held.listen()
            port = held.getsockname()[1]
            proc, url, lines = self.start("demo", "--bind=127.0.0.2", "--port", str(port),
                                          "--client=telegram", TELEGRAM_BOT_TOKEN="synthetic",
                                          TELEGRAM_ALLOWED_CHAT_IDS="42")
            self.assertEqual(url, f"http://127.0.0.2:{port}")
            token = Path(re.search(r"bearer token in (\S+)", "".join(lines)).group(1)).read_text().strip()
            record = Path(self.home) / "client.json"
            for _ in range(100):
                if record.exists() and record.stat().st_size:
                    break
                time.sleep(0.05)
            private = json.loads(record.read_text())["env"]["BACKEND_URL"]
            self.assertTrue(private.startswith("http://127.0.0.1:"))
            internal = int(private.rsplit(":", 1)[1])
            self.assertNotEqual(port, internal)
            self.assertEqual(self.get(url + "/api/v1/capabilities", token), 200)
            self.assertEqual(self.get(private + "/api/v1/capabilities", token), 401)
            proc.terminate()
            self.assertEqual(proc.wait(10), 0)
            for address in (("127.0.0.2", port), ("127.0.0.1", internal)):
                self.assertRaises(OSError, socket.create_connection, address, 2)

    def web_stub(self, body):
        pkg = Path(self.env["H_AGENT_UI_PATH"]) / "h_ui/surfaces/web"
        pkg.mkdir(exist_ok=True)
        (pkg / "__init__.py").touch()
        (pkg / "__main__.py").write_text(body)

    def test_web_bind_and_client_validation(self):
        for args in (("--web-bind=127.0.0.1:8787",), ("--client=web", "--voice"),
                     ("--client=web:work",), ("--client=web", "--client=telegram"),
                     ("--client=web", "--web-bind=127.0.0.1:8787", "--web-bind=[::1]:8788")):
            with self.assertRaises(cli.Usage):
                cli.parse(["demo", *args])
        for invalid in ("localhost:8080", "0.0.0.0:8787", "[::]:8787", "127.0.0.1:080",
                        "127.0.0.1:0", "[::1]:65536", "127.0.0.1:80/"):
            with self.assertRaises(cli.Usage):
                cli.parse(["demo", "--client=web", "--web-bind", invalid])
        self.assertEqual(cli.parse(["demo", "--client=web"])[-1], "127.0.0.1:8787")
        self.assertEqual(cli.parse(["demo", "--client=webui", "--web-bind", "[::1]:8080"])[-1], "[::1]:8080")
        result = self.run_serve("demo", "--client=web")
        self.assertEqual(result.returncode, 2)
        self.assertIn("H_AGENT_INSTALL_UI=web", result.stderr)
        self.assertNotIn("session demo on", result.stderr)

    def test_web_ready_private_link_and_separate_auth(self):
        self.web_stub("""import hashlib, json, os, time
from pathlib import Path
from urllib.request import Request, urlopen
env = os.environ
assert set(env) == {"HOME", "LANG", "PATH", "XDG_STATE_HOME", "H_UI_WEB_BIND",
                    "H_UI_WEB_LAUNCH_TOKEN", "BACKEND_TOKEN", "BACKEND_URL"}
assert env["BACKEND_URL"].startswith("http://127.0.0.1:")
assert env["H_UI_WEB_BIND"] == "127.0.0.1:8765"
assert len(env["H_UI_WEB_LAUNCH_TOKEN"]) == 43
assert env["BACKEND_TOKEN"] != env["H_UI_WEB_LAUNCH_TOKEN"]
with urlopen(Request(env["BACKEND_URL"] + "/api/v1/capabilities",
                     headers={"Authorization": "Bearer " + env["BACKEND_TOKEN"]}), timeout=5) as r:
    assert json.load(r)["session"] == "demo"
home = Path(env["HOME"])
(home / "web-start").write_text(hashlib.sha256(env["H_UI_WEB_LAUNCH_TOKEN"].encode()).hexdigest())
while not (home / "allow-ready").exists():
    time.sleep(.025)
print("READY", flush=True)
time.sleep(30)
""")
        home = Path(self.home)
        public = "given-token-0123456789"
        proc, url, lines = self.start("demo", "--client=web", "--web-bind", "127.0.0.1:8765",
                                      TELEGRAM_BOT_TOKEN="synthetic", H_AGENT_SERVE_TOKEN=public,
                                      H_UI_WEB_LAUNCH_TOKEN="forbidden", OPENAI_API_KEY="forbidden")
        self.assertNotEqual(url, "http://127.0.0.1:8765")
        for _ in range(150):
            if (home / "web-start").exists():
                break
            time.sleep(.04)
        self.assertTrue((home / "web-start").exists())
        self.assertFalse(list(home.glob("*.url")))
        (home / "allow-ready").touch()
        for _ in range(150):
            files = list(home.glob("*.url"))
            if files and files[0].stat().st_size:
                break
            time.sleep(.04)
        self.assertEqual(len(files), 1)
        link = files[0]
        self.assertEqual(stat.S_IMODE(link.stat().st_mode), 0o600)
        launch = link.read_text().strip()
        self.assertTrue(launch.startswith("http://127.0.0.1:8765/#launch="))
        value = launch.split("#launch=")[1]
        self.assertEqual(hashlib.sha256(value.encode()).hexdigest(), (home / "web-start").read_text())
        self.assertEqual(self.get(url + "/api/v1/capabilities", value), 401)
        self.assertEqual(self.get(url + "/api/v1/capabilities", public), 200)
        state = home / ".local/state/h-agent/web/demo"
        self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
        proc.terminate()
        self.assertEqual(proc.wait(10), 0)
        logs = "".join(lines) + proc.stdout.read() + proc.stderr.read()
        self.assertIn(str(link), logs)
        self.assertFalse(value in logs or public in logs)
        self.assertFalse(link.exists())

    def test_web_no_link_on_bad_or_incomplete_readiness(self):
        for body in ("raise SystemExit(1)", "print('NOT READY')", "print('READY', end='')"):
            self.web_stub(body)
            result = self.run_serve("demo", "--client=web", "--port=0")
            self.assertEqual(result.returncode, 1)
            self.assertNotIn("web link", result.stderr)
            self.assertFalse(list(Path(self.home).glob("*.url")))
        self.web_stub("import time; print('RE', end='', flush=True); time.sleep(60)")
        proc, _, _ = self.start("demo", "--client=web", "--port=0")
        proc.terminate()
        self.assertEqual(proc.wait(8), 0)
        self.assertFalse(list(Path(self.home).glob("*.url")))

    def test_voice_is_explicit_and_needs_both_local_components(self):
        self.assertEqual(self.run_serve("demo", "--voice").returncode, 2)
        creds = dict(TELEGRAM_BOT_TOKEN="synthetic-bot", TELEGRAM_ALLOWED_CHAT_IDS="42")
        args = ("demo", "--client", "telegram", "--voice")
        self.assertIn("setup voice", self.run_serve(*args, **creds).stderr)
        bundle = (Path(self.home) / ".local/share/h-agent/telegram-voice"
                  / ("bryce-v1-" + sys.implementation.cache_tag))
        bundle.mkdir(mode=0o700, parents=True)
        (bundle / "lib").mkdir()
        for suffix in ("", ".json"):
            (bundle / ("en_US-bryce-medium.onnx" + suffix)).touch()
        self.assertIn("voice support", self.run_serve(*args, **creds).stderr)
        (Path(self.home) / "ui/h_ui/surfaces/telegram/voice.py").touch()
        proc, _, _ = self.start(*args, **creds)
        record = Path(self.home) / "client.json"
        for _ in range(100):
            if record.exists() and record.stat().st_size:
                break
            time.sleep(0.05)
        env = json.loads(record.read_text())["env"]
        self.assertIn("TELEGRAM_VOICE_HELPER", env)
        self.assertEqual(env["TELEGRAM_VOICE_DIR"], str(bundle))
        self.assertEqual(env["TELEGRAM_VOICE_MAX_CHARS"], "3000")
        proc.terminate()
        self.assertEqual(proc.wait(10), 0)

    def test_spaced_edge_preserves_a_session_named_edge(self):
        creds = dict(TELEGRAM_BOT_TOKEN="synthetic-bot", TELEGRAM_ALLOWED_CHAT_IDS="42")

        def launch(*args):
            return self.run_serve("--client", "telegram", *args, **creds).stderr

        self.assertIn("setup voice'", launch("--voice", "edge", "--port", "0"))
        self.assertIn("setup voice edge'", launch("--voice", "edge", "bot"))
        self.assertIn("setup voice edge'", launch("bot", "--voice", "edge"))
        self.assertIn("setup voice edge'", launch("--voice", "edge", "--port", "0", "edge"))
        self.assertIn("exactly one SESSION", launch("--voice", "other", "bot"))
        self.assertIn("exactly one SESSION", launch("--voice", "edge", "bot", "extra"))
        self.assertIn("exactly one SESSION", launch("--voice=edge"))

    def test_edge_requires_explicit_selection_and_separate_setup(self):
        creds = dict(TELEGRAM_BOT_TOKEN="synthetic-bot", TELEGRAM_ALLOWED_CHAT_IDS="42")
        args = ("demo", "--client", "telegram")
        self.assertEqual(self.run_serve("demo", "--voice=edge").returncode, 2)
        for invalid in [("--voice=other",), ("--voice=",), ("--voice", "--voice=edge"),
                        ("--voice=edge", "--voice")]:
            self.assertEqual(self.run_serve(*args, *invalid, **creds).returncode, 2)
        self.assertIn("setup voice edge", self.run_serve(*args, "--voice=edge", **creds).stderr)
        root = Path(self.home) / ".local/share/h-agent/telegram-voice"
        bundle = root / ("edge-v1-" + sys.implementation.cache_tag)
        bundle.mkdir(mode=0o700, parents=True)
        (bundle / "lib/edge_tts").mkdir(parents=True)
        (bundle / "lib/edge_tts/__init__.py").touch()
        (Path(self.home) / "ui/h_ui/surfaces/telegram/voice.py").touch()
        # An Edge installation cannot turn an ordinary --voice launch into an online call.
        self.assertIn("setup voice'", self.run_serve(*args, "--voice", **creds).stderr)
        record = Path(self.home) / "client.json"
        for flags in [("--voice=edge",), ("--voice", "edge")]:
            proc, _, lines = self.start("--client", "telegram", *flags, "bot", **creds)
            self.assertIn("Microsoft", "".join(lines))
            self.assertIn("session bot on ", "".join(lines))
            for _ in range(100):
                if record.exists() and record.stat().st_size:
                    break
                time.sleep(0.05)
            env = json.loads(record.read_text())["env"]
            self.assertEqual(env["TELEGRAM_VOICE_DIR"], str(bundle))
            self.assertEqual(env["TELEGRAM_VOICE_MAX_CHARS"], "3000")
            proc.terminate()
            self.assertEqual(proc.wait(10), 0)
            record.unlink()

    def test_temporary_token_and_clean_stop(self):
        proc, url, lines = self.start("demo", "--port", "0")
        path = re.search(r"bearer token in (\S+)", "".join(lines)).group(1)
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        token = Path(path).read_text().strip()
        self.assertNotIn(token, "".join(lines))
        self.assertEqual(self.get(url + "/healthz"), 200)
        self.assertEqual(self.get(url + "/api/v1/capabilities"), 401)
        self.assertEqual(self.get(url + "/api/v1/capabilities", token), 200)
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(20), 0)
        self.assertFalse(os.path.exists(path))
        self.assertRaises(OSError, socket.create_connection, ("127.0.0.1", int(url.rsplit(":", 1)[1])), 2)

    def test_given_token_and_busy_port(self):
        proc, url, lines = self.start("demo", H_AGENT_SERVE_TOKEN="given-token-0123456789")
        self.assertNotIn("bearer token in", "".join(lines))
        self.assertEqual(self.get(url + "/api/v1/capabilities", "given-token-0123456789"), 200)
        busy = self.run_serve("--port", url.rsplit(":", 1)[1], "demo")
        self.assertEqual(busy.returncode, 1, busy.stderr)
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(20), 0)

    def test_client_gets_only_its_environment_and_stops_with_the_service(self):
        proc, url, _ = self.start("--client", "telegram", "demo", TELEGRAM_BOT_TOKEN="synthetic-bot",
                                  TELEGRAM_ALLOWED_CHAT_IDS="42", TELEGRAM_API_BASE="http://127.0.0.1:9/bot",
                                  OPENAI_API_KEY="synthetic-hosted", PYTHONPATH="/nowhere")
        record = Path(self.home) / "client.json"
        for _ in range(100):
            if record.exists() and record.stat().st_size:
                break
            time.sleep(0.1)
        client = json.loads(record.read_text())
        self.assertEqual(set(client["env"]), {"PATH", "HOME", "LANG", "BACKEND_URL", "BACKEND_TOKEN",
                                              "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_IDS",
                                              "TELEGRAM_API_BASE"})
        self.assertEqual(client["env"]["BACKEND_URL"], url)
        proc.send_signal(signal.SIGHUP)
        self.assertEqual(proc.wait(20), 0)
        self.assertRaises(ProcessLookupError, os.kill, client["pid"], 0)

    def test_runs_get_the_caller_environment_without_service_secrets(self):
        fake = Path(self.home) / "bin"
        fake.mkdir()
        (fake / "claude").write_text("""#!/bin/sh
cat >/dev/null
for k in H_AGENT_SERVE_TOKEN BACKEND_URL BACKEND_TOKEN TELEGRAM_BOT_TOKEN TELEGRAM_ALLOWED_CHAT_IDS \\
    TELEGRAM_API_BASE TELEGRAM_VOICE_HELPER TELEGRAM_VOICE_DIR TELEGRAM_VOICE_MAX_CHARS \\
    H_UI_WEB_BIND H_UI_WEB_LAUNCH_TOKEN AGENT_NAME; do eval "v=\\${$k+set}"; echo "$k=$v"; done >"$HOME/run-env"
pwd >>"$HOME/run-env"
echo '{"type":"result","subtype":"success","is_error":false,"result":"synthetic answer"}'
""")
        (fake / "claude").chmod(0o700)
        token = "given-token-0123456789"
        proc, url, _ = self.start("demo", PATH=f"{fake}:{os.environ['PATH']}", AGENT_CLI="claude",
                                  AGENT_MCP="0", AGENT_CAPTURE="0", AGENT_NAME="caller",
                                  H_AGENT_SERVE_TOKEN=token, BACKEND_URL="http://127.0.0.1:1",
                                  BACKEND_TOKEN="synthetic", TELEGRAM_BOT_TOKEN="synthetic",
                                  H_UI_WEB_LAUNCH_TOKEN="synthetic", H_UI_WEB_BIND="127.0.0.1:9001",
                                  TELEGRAM_VOICE_HELPER="synthetic", TELEGRAM_VOICE_DIR="synthetic",
                                  TELEGRAM_VOICE_MAX_CHARS="123",
                                  TELEGRAM_ALLOWED_CHAT_IDS="42", TELEGRAM_API_BASE="http://127.0.0.1:2")
        request = urllib.request.Request(url + "/api/v1/runs", json.dumps({"prompt": "hi"}).encode(),
                                         {"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            run = json.load(response)["run_id"]
        for _ in range(100):
            with urllib.request.urlopen(urllib.request.Request(
                    f"{url}/api/v1/runs/{run}", headers={"Authorization": f"Bearer {token}"}), timeout=10) as r:
                state = json.load(r)
            if state["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(state["status"], "completed", state)
        lines = Path(self.home, "run-env").read_text().splitlines()
        self.assertEqual([line for line in lines if line.endswith("=set")], ["AGENT_NAME=set"])
        self.assertEqual(lines[-1], self.home)
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(20), 0)

    def test_client_exit_stops_the_service(self):
        Path(self.home, "exit-now").touch()
        proc, url, _ = self.start("demo", "--client=telegram", TELEGRAM_BOT_TOKEN="synthetic-bot",
                                  TELEGRAM_ALLOWED_CHAT_IDS="42")
        self.assertEqual(proc.wait(20), 1)
        self.assertRaises(OSError, socket.create_connection, ("127.0.0.1", int(url.rsplit(":", 1)[1])), 2)

    def test_named_and_default_bot_selection(self):
        config = Path(self.home) / "config path"
        self.env["XDG_CONFIG_HOME"] = str(config)
        directory = config / "h-agent" / "clients" / "telegram"
        for parent in (config, config / "h-agent", directory.parent, directory):
            parent.mkdir(mode=0o700)
        for name, chat in (("default", 101), ("work", 202)):
            path = directory / (name + ".json")
            path.write_text(json.dumps({"bot_token": f"42:SYNTHETIC_{chat}", "allowed_chat_id": chat}))
            path.chmod(0o600)
        legacy = {"TELEGRAM_BOT_TOKEN": "42:SYNTHETIC_303", "TELEGRAM_ALLOWED_CHAT_IDS": "303"}
        (Path(self.home) / "exit-now").touch()
        record = Path(self.home) / "client.json"
        for selector, extra, expected in (("telegram", {}, "101"), ("telegram", legacy, "303"),
                                          ("telegram:work", legacy, "202"), ("telegram:default", legacy, "101")):
            result = self.run_serve("demo", "--client=" + selector, **extra)
            self.assertEqual(result.returncode, 1)  # stub exits after recording
            self.assertNotIn("SYNTHETIC_", result.stdout + result.stderr)
            client_env = json.loads(record.read_text())["env"]
            self.assertEqual(client_env["TELEGRAM_ALLOWED_CHAT_IDS"], expected)
            self.assertNotIn("TELEGRAM_API_BASE", client_env)
            record.unlink()
        for selector, extra in (("telegram:missing", legacy), ("telegram:", legacy),
                                ("telegram:../work", {}), ("telegram:a:b", {}),
                                ("telegram", {"TELEGRAM_ALLOWED_CHAT_IDS": "101"}),
                                ("telegram", {"TELEGRAM_BOT_TOKEN": "42:SYNTHETIC_303"})):
            result = self.run_serve("--client", selector, "demo", **extra)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("SYNTHETIC_", result.stdout + result.stderr)
            self.assertNotIn("http://127.0.0.1", result.stderr)
            self.assertFalse(record.exists())
        self.assertEqual(self.run_serve("--client", "telegram", "--client", "telegram:work",
                                        "demo").returncode, 2)

    def test_client_refusals_before_binding(self):
        base = {"TELEGRAM_BOT_TOKEN": "synthetic-bot", "TELEGRAM_ALLOWED_CHAT_IDS": "42"}
        for change in ({"TELEGRAM_ALLOWED_CHAT_IDS": "1,2"}, {"TELEGRAM_ALLOWED_CHAT_IDS": "-5"},
                       {"TELEGRAM_BOT_TOKEN": ""}, {"TELEGRAM_API_BASE": "https://api.telegram.org"},
                       {"H_AGENT_UI_PATH": "/nonexistent"}, {"H_AGENT_UI_PATH": "relative"}):
            result = self.run_serve("--client", "telegram", "demo", **dict(base, **change))
            self.assertEqual(result.returncode, 2, (change, result.stderr))
            self.assertNotIn("http://127.0.0.1", result.stderr, change)
        # A disposable h_ui without the client shadows any installed one.
        empty = Path(self.home) / "empty-ui" / "h_ui"
        empty.mkdir(parents=True)
        (empty / "__init__.py").write_text("")
        result = self.run_serve("--client", "telegram", "demo", H_AGENT_UI_PATH=str(empty.parent), **base)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("(h_ui.surfaces.telegram)", result.stderr)


if __name__ == "__main__":
    unittest.main()
