# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Setup checks use no Telegram account, vendor CLI or external network."""

from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from h_agent import telegram


class TelegramSetupTests(unittest.TestCase):
    def test_private_literal_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config/telegram.env"
            data = dict.fromkeys(telegram.KEYS, "")
            data["WORKSPACE"] = "/path with spaces/$HOME=here"
            telegram.save_config(path, data)
            self.assertEqual(telegram.read_config(path), data)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            path.chmod(0o644)
            with self.assertRaises(ValueError):
                telegram.read_config(path)
            link = path.with_suffix(".link")
            link.symlink_to(path)
            path.chmod(0o600)
            with self.assertRaises(ValueError):
                telegram.read_config(link)

    @patch("h_agent.telegram.subprocess.run")
    def test_model_picker_keeps_previous_model_even_when_order_changes(self, probe):
        probe.return_value.returncode = 0
        probe.return_value.stdout = "other\nold\n"
        with patch("builtins.input", return_value=""):
            self.assertEqual(telegram.choose_model("http://localhost", "old"), "old")
        with patch("builtins.input", return_value="0"), self.assertRaises(ValueError):
            telegram.choose_model("http://localhost", "old")
        probe.return_value.returncode = 1
        with self.assertRaises(ValueError):
            telegram.choose_model("http://localhost", "old")

    @patch("h_agent.telegram.shutil.which", return_value="/usr/bin/claude")
    def test_rerun_can_switch_from_local_to_hosted(self, _which):
        with tempfile.TemporaryDirectory() as workspace:
            old = dict(zip(telegram.KEYS, ("123:dummy", "11", "claude",
                                           "http://localhost:8000", "test", workspace)))
            with patch("sys.stdin.isatty", return_value=True), \
                    patch("getpass.getpass", return_value="") as hidden, \
                    patch("builtins.input", side_effect=["11, 22", "", "hosted", ""]):
                saved = telegram.setup(old)
            self.assertNotIn("123:dummy", hidden.call_args.args[0])
            self.assertEqual(saved["TELEGRAM_BOT_TOKEN"], "123:dummy")
            self.assertEqual(saved["TELEGRAM_ALLOWED_CHAT_IDS"], "11,22")
            self.assertEqual(saved["AGENT_PROVIDER_MODEL"], "")
            self.assertEqual(saved["AGENT_PROVIDER_URL"], "")
