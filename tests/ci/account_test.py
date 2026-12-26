# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise named account storage without launching a vendor CLI."""

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


HELPER = Path(__file__).resolve().parents[2] / "h-app/h_agent_account.py"
sys.path.insert(0, str(HELPER.parent))
import h_agent_account as account


class AccountTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.env = {"HOME": tmp.name}
        self.root = self.home / ".config/h-agent/accounts"

    def call(self, action, cli="claude", name="work", status=0):
        result = subprocess.run([sys.executable, "-I", HELPER, action, cli, name],
                                env=self.env, text=True, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, status, result.stderr)
        if status:
            self.assertEqual(result.stdout, "")
            return result.stderr
        return result.stdout.rstrip("\n")

    def test_prepare_is_private_and_idempotent(self):
        path = self.root / "claude/work"
        self.assertEqual(self.call("path"), str(path))
        self.call("resolve", status=3)
        self.assertFalse(self.root.parent.parent.exists())
        with ThreadPoolExecutor(max_workers=4) as pool:
            paths = list(pool.map(self.call, ["prepare"] * 4))
        self.assertEqual(paths, [str(path)] * 4)
        for directory in (self.root, path.parent, path):
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        self.assertEqual(list(path.iterdir()), [])
        (path / "settings").write_text("keep")
        self.assertEqual(self.call("prepare"), str(path))
        self.assertEqual(self.call("resolve"), str(path))
        self.assertEqual((path / "settings").read_text(), "keep")

    @unittest.skipUnless(hasattr(os, "O_PATH"), "Linux traversal-only descriptors")
    def test_sandbox_ancestor_requires_traversal_only(self):
        real_open = os.open

        def guarded_open(path, flags, **kwargs):
            if path == "/" and not flags & os.O_PATH:
                raise PermissionError("directory reads on / denied")
            return real_open(path, flags, **kwargs)

        config = self.home / ".config"
        with patch.object(os, "open", guarded_open):
            with account.account_dir("codex", "work", "prepare", config=config) as (_, fd):
                self.assertEqual(os.listdir(fd), [])
            link = self.home / "link"
            link.symlink_to(self.home)
            with self.assertRaisesRegex(PermissionError, "symlink"):
                with account.account_dir("codex", "work", "resolve", config=link / ".config"):
                    self.fail("followed a symlink outside the config tree")

    def test_default_is_private_and_unseeded(self):
        for cli in ("claude", "codex", "grok"):
            path = self.root / cli / "default"
            self.assertEqual(self.call("path", cli, "default"), str(path))
            self.call("resolve", cli, "default", status=3)
            self.assertEqual(self.call("prepare", cli, "default"), str(path))
            self.assertEqual(self.call("resolve", cli, "default"), str(path))
            self.assertEqual(list(path.iterdir()), [])
            path.chmod(0o755)
            self.call("prepare", cli, "default", status=1)
        self.call("prepare", "agy", "default", status=2)

    def test_group_writable_parents_are_identified_and_unchanged(self):
        for parent in (self.root.parent.parent, self.root.parent):
            parent.mkdir()
            parent.chmod(0o775)
            message = self.call("prepare", name="default", status=1)
            self.assertIn(f"chmod go-w {parent}", message)
            self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o775)
            self.assertEqual(list(parent.iterdir()), [])
            parent.chmod(0o755)

    def test_invalid_requests_do_not_create_accounts(self):
        for name in ("", "../work", ".hidden", "-x", "a/b", "a..b"):
            self.call("prepare", name=name, status=2)
        self.call("prepare", cli="agy", status=2)
        self.assertEqual(list(self.home.iterdir()), [])

    def test_xdg_and_unsafe_entries(self):
        config = self.home / "custom config"
        config.mkdir()
        config.chmod(0o755)
        self.env["XDG_CONFIG_HOME"] = str(config)
        root = config / "h-agent/accounts"
        self.assertEqual(self.call("prepare", "codex"), str(root / "codex/work"))
        self.assertEqual(stat.S_IMODE(config.stat().st_mode), 0o755)
        (root / "grok").symlink_to(self.home)
        for action in ("prepare", "resolve"):
            message = self.call(action, "grok", status=1)
            self.assertIn("symlink", message)
            self.assertIn(str(root / "grok"), message)
            self.assertNotIn("chmod", message)
        self.assertFalse((self.home / "work").exists())
        account = root / "codex/work"
        account.chmod(0o755)
        message = self.call("prepare", "codex", status=1)
        self.assertIn("0700", message)
        self.assertIn(str(account), message)
        self.assertNotIn("go-w", message)
        self.assertEqual(stat.S_IMODE(account.stat().st_mode), 0o755)


if __name__ == "__main__":
    unittest.main()
