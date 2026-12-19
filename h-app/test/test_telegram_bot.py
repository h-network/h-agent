# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from h_agent.telegram_bot import Bot, Task, UNCERTAIN


class BotTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = patch.dict(os.environ, XDG_STATE_HOME=tmp.name)
        env.start()
        self.addCleanup(env.stop)
        self.info = {"model": {"allowed": ["alpha", "beta"]}, "efforts": ["high", "low"], "turns": {"default": 3, "max": 10}}
        self.client = Mock()
        self.api = Mock(return_value={"message_id": 88})
        self.bot = self.make_bot()
        self.chat = {"type": "private", "id": 11}

    def make_bot(self, voice=False):
        return Bot(self.api, self.client, {"claude": self.info, "codex": self.info}, {"provider": "claude"}, {11, 22}, "123", voice=voice)

    def send(self, text, uid=1):
        self.bot.handle({"update_id": uid, "message": {"chat": self.chat, "from": {"id": 11}, "text": text}})

    def tap(self, data, mid=88, sender=11):
        self.bot.handle({"callback_query": {"from": {"id": sender}, "id": "test", "data": data,
                                          "message": {"chat": self.chat, "message_id": mid}}})

    def test_voice_requires_setup_and_mute_is_private_and_persistent(self):
        self.send("/voice on")
        self.assertIn("setup", self.api.call_args.args[1]["text"])
        self.assertNotIn("voice", self.bot.state["11"])
        self.bot = self.make_bot(voice=True)
        self.send("/status")
        self.assertIn("🔊 Voice · On", str(self.api.call_args.args[1]["reply_markup"]))
        self.send("🔊 Voice · On", 2)
        self.send("🔊 Voice · On", 2)  # Telegram redelivery
        self.bot = self.make_bot(voice=True)
        self.send("/status", 3)
        self.assertIn("🔊 Voice · Off", str(self.api.call_args.args[1]["reply_markup"]))
        self.bot.handle({"update_id": 4, "message": {"chat": {"type": "private", "id": 22},
                                                     "from": {"id": 22}, "text": "/status"}})
        self.assertIn("🔊 Voice · On", str(self.api.call_args.args[1]["reply_markup"]))
        self.send("/voice on", 5)
        self.assertTrue(self.bot.state["11"]["voice"])
        self.client.submit.assert_not_called()

    @patch("h_agent.telegram_bot.telegram_voice.render", return_value=b"ogg")
    def test_only_successful_final_text_is_spoken_and_text_arrives_first(self, render):
        self.bot = self.make_bot(voice=True)
        self.send("/start")
        turn = {"provider": "claude", "conversation_id": "tg-test", "prompt": "private"}
        self.client.submit.return_value = "id"
        for final in [{"type": "run.failed", "error": {"code": "storage_failed"}, "response": "unsaved"},
                      {"type": "run.cancelled"}, {"type": "run.completed", "response": ""}]:
            self.client.events.return_value = [final]
            self.bot.execute(11, Task(), turn, 1)
        self.send("/voice off", 2)
        self.client.events.return_value = [{"type": "assistant.delta", "text": "draft"},
                                           {"type": "run.completed", "response": "hello"}]
        self.bot.execute(11, Task(), turn, 3)
        render.assert_not_called()
        self.send("/voice on", 4)
        task = Task()
        self.bot.execute(11, task, turn, 5)
        render.assert_called_once_with("hello", task.cancelled)
        text, audio = self.api.call_args_list[-2:]
        self.assertEqual(text.args[1]["text"], "hello")
        self.assertEqual(audio.args, ("sendVoice", {"chat_id": 11, "voice": b"ogg"}))
        render.side_effect = ValueError("sensitive diagnostic")
        self.bot.execute(11, Task(), turn, 6)
        self.assertIn("Voice reply unavailable", self.api.call_args.args[1]["text"])
        self.assertNotIn("sensitive diagnostic", str(self.api.call_args_list))
        render.side_effect = lambda text, cancelled: (cancelled.set() or b"late")
        self.bot.execute(11, Task(), turn, 7)
        self.assertEqual(self.api.call_args.args[1]["text"], "hello")

    def test_callback_scope_and_expiry(self):
        self.send("/model")
        buttons = self.api.call_args.args[1]["reply_markup"]["inline_keyboard"]
        choice = buttons[2][0]["callback_data"]
        self.tap(choice, sender=22)
        self.tap(choice, mid=89)
        self.tap(choice + ":more")
        self.tap(choice.partition(":")[0] + ":-1")
        self.assertNotIn("model", self.bot.state["11"])
        self.tap(choice)
        self.assertEqual(self.bot.state["11"]["model"], "beta")
        self.tap(buttons[1][0]["callback_data"])
        self.assertEqual(self.bot.state["11"]["model"], "beta")
        self.assertIn("Expired", self.api.call_args.args[1]["text"])

    def test_stop_cannot_target_another_job(self):
        task = self.bot.active[11] = Task(message_id=88, run_id="current")
        self.tap(task.button, sender=22)
        self.tap(task.button, mid=90)
        self.tap("stop:old")
        self.client.cancel.assert_not_called()
        self.tap(task.button)
        self.client.cancel.assert_called_once_with("current")

    def test_existing_state_survives_and_replayed_recall_is_ignored(self):
        path = self.bot.path
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"11": {"session": "tg-old", "provider": "claude",
                                         "model": "gone", "effort": "high", "recent": [3]}}))
        self.bot = self.make_bot()
        self.send("/recall", 4)
        self.bot = self.make_bot()
        self.send("/recall", 4)
        saved = self.bot.state["11"]
        self.assertEqual(saved["session"], "tg-old")
        self.assertEqual(saved["effort"], "high")
        self.assertNotIn("model", saved)
        self.assertEqual(saved["history_turns"], 0)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_draft_is_replaced_on_failure_or_long_reply(self):
        self.client.submit.return_value = "id"
        turn = {"provider": "claude", "conversation_id": "tg-test", "prompt": "private"}
        self.client.events.side_effect = OSError("raw diagnostics")
        self.bot.execute(11, Task(), turn, 1)
        self.assertEqual(self.api.call_args.args[1]["text"], UNCERTAIN)
        self.api.reset_mock()
        final = "a" * 3999 + "😀end"
        self.client.events.side_effect = None
        self.client.events.return_value = [{"type": "assistant.delta", "text": "draft"},
                                           {"type": "run.completed", "response": final}]
        self.bot.execute(11, Task(), turn, 2)
        edit, rest = self.api.call_args_list[-2:]
        self.assertEqual(edit.args[1]["reply_markup"], {"inline_keyboard": []})
        self.assertEqual(edit.args[1]["text"] + rest.args[1]["text"], final)

    def choose(self, label):
        rows = self.api.call_args.args[1]["reply_markup"]["inline_keyboard"]
        self.tap(next(b["callback_data"] for row in rows for b in row if label in b["text"]))

    def test_switch_keeps_conversation_and_memory_across_restart(self):
        self.send("/model")
        self.choose("beta")
        self.send("/effort")
        self.choose("low")
        self.send("/memory")
        self.choose("1 turn")
        chat = self.bot.state["11"]
        self.send("⚙️ Codex", 10)
        self.assertEqual(chat["provider"], "codex")
        self.assertNotIn("effort", chat)
        self.assertNotIn("model", chat)
        self.bot = self.make_bot()
        with patch("h_agent.telegram_bot.threading.Thread") as thread:
            self.send("Read it", 11)
            turn = thread.call_args.kwargs["args"][2]
        self.assertEqual(turn, dict(conversation_id=chat["session"], provider="codex",
                                    history_turns=1, prompt="Read it"))
        self.send("🤖 Claude", 12)
        self.assertEqual(self.bot.state["11"]["provider"], "codex")

    def test_session_index_is_private_and_deletion_requires_confirmation(self):
        self.send("/rename Research")
        old = self.bot.state["11"]["session"]
        self.send("/new", 2)
        self.choose("Start fresh")
        self.bot = self.make_bot()
        self.bot.handle({"update_id": 3, "message": {"chat": {"type": "private", "id": 22},
                                                     "from": {"id": 22}, "text": "/sessions"}})
        self.assertNotIn("Research", str(self.api.call_args))
        self.send("/sessions", 4)
        self.assertNotIn(old, str(self.api.call_args))
        self.choose("Research")
        self.assertEqual(self.bot.state["11"]["session"], old)
        self.send("/sessions", 5)
        self.choose("Delete current")
        self.choose("Cancel")
        self.client.forget.assert_not_called()
        self.send("/sessions", 6)
        self.choose("Delete current")
        self.choose("Delete conversation")
        self.client.forget.assert_called_once_with(old)
        self.assertNotIn(old, self.make_bot().state["11"]["sessions"])

    def test_disabled_cli_and_stale_callbacks_cannot_change_selections(self):
        self.send("/model")
        old = self.bot.menus[11]["id"] + ":1"
        self.send("⚙️ Codex", 2)
        self.tap(old)
        self.send("💫 Agy", 3)
        chat = self.bot.state["11"]
        self.assertEqual(chat["provider"], "codex")
        self.assertNotIn("model", chat)
        self.client.submit.assert_not_called()

    def test_settings_are_read_only_and_profile_is_limited_to_grants(self):
        self.info["profiles"] = [{"name": "brief", "history": {"turns": 1}}]
        self.send("/profile")
        self.choose("brief")
        self.send("/settings")
        text = self.api.call_args.args[1]["text"]
        self.assertIn("Memory · 1 turn", text)
        self.assertIn("Controlled by external service", text)
        self.assertIn("Profile · brief", text)
        self.client.submit.assert_not_called()

    def test_usage_totals_are_separate_by_cli_and_session(self):
        self.send("/status")
        sid = self.bot.state["11"]["session"]
        for provider in ("claude", "codex", "claude"):
            self.bot.record_usage(11, dict(conversation_id=sid, provider=provider),
                                  {"usage": {"input_tokens": 7, "note": "secret", "calls": 1}})
        self.send("/usage")
        totals = self.api.call_args.args[1]["text"]
        self.assertIn("input_tokens: 14", totals)
        self.assertIn("codex · session", totals)
        self.assertNotIn("secret", totals)
        self.assertNotIn("calls: 2", totals)
        self.send("/new")
        self.choose("Start fresh")
        self.send("/usage")
        self.assertNotIn("input_tokens", self.api.call_args.args[1]["text"])

    def test_old_recall_off_survives_upgrade_and_failed_delete_preserves_chat(self):
        self.bot.path.parent.mkdir(parents=True)
        self.bot.path.write_text(json.dumps({"11": {"session": "tg-old", "recall": False}}))
        self.bot = self.make_bot()
        self.assertEqual(self.bot.state["11"]["history_turns"], 0)
        self.client.forget.side_effect = OSError("no connection")
        self.send("/sessions")
        self.choose("Delete current")
        self.choose("Delete conversation")
        self.assertIn("Action failed", self.api.call_args.args[1]["text"])
        self.assertEqual(self.bot.state["11"]["session"], "tg-old")

    def test_delete_chat_two_does_not_replace_it_or_resume_chat_one(self):
        self.send("/status")
        self.send("/new", 2)
        self.choose("Start fresh")
        chat = self.bot.state["11"]
        deleted = chat["session"]
        self.assertEqual(chat["sessions"][deleted], "Chat 2")
        self.send("/sessions", 3)
        self.choose("Delete current")
        self.choose("Delete conversation")
        self.client.forget.assert_called_once_with(deleted)
        self.assertEqual(list(chat["sessions"].values()), ["Chat 1"])
        self.assertIsNone(chat["session"])
        self.assertIn("Chat 2", self.api.call_args_list[-2].args[1]["text"])
        self.assertIn("No active chat", self.api.call_args.args[1]["text"])
        self.bot = self.make_bot()
        self.send("/sessions", 4)
        self.assertNotIn("Chat 2", str(self.api.call_args))
        self.assertNotIn("Delete current", str(self.api.call_args))
        self.choose("Chat 1")
        self.assertIn("Session · Chat 1", self.api.call_args.args[1]["text"])
        self.send("/new", 5)
        self.choose("Start fresh")
        self.assertIn("Session · Chat 3", self.api.call_args.args[1]["text"])

    def test_delete_last_session_stays_empty_until_prompt(self):
        path = self.bot.path
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({"11": {"session": "tg-old", "sessions": {"tg-old": "Chat 7"}}}))
        self.bot = self.make_bot()
        self.send("/delete")
        self.choose("Delete conversation")
        self.bot = self.make_bot()
        for uid, command in enumerate(("/status", "/usage", "/rename Test", "/delete", "/sessions"), 2):
            self.send(command, uid)
            self.assertEqual(self.bot.state["11"]["sessions"], {})
        self.assertIn("No saved conversations", self.api.call_args.args[1]["text"])
        self.client.submit.assert_not_called()
        with patch("h_agent.telegram_bot.threading.Thread") as thread:
            self.send("Start here", 8)
            turn = thread.call_args.kwargs["args"][2]
        self.assertNotEqual(turn["conversation_id"], "tg-old")
        self.assertEqual(self.make_bot().state["11"]["sessions"], {turn["conversation_id"]: "Chat 8"})
