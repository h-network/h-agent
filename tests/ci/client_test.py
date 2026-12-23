# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Named client storage checks with synthetic credentials and disposable homes."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "h-app"))
from h_agent_client import (client_path, load_client, load_serve_token, save_client, save_serve_token,  # noqa: E402
                             serve_token_path, telegram_api_base, validate_name)


WORK = {"bot_token": "42:SYNTHETIC_sample", "allowed_chat_id": 123}
OTHER = {"bot_token": "53:SYNTHETIC_other", "allowed_chat_id": 456}


class ClientStorage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": tmp.name, "XDG_CONFIG_HOME": ""})
        env.start()
        self.addCleanup(env.stop)
        self.root = self.home / ".config/h-agent/clients/telegram"

    def test_paths_and_independent_configs(self):
        path = self.root / "work.json"
        self.assertEqual(client_path("telegram", "work"), path)
        with self.assertRaises(FileNotFoundError):
            load_client("telegram", "work")
        self.assertFalse((self.home / ".config").exists())
        self.assertEqual(save_client("telegram", "work", WORK), path)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for directory in (self.root, self.root.parent):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        save_client("telegram", "default", dict(OTHER, allowed_chat_id="456"))
        self.assertEqual(load_client("telegram", "default"), OTHER)
        self.assertEqual(load_client("telegram", "work"), WORK)
        os.environ["XDG_CONFIG_HOME"] = str(self.home / "custom config")
        custom = save_client("telegram", "work", OTHER)
        self.assertEqual(custom, self.home / "custom config/h-agent/clients/telegram/work.json")
        self.assertEqual(load_client("telegram", "work"), OTHER)
        self.assertEqual(json.loads(path.read_text()), WORK)

    def test_invalid_inputs_create_nothing(self):
        self.assertEqual(validate_name("a" * 128), "a" * 128)
        for name in ("", None, ".hidden", "-x", "a..b", "a/b", "a:b", "å", "a" * 129):
            with self.assertRaises(ValueError):
                save_client("telegram", name, WORK)
        with self.assertRaises(ValueError):
            save_client("../telegram", "work", WORK)
        for data in ({}, dict(WORK, extra=1), dict(WORK, bot_token="123:short"),
                     *(dict(WORK, allowed_chat_id=v) for v in (0, -10, "1,2", True, None, 1.0, 10**20))):
            with self.assertRaises(ValueError):
                save_client("telegram", "work", data)
        for config in ("relative", f"{self.home}/../elsewhere"):
            os.environ["XDG_CONFIG_HOME"] = config
            with self.assertRaises(ValueError):
                save_client("telegram", "work", WORK)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_api_base_loopback_only(self):
        os.environ.pop("TELEGRAM_API_BASE", None)
        self.assertIsNone(telegram_api_base())
        for url in ("http://127.0.0.1", "http://localhost:65535/bot/"):
            os.environ["TELEGRAM_API_BASE"] = url
            self.assertEqual(telegram_api_base(), url.rstrip("/"))
        for url in ("", "http://127.0.0.1:0", "http://localhost:65536", "http://localhost:bad",
                    "https://api.telegram.org", "http://localhost.example", "http://localhost@evil",
                    "http://user@localhost", "http://localhost/?key", "http://localhost/#fragment",
                    "http://localhost/\n", "http://localhost/\t"):
            os.environ["TELEGRAM_API_BASE"] = url
            with self.assertRaises(ValueError):
                telegram_api_base()

    def test_malformed_file_never_echoed_or_replaced(self):
        path = save_client("telegram", "work", WORK)
        for raw in (b"\xff", b"[" * 1500, b" " * 4097, json.dumps(WORK).encode()[:-1],
                    b'{"allowed_chat_id": 2,' + json.dumps(WORK).encode()[1:]):
            path.write_bytes(raw)
            for fn, args in ((load_client, {}), (save_client, {"data": OTHER, "replace": True})):
                with self.assertRaises(ValueError) as caught:
                    fn("telegram", "work", **args)
                self.assertNotIn(WORK["bot_token"], str(caught.exception))
            self.assertEqual(path.read_bytes(), raw)

    def test_unsafe_files_and_ancestors_refused(self):
        path = save_client("telegram", "work", WORK)
        outside = self.home / "outside"
        path.rename(outside)

        def refused():
            with self.assertRaises(OSError):
                load_client("telegram", "work")
            with self.assertRaises(OSError):
                save_client("telegram", "work", OTHER, replace=True)
            self.assertEqual(json.loads(outside.read_text()), WORK)

        path.symlink_to(outside)
        refused()
        path.unlink()
        os.link(outside, path)
        refused()
        path.unlink()
        os.mkfifo(path, 0o600)
        refused()
        path.unlink()
        path.mkdir()
        refused()
        path.rmdir()
        path.write_text(outside.read_text())
        path.chmod(0o644)
        refused()
        path.chmod(0o600)
        for parent, mode in ((self.root, 0o755), (self.root.parent.parent, 0o775)):
            parent.chmod(mode)
            refused()
            parent.chmod(0o700)
        original = self.root.parent.rename(self.home / "original")
        self.root.parent.symlink_to(original)
        refused()

    def test_creation_race_and_atomic_replacement(self):
        def create(n):
            try:
                save_client("telegram", "work", dict(WORK, allowed_chat_id=n))
            except FileExistsError:
                return None
            return n

        with ThreadPoolExecutor(max_workers=8) as pool:
            winners = [n for n in pool.map(create, range(1, 9)) if n]
        self.assertEqual(winners, [load_client("telegram", "work")["allowed_chat_id"]])
        path = self.root / "work.json"
        original = path.read_bytes()
        with patch("os.replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            save_client("telegram", "work", OTHER, replace=True)
        self.assertEqual(path.read_bytes(), original)
        self.assertEqual(list(self.root.iterdir()), [path])
        save_client("telegram", "work", OTHER, replace=True)
        self.assertEqual(load_client("telegram", "work"), OTHER)


class ServeTokens(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        env = patch.dict(os.environ, {"HOME": tmp.name, "XDG_CONFIG_HOME": ""})
        env.start()
        self.addCleanup(env.stop)
        self.root = self.home / ".config/h-agent/serve"

    def test_create_keep_rotate_and_lookup(self):
        path = self.root / "demo.token"
        self.assertEqual(serve_token_path("demo"), path)
        self.assertIsNone(load_serve_token("demo"))
        self.assertFalse((self.home / ".config").exists())
        self.assertEqual(save_serve_token("demo"), (path, "created"))
        token = load_serve_token("demo")
        self.assertRegex(token, r"^[A-Za-z0-9_-]{43}$")
        self.assertEqual(path.read_text(), token + "\n")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        for directory in (self.root, self.root.parent):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        before = path.stat()
        self.assertEqual(save_serve_token("demo"), (path, "kept"))
        self.assertEqual(load_serve_token("demo"), token)
        after = path.stat()
        self.assertEqual((before.st_ino, before.st_mtime_ns), (after.st_ino, after.st_mtime_ns))
        self.assertEqual(save_serve_token("demo", rotate=True), (path, "rotated"))
        self.assertNotEqual(load_serve_token("demo"), token)
        self.assertEqual(save_serve_token("other"), (self.root / "other.token", "created"))
        self.assertNotEqual(load_serve_token("other"), load_serve_token("demo"))
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["demo.token", "other.token"])
        os.environ["XDG_CONFIG_HOME"] = str(self.home / "custom config")
        self.assertIsNone(load_serve_token("demo"))
        self.assertEqual(save_serve_token("demo")[0], self.home / "custom config/h-agent/serve/demo.token")

    def test_session_names(self):
        self.assertEqual(save_serve_token("a" * 200)[1], "created")
        self.assertEqual(save_serve_token("-x.y_z")[1], "created")
        for name in ("", None, ".hidden", "a..b", "a/b", "a:b", "å", "a" * 201, "a b"):
            for call in (serve_token_path, load_serve_token, save_serve_token):
                with self.assertRaises(ValueError, msg=(call.__name__, name)):
                    call(name)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["-x.y_z.token", "a" * 200 + ".token"])

    def test_malformed_tokens_need_rotate(self):
        path = self.root / "demo.token"
        save_serve_token("demo")
        for body in (b"", b"\n", b"short\n", b"a" * 43, b"a" * 43 + b"\n\n", b"a" * 43 + b"\nb" * 43 + b"\n",
                     b"a" * 20 + b" " + b"a" * 22 + b"\n", b"a" * 43 + b"\r\n", b"a" * 257 + b"\n",
                     "é".encode() * 22 + b"\n"):
            path.write_bytes(body)
            with self.assertRaises(ValueError, msg=body):
                load_serve_token("demo")
            with self.assertRaises(ValueError, msg=body):
                save_serve_token("demo")
            self.assertEqual(path.read_bytes(), body)
        self.assertEqual(save_serve_token("demo", rotate=True)[1], "rotated")
        self.assertRegex(load_serve_token("demo"), r"^[A-Za-z0-9_-]{43}$")
        path.write_bytes(b"x" * 32 + b"\n")
        self.assertEqual(load_serve_token("demo"), "x" * 32)

    def test_unsafe_files_and_directories(self):
        path = self.root / "demo.token"
        save_serve_token("demo")
        token = load_serve_token("demo")
        outside = self.home / "outside"
        outside.write_text("y" * 43 + "\n")
        outside.chmod(0o600)
        path.unlink()
        path.symlink_to(outside)
        for call in (load_serve_token, save_serve_token, lambda n: save_serve_token(n, rotate=True)):
            with self.assertRaises(OSError):
                call("demo")
        self.assertTrue(path.is_symlink())
        self.assertEqual(outside.read_text(), "y" * 43 + "\n")
        path.unlink()
        os.mkfifo(path, 0o600)
        with self.assertRaises(OSError):
            load_serve_token("demo")  # never blocks on a FIFO
        with self.assertRaises(OSError):
            save_serve_token("demo", rotate=True)
        path.unlink()
        path.write_text(token + "\n")
        for mode in (0o644, 0o640, 0o400):
            path.chmod(mode)
            with self.assertRaises(PermissionError, msg=oct(mode)):
                load_serve_token("demo")
            with self.assertRaises(PermissionError, msg=oct(mode)):
                save_serve_token("demo", rotate=True)
        path.chmod(0o600)
        os.link(path, self.home / "second-link")
        with self.assertRaises(PermissionError):
            load_serve_token("demo")
        (self.home / "second-link").unlink()
        self.assertEqual(load_serve_token("demo"), token)
        self.root.chmod(0o755)
        with self.assertRaises(PermissionError):
            load_serve_token("demo")
        self.root.chmod(0o700)
        self.root.rename(self.home / "real-serve")
        self.root.symlink_to(self.home / "real-serve")
        for call in (load_serve_token, save_serve_token):
            with self.assertRaises(PermissionError):
                call("demo")

    def test_concurrent_creation_yields_one_token(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: save_serve_token("demo")[1], range(8)))
        self.assertEqual(sorted(results), ["created"] + ["kept"] * 7)
        self.assertEqual([p.name for p in self.root.iterdir()], ["demo.token"])
        token = load_serve_token("demo")
        with patch("os.replace", side_effect=OSError("interrupted")), self.assertRaises(OSError):
            save_serve_token("demo", rotate=True)
        self.assertEqual(load_serve_token("demo"), token)
        self.assertEqual([p.name for p in self.root.iterdir()], ["demo.token"])


if __name__ == "__main__":
    unittest.main()
