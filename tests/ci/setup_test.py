# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise setup in a real terminal with recording CLIs and a local Bot API."""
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


class Terminal(unittest.TestCase):
    def start(self, *args, provider="telegram"):
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        try:
            self.proc = subprocess.Popen([LAUNCHER, "setup", provider, *args], env=self.env,
                                         stdin=slave, stdout=slave, stderr=slave, start_new_session=True)
        finally:
            os.close(slave)
        self.addCleanup(self.proc.wait, timeout=5)
        self.addCleanup(self.proc.kill)
        self.master, self.output, self.offset = master, b"", 0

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
        while prompt.encode() not in self.output[self.offset:]:
            self.assertTrue(self.read(), "setup exited before " + prompt)
        self.offset = self.output.index(prompt.encode(), self.offset) + len(prompt)
        os.write(self.master, (answer + "\n").encode())

    def finish(self, status):
        self.assertEqual(self.proc.wait(timeout=10), status)
        while self.read():
            pass
        self.assertNotIn(b"Traceback", self.output)


class Setup(Terminal):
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
                           (["telegram", "one", "two"], 2), (["voice", "--help"], 0),
                           (["voice", "unknown"], 2), (["voice", "edge", "other"], 2)):
            result = subprocess.run([LAUNCHER, "setup", *args], input=TOKEN.encode(),
                                    env=self.env, capture_output=True, timeout=5)
            self.assertEqual(result.returncode, code)
            self.assertFalse(TOKEN.encode() in result.stdout + result.stderr)
        self.assertFalse(self.api.calls)
        self.assertFalse(self.folder.exists())


class ProviderSetup(Terminal):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = dict(HOME=tmp.name, XDG_CONFIG_HOME=tmp.name + "/config dir",
                        PATH=tmp.name + os.pathsep + os.environ["PATH"],
                        AGENT_CAPTURE="0", AGENT_MCP="0", LANG="C.UTF-8")
        self.accounts = self.home / "config dir/h-agent/accounts"
        self.calls = self.home / "calls"
        for provider in ("claude", "codex", "grok", "agy"):
            exe = self.home / provider
            exe.write_text(r'''#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
cli = Path(sys.argv[0]).name
env = os.environ
root = env.get({"claude":"CLAUDE_CONFIG_DIR","codex":"CODEX_HOME","grok":"GROK_HOME"}.get(cli,""))
values = {"12345:TEST_SETUP_ONLY":"first", "12345:TEST_SETUP_ONLY2":"second"}
assert not any("TEST_SETUP_ONLY" in arg for arg in sys.argv)
if "--with-api-key" in sys.argv:
    assert values[sys.stdin.read().strip()] == "first"
    print("must not relay vendor diagnostics", file=sys.stderr)
with (Path.home() / "calls").open("a") as out:
    print(json.dumps([cli,root,sys.argv[1:],values.get(env.get("CLAUDE_CODE_OAUTH_TOKEN")),
                      values.get(env.get("XAI_API_KEY"))]),file=out)
if "-p" in sys.argv:
    print(json.dumps(dict(type="result",subtype="success",is_error=False,result=sys.stdin.read())))
sys.exit(int(env.get("TEST_EXIT",0)))
''')
            exe.chmod(0o700)

    def last(self):
        return json.loads(self.calls.read_text().splitlines()[-1])

    def call(self, *args, status=0, **env):
        p = subprocess.run([LAUNCHER, *args], env=dict(self.env, **env), cwd=self.home,
                           input="", capture_output=True, text=True, timeout=8)
        self.assertNotIn(TOKEN, p.stdout + p.stderr)
        self.assertEqual(p.returncode, status, p.stderr)
        return p.stdout

    def test_account_overview_is_read_only(self):
        self.assertEqual(self.call("account", "list").splitlines(), [
            "CLI       ACCOUNTS", "claude    default", "codex     default",
            "grok      default", "agy       default"])
        self.assertFalse(self.accounts.exists())
        for name in ("work", "lab"):
            self.call("account", "prepare", "codex", name)
        (self.accounts / "codex/link").symlink_to(self.accounts / "codex/lab")
        self.assertEqual(self.call("account", "list").splitlines()[2], "codex     default, lab, work")
        self.assertEqual(self.call("account", "list", "codex"), "default\nlab\nwork\n")
        for extra in (("",), ("invalid",), ("codex", "extra")):
            self.call("account", "list", *extra, status=2)
        self.assertFalse(self.calls.exists())

    def test_setup_two_accounts_and_select_without_leaks(self):
        self.start(provider="claude")
        self.answer("Profile name [default]: ", "")
        self.answer("Enter to skip): ", TOKEN)
        self.answer("Add another profile?", "y")
        self.answer("Profile name: ", "work")
        self.answer("Enter to skip): ", TOKEN + "2")
        self.answer("Add another profile?", "")
        self.finish(0)
        self.assertEqual(self.call("account", "list", "claude"), "default\nwork\n")
        self.assertEqual(self.call("account", "list", "codex"), "default\n")
        self.assertFalse(self.calls.exists())
        self.call("claude")
        self.assertEqual(self.last()[3:], ["first", None])
        self.call("claude", AGENT_ACCOUNT="work")
        self.assertEqual(self.last()[1], str(self.accounts / "claude/work"))
        self.assertEqual(self.last()[3:], ["second", None])
        out = self.call("run", "claude", "--account", "work", "--json", "literal prompt")
        self.assertEqual(json.loads(out)["response"], "literal prompt")
        self.assertEqual(self.last()[3:], ["second", None])
        self.call("account", "status", "claude", "work")
        self.assertEqual(self.last()[2:], [["auth", "status"], "second", None])
        self.call("claude", CLAUDE_CONFIG_DIR=str(self.home / ".claude-mesh"))
        self.assertEqual(self.last()[3:], [None, None])
        self.call("claude", CLAUDE_CODE_OAUTH_TOKEN=TOKEN + "2")
        self.assertEqual(self.last()[3:], ["second", None])
        self.call("run", "claude", "local", AGENT_PROVIDER_URL="http://127.0.0.1:9", AGENT_PROVIDER_MODEL="test")
        self.assertEqual(self.last()[3:], [None, None])
        self.call("claude", "mcp", "list")
        self.assertEqual(self.last()[3:], [None, None])

    def test_grok_keep_replace_and_clear(self):
        path = self.accounts / "grok/work/.h-agent-token"
        for value, expected in ((TOKEN, "first"), ("", "first"), (TOKEN + "2", "second"), ("-", None)):
            self.start(provider="grok")
            self.answer("Profile name [default]: ", "work")
            self.answer("): ", value)
            if value == TOKEN + "2":
                self.answer("Replace the saved token", "y")
            if value == "-":
                self.answer("Clear the saved token", "y")
                self.answer("Sign in now", "")
            self.answer("Add another profile?", "")
            self.finish(0)
            if expected:
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            else:
                self.assertFalse(path.exists())
            self.call("run", "grok", "--account", "work", "hello")
            self.assertEqual(self.last()[3:], [None, expected])

    def test_codex_native_login_and_key_stdin(self):
        for value, option in (("", "--device-auth"), (TOKEN, "--with-api-key")):
            self.start(provider="codex")
            self.answer("Profile name [default]: ", "work")
            self.answer("Enter to skip): ", value)
            self.answer("Replace any existing Codex" if value else "Sign in now", "y")
            self.answer("Add another profile?", "")
            self.finish(0)
            self.assertNotIn(b"vendor diagnostics", self.output)
            folder = self.accounts / "codex/work"
            self.assertEqual(self.last(), ["codex", str(folder), ["login", option], None, None])
            self.assertEqual(list(folder.iterdir()), [])

    def test_login_defaults_only_when_name_is_omitted(self):
        for cli, args in (("claude", ["auth", "login"]), ("codex", ["login", "--device-auth"]),
                          ("grok", ["login"]), ("agy", ["login"])):
            with self.subTest(cli=cli):
                root = None if cli == "agy" else str(self.accounts / cli / "default")
                self.call("account", "login", cli, AGENT_ACCOUNT="work")
                self.assertEqual(self.last()[:3], [cli, root, args])
                self.call("account", "login", cli, "default")
                self.assertEqual(self.last()[:3], [cli, root, args])
                self.call("account", "login", cli, "--native", "option")
                self.assertEqual(self.last()[:3], [cli, root, [*args[:args.index("login")+1], "--native", "option"]])
        before = self.calls.read_text()
        for args in (("login",), ("login", "unknown"), ("login", "codex", ""),
                     ("status", "codex"), ("prepare", "codex"), ("login", "agy", "work")):
            self.call("account", *args, status=2)
        self.call("account", "login", "codex", CODEX_HOME=str(self.home / "other"), status=3)
        self.assertEqual(self.calls.read_text(), before)

    def test_native_login_fails_without_exposing_key(self):
        self.env["TEST_EXIT"] = "1"
        self.start(provider="codex")
        self.answer("Profile name [default]: ", "work")
        self.answer("Enter to skip): ", TOKEN)
        self.answer("Replace any existing Codex", "yes")
        self.finish(1)
        self.assertIn(b"Sign-in failed", self.output)
        self.assertNotIn(b"vendor diagnostics", self.output)
        self.assertNotIn(b"Add another profile", self.output)

    def test_unsafe_saved_token_refuses_setup_and_launch(self):
        self.call("account", "prepare", "grok", "work")
        path = self.accounts / "grok/work/.h-agent-token"
        outside = self.home / "outside"
        outside.write_text(TOKEN)
        outside.chmod(0o600)
        for kind in ("symlink", "fifo", "hardlink", "public"):
            if kind == "symlink":
                path.symlink_to(outside)
            elif kind == "fifo":
                os.mkfifo(path, mode=0o600)
            elif kind == "hardlink":
                os.link(outside, path)
            else:
                path.write_text(TOKEN)
                path.chmod(0o644)
            self.call("run", "grok", "--account", "work", "hello", status=1)
            self.call("account", "status", "grok", "work", status=1)
            self.start(provider="grok")
            self.answer("Profile name [default]: ", "work")
            self.finish(1)
            path.unlink()
        self.assertFalse(self.calls.exists())
        self.assertEqual(outside.read_text(), TOKEN)

    def test_native_default_and_bad_input(self):
        self.start(provider="agy")
        self.finish(0)
        self.assertEqual(self.last(), ["agy", None, ["login"], None, None])
        self.assertEqual(self.call("account", "list", "agy"), "default\n")
        self.call("setup", "claude", status=2)
        self.call("setup", "codex", "unexpected", status=2)
        self.start(provider="claude")
        self.answer("Profile name [default]: ", "../work")
        self.finish(1)
        self.start(provider="claude")
        self.answer("Profile name [default]: ", "work")
        self.answer("Enter to skip): ", "\x04")
        self.finish(1)
        self.assertFalse(self.accounts.exists())


class SetupServe(unittest.TestCase):
    """h-agent setup serve SESSION [--rotate], no terminal needed."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = {"HOME": tmp.name, "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "TMPDIR": tmp.name}
        self.path = self.home / ".config/h-agent/serve/demo.token"

    def run_setup(self, *args, status=0):
        p = subprocess.run([LAUNCHER, "setup", "serve", *args], env=self.env, cwd=self.home,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        self.assertEqual(p.returncode, status, p.stdout + p.stderr)
        if self.path.exists() and not self.path.is_symlink() and self.path.is_file():
            body = self.path.read_text(errors="replace").strip()
            if body:
                self.assertNotIn(body, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def test_create_keep_rotate_without_printing_the_token(self):
        out = self.run_setup("demo")
        self.assertIn(f"Saved token for demo at {self.path}", out)
        first = self.path.read_text()
        self.assertRegex(first, r"^[A-Za-z0-9_-]{43}\n$")
        self.assertIn("Kept existing token at", self.run_setup("demo"))
        self.assertEqual(self.path.read_text(), first)
        out = self.run_setup("--rotate", "demo")
        self.assertIn("Rotated token at", out)
        self.assertIn("Restart 'h-agent serve demo'", out)
        self.assertNotEqual(self.path.read_text(), first)
        self.assertIn("Rotated token at", self.run_setup("demo", "--rotate"))
        self.assertIn(str(self.home / ".config/h-agent/serve/-x.token"), self.run_setup("--", "-x"))
        self.assertIn("usage: h-agent setup", self.run_setup("--help"))

    def test_usage_errors_and_unsafe_files(self):
        for args in ((), ("a", "b"), ("--bogus", "demo"), ("--rotate", "--rotate", "demo"), ("-x",),
                     ("../x",), ("a" * 201,), ("a/b",)):
            self.run_setup(*args, status=2)
        self.assertFalse((self.home / ".config").exists())
        self.run_setup("demo")
        self.path.write_text("not a token\n")
        self.assertIn("--rotate", self.run_setup("demo", status=1))
        self.assertEqual(self.path.read_text(), "not a token\n")
        self.run_setup("--rotate", "demo")
        outside = self.home / "outside"
        outside.write_text("z" * 43 + "\n")
        self.path.unlink()
        self.path.symlink_to(outside)
        self.assertIn("Check ownership and permissions", self.run_setup("--rotate", "demo", status=1))
        self.assertEqual(outside.read_text(), "z" * 43 + "\n")


if __name__ == "__main__":
    unittest.main()
