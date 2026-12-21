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
from h_agent_client import client_path, load_client, save_client, telegram_api_base, validate_name  # noqa: E402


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


if __name__ == "__main__":
    unittest.main()
