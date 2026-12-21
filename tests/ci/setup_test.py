# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the setup terminal and a loopback-only Telegram Bot API."""
import http.server
import json
import os
from pathlib import Path
import pty
import re
import select
import subprocess
import tempfile
import threading
import time
import unittest

LAUNCHER = str(Path(__file__).resolve().parents[2] / "h-app/h-agent")
TOKEN = "12345:TEST_SETUP_ONLY"
BOT = {"id": 12345, "is_bot": True, "username": "demo_bot"}
CHAT = {"id": 678, "type": "private"}


class BotAPI(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        method = self.path.rsplit("/", 1)[-1]
        params = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.calls.append((method, params))
        status = self.server.status
        if self.path != f"/bot{TOKEN}/{method}":
            status = 401
        if method == "getUpdates":
            if params.get("offset") == 0:
                self.server.ready.wait(timeout=5)
                sender = {"id": CHAT["id"], "is_bot": False}
                message = {"text": "/start " + self.server.code, "from": sender, "chat": CHAT}
                candidates = [
                    dict(message, text="/start stale"),
                    dict(message, chat=dict(CHAT, type="group")),
                    dict(message, **{"from": dict(sender, is_bot=True)}),
                    dict(message, **{"from": dict(sender, id=900)}),
                    message,
                    {"text": "next prompt"},
                ]
                result = [{"update_id": i, "message": m} for i, m in enumerate(candidates, 10)]
            else:
                result = []
        else:
            result = BOT if method == "getMe" else CHAT
        self.send_response(status)
        if status == 302:
            self.send_header("Location", "/redirect/" + TOKEN)
        self.end_headers()
        self.wfile.write(json.dumps({"ok": status == 200, "result": result,
                                     "description": "must not echo " + TOKEN}).encode())


class Setup(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.folder = self.home / "xdg path/h-agent/clients/telegram"
        self.api = http.server.HTTPServer(("127.0.0.1", 0), BotAPI)
        self.api.status = 200
        self.api.calls = []
        self.api.ready = threading.Event()
        self.api.code = ""
        thread = threading.Thread(target=self.api.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)
        self.addCleanup(self.api.ready.set)
        self.env = dict(HOME=tmp.name, PATH=os.environ["PATH"], LANG="C.UTF-8",
                        XDG_CONFIG_HOME=str(self.home / "xdg path"),
                        TELEGRAM_API_BASE=f"http://127.0.0.1:{self.api.server_port}",
                        AGENT_CLI="unknown", AGENT_LAUNCH_PROFILE="missing")

    def start(self, *args):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        try:
            self.proc = subprocess.Popen([LAUNCHER, "setup", "telegram", *args], env=self.env,
                                         stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        finally:
            os.close(slave)
        self.addCleanup(self.proc.wait, timeout=5)
        self.addCleanup(self.proc.kill)
        self.master, self.output = master, b""

    def read(self):
        if not select.select([self.master], [], [], 5)[0]:
            self.fail("timed out waiting for setup")
        try:
            block = os.read(self.master, 4096)
        except OSError:
            return False  # PTYs report EIO after the child exits on Linux.
        self.output += block
        self.assertFalse(TOKEN.encode() in self.output, "setup exposed the token")
        return bool(block)

    def answer(self, prompt, answer):
        while prompt.encode() not in self.output:
            self.assertTrue(self.read(), "setup exited before " + prompt)
        os.write(self.master, (answer + "\n").encode())

    def finish(self, status):
        self.assertEqual(self.proc.wait(timeout=10), status)
        while self.read():
            pass
        self.assertNotIn(b"Traceback", self.output)

    def test_auto_pair_ignores_unrelated_updates_and_confirms_through_match(self):
        self.start("work")
        self.answer("(hidden): ", TOKEN)
        self.answer("[Enter to pair automatically]: ", "")
        while b"Waiting up to" not in self.output:
            self.assertTrue(self.read())
        code = re.search(rb"/start ([A-Za-z0-9_-]+)", self.output)[1].decode()
        self.assertIn(f"https://t.me/demo_bot?start={code}".encode(), self.output)
        self.api.code = code
        self.api.ready.set()
        self.answer("Allow this chat and save?", "YeS")
        self.finish(0)
        self.assertEqual([method for method, _ in self.api.calls], ["getMe", "getUpdates", "getUpdates"])
        self.assertEqual(self.api.calls[-1][1]["offset"], 15)
        path = self.folder / "work.json"
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(path.read_text()), {"bot_token": TOKEN, "allowed_chat_id": 678})
        self.assertIn(b"--client telegram:work", self.output)

    def test_manual_default_and_replace_requires_consent(self):
        self.start()
        self.answer("(hidden): ", TOKEN)
        self.answer("Private chat ID [", "678")
        self.answer("Allow this chat and save?", "y")
        self.finish(0)
        self.assertEqual(self.api.calls, [("getMe", {}), ("getChat", {"chat_id": 678})])
        target = self.folder / "default.json"
        original = target.read_bytes()
        self.start()
        self.answer("Replace this configuration?", "")
        self.finish(1)
        self.assertEqual(len(self.api.calls), 2)
        self.start("default")
        self.answer("Replace this configuration?", "yes")
        self.answer("(hidden): ", TOKEN)
        self.answer("Private chat ID [", "678")
        self.answer("Allow this chat and save?", "")
        self.finish(1)
        self.assertEqual(target.read_bytes(), original)
        inode = target.stat().st_ino
        self.start("default")
        self.answer("Replace this configuration?", "yes")
        self.answer("(hidden): ", TOKEN)
        self.answer("Private chat ID [", "678")
        self.answer("Allow this chat and save?", "y")
        self.finish(0)
        self.assertNotEqual(target.stat().st_ino, inode)
        self.assertEqual(target.read_bytes(), original)

    def test_mismatch_refusal_eof_and_invalid_token(self):
        for chat in ("900", "-5", "1,2"):
            self.start("lab")
            self.answer("(hidden): ", TOKEN)
            self.answer("Private chat ID [", chat)
            self.finish(1)
        self.start()
        self.answer("(hidden): ", TOKEN)
        self.answer("Private chat ID [", "678")
        self.answer("Allow this chat and save?", "\x04")
        self.finish(1)
        self.start()
        self.answer("(hidden): ", "invalid")
        self.finish(1)
        self.assertEqual(len(self.api.calls), 6)
        self.assertFalse(self.folder.exists())

    def test_api_errors_are_redacted_and_never_redirect(self):
        for status in (302, 401, 409, 500):
            self.api.status = status
            self.start()
            self.answer("(hidden): ", TOKEN)
            self.finish(1)
        self.assertEqual(len(self.api.calls), 4)
        self.assertFalse(self.folder.exists())

    def test_usage_and_nonterminal(self):
        for args, code in ((["--help"], 0), (["telegram", "--help"], 0), ([], 2),
                           (["telegram"], 2), (["other"], 2), (["telegram", "../x"], 2),
                           (["telegram", "one", "two"], 2)):
            result = subprocess.run([LAUNCHER, "setup", *args], input=TOKEN.encode(),
                                    env=self.env, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, code)
            self.assertFalse(TOKEN.encode() in result.stdout + result.stderr)
        self.assertFalse(self.api.calls)
        self.assertFalse(self.folder.exists())


if __name__ == "__main__":
    unittest.main()
