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

    def test_inference_prompt_only_asks_for_url_if_enabled(self):
        url = "http://localhost:8000"
        with patch("builtins.input", side_effect=[""]) as prompt:
            self.assertEqual(telegram.inference_url(""), "")
            prompt.assert_called_once_with("Use local inference? [y/N]: ")
        with patch("builtins.input", side_effect=["invalid", "YES", url]) as prompt:
            self.assertEqual(telegram.inference_url(""), url)
            self.assertEqual(prompt.call_args.args[0], "Local inference URL: ")
        with patch("builtins.input", side_effect=["", ""]) as prompt:
            self.assertEqual(telegram.inference_url(url), url)
            self.assertIn("[Y/n]", prompt.call_args_list[0].args[0])
        with patch("builtins.input", side_effect=["y", ""]), self.assertRaises(ValueError):
            telegram.inference_url("")

    def test_setup_checks_for_vendor_before_prompting_for_secrets(self):
        with patch("h_agent.telegram.read_config", return_value={}), \
                patch("h_agent.telegram.shutil.which", return_value=None), \
                patch("h_agent.telegram.setup") as prompts, \
                patch("h_agent.telegram.signal.signal"), patch.dict("os.environ"):
            self.assertEqual(telegram.main(["setup"]), 1)
            prompts.assert_not_called()

    @patch("h_agent.telegram.shutil.which", return_value="/usr/bin/claude")
    def test_rerun_can_switch_from_local_to_hosted(self, _which):
        with tempfile.TemporaryDirectory() as workspace:
            old = dict(zip(telegram.KEYS, ("123:dummy", "11", "claude",
                                           "http://localhost:8000", "test", workspace)))
            with patch("sys.stdin.isatty", return_value=True), \
                    patch("getpass.getpass", return_value="") as hidden, \
                    patch("builtins.input", side_effect=["11, 22", "", "n", "", "", "", ""]):
                saved = telegram.setup(old)
            self.assertNotIn("123:dummy", hidden.call_args.args[0])
            self.assertEqual(saved["TELEGRAM_BOT_TOKEN"], "123:dummy")
            self.assertEqual(saved["TELEGRAM_ALLOWED_CHAT_IDS"], "11,22")
            self.assertEqual(saved["AGENT_PROVIDER_MODEL"], "")
            self.assertEqual(saved["AGENT_PROVIDER_URL"], "")

    @patch("h_agent.telegram.shutil.which", return_value="/usr/bin/claude")
    def test_explicit_permission_opt_in_and_cli_list(self, _which):
        with tempfile.TemporaryDirectory() as workspace, patch("sys.stdin.isatty", return_value=False):
            answers = ["123:dummy", "11", "claude", "n", workspace, "claude, codex", "wrong", "y", ""]
            with patch("builtins.input", side_effect=answers):
                data = telegram.setup({})
            self.assertEqual(data["AGENT_SKIP_PERMISSIONS"], "1")
            self.assertEqual(data["H_AGENT_TELEGRAM_CLIS"], "claude,codex")
            with patch("builtins.input", side_effect=[""] * 8):
                self.assertEqual(telegram.setup(data), data)
            with patch("builtins.input", side_effect=[""] * 6 + ["no", ""]):
                self.assertEqual(telegram.setup(data)["AGENT_SKIP_PERMISSIONS"], "0")
            for bad in [{"H_AGENT_TELEGRAM_VOICE": "y"}, {"AGENT_SKIP_PERMISSIONS": "true"}, {"H_AGENT_TELEGRAM_CLIS": "grok"},
                        {"H_AGENT_TELEGRAM_CLIS": "claude,unknown"}]:
                with self.assertRaises(ValueError):
                    telegram.validate(dict(data, **bad))

    @patch("h_agent.telegram.telegram_voice.install")
    @patch("h_agent.telegram.shutil.which", return_value="/usr/bin/claude")
    def test_voice_setup_opt_in_and_saved_default(self, _which, install):
        with tempfile.TemporaryDirectory() as workspace, patch("sys.stdin.isatty", return_value=False):
            answers = ["123:dummy", "11", "claude", "n", workspace, "claude", "n", ""]
            with patch("builtins.input", side_effect=answers) as prompt:
                data = telegram.setup({})
            self.assertIn("voice replies with Bryce at 1.2×? [y/N]", prompt.call_args.args[0])
            self.assertEqual(data["H_AGENT_TELEGRAM_VOICE"], "0")
            install.assert_not_called()
            with patch("builtins.input", side_effect=[""] * 7 + ["yes"]):
                data = telegram.setup(data)
            self.assertEqual(data["H_AGENT_TELEGRAM_VOICE"], "1")
            install.assert_called_once_with()
            with patch("builtins.input", side_effect=[""] * 8) as prompt:
                self.assertEqual(telegram.setup(data), data)
            self.assertIn("[Y/n]", prompt.call_args.args[0])
            install.reset_mock()
            with patch("builtins.input", side_effect=[""] * 7 + ["n"]):
                self.assertEqual(telegram.setup(data)["H_AGENT_TELEGRAM_VOICE"], "0")
            install.assert_not_called()

    @patch("h_agent.telegram.telegram_voice.install", side_effect=ValueError("private diagnostic"))
    @patch("h_agent.telegram.shutil.which", return_value="/usr/bin/claude")
    def test_voice_setup_failure_offers_text_without_reentering_credentials(self, _which, _install):
        with tempfile.TemporaryDirectory() as workspace, patch("sys.stdin.isatty", return_value=False):
            answers = ["123:dummy", "11", "claude", "n", workspace, "claude", "n", "y"]
            with patch("builtins.input", side_effect=answers + [""]):
                data = telegram.setup({})
            self.assertEqual(data["H_AGENT_TELEGRAM_VOICE"], "0")
            self.assertEqual(data["TELEGRAM_BOT_TOKEN"], "123:dummy")
            with patch("builtins.input", side_effect=answers + ["n"]), self.assertRaisesRegex(ValueError, "cancelled"):
                telegram.setup({})

    def test_legacy_config_keeps_vendor_checks_and_single_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "telegram.env"
            path.write_text("H_AGENT_PROVIDER=claude\nTELEGRAM_BOT_TOKEN=123:dummy\n"
                            "TELEGRAM_ALLOWED_CHAT_IDS=11\nWORKSPACE=/tmp\n"
                            "AGENT_PROVIDER_URL=\nAGENT_PROVIDER_MODEL=\n")
            path.chmod(0o600)
            data = telegram.read_config(path)
            self.assertEqual(data["AGENT_SKIP_PERMISSIONS"], "0")
            self.assertEqual(data["H_AGENT_TELEGRAM_CLIS"], "claude")
            self.assertEqual(data["H_AGENT_TELEGRAM_VOICE"], "0")

    def test_codex_setup_only_initializes_new_standalone_workspaces(self):
        with tempfile.TemporaryDirectory() as tmp, patch("h_agent.telegram.shutil.which", return_value="git"), \
                patch("h_agent.telegram.subprocess.run") as git:
            root = Path(tmp)
            telegram.prepare_workspace(root, ["codex"])
            telegram.prepare_workspace(root / "plain", ["claude"])
            git.assert_not_called()
            telegram.prepare_workspace(root / "new", ["codex"])
            git.assert_called_once()
            self.assertEqual(git.call_args.args[0][:2], ["git", "init"])
            (root / ".git").mkdir()
            telegram.prepare_workspace(root / "nested", ["codex"])
            git.assert_called_once()
