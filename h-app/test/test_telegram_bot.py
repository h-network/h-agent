# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import json
import os
from pathlib import Path
import tempfile
import threading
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
        text, action, audio = self.api.call_args_list[-3:]
        self.assertEqual(text.args[1]["text"], "hello")
        self.assertEqual(action.args, ("sendChatAction", {"chat_id": 11, "action": "record_voice"}))
        self.assertEqual(audio.args, ("sendVoice", {"chat_id": 11, "voice": b"ogg"}))
        render.side_effect = ValueError("sensitive diagnostic")
        self.bot.execute(11, Task(), turn, 6)
        self.assertIn("Voice reply unavailable", self.api.call_args.args[1]["text"])
        self.assertNotIn("sensitive diagnostic", str(self.api.call_args_list))
        self.api.reset_mock()
        render.side_effect = lambda text, cancelled: (cancelled.set() or b"late")
        self.bot.execute(11, Task(), turn, 7)
        methods = [c.args[0] for c in self.api.call_args_list]
        self.assertNotIn("sendVoice", methods)
        edits = [c.args[1]["text"] for c in self.api.call_args_list if c.args[0] == "editMessageText"]
        self.assertEqual(edits[-1], "hello")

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

    def test_live_bubble_sequence_tools_cancel_storage_failed_and_whitespace(self):
        self.client.submit.return_value = "run-1"
        turn = {"provider": "claude", "conversation_id": "tg-test", "prompt": "check"}

        # Cancelled run preserves streamed partial text, clears Stop off the polling thread, and skips voice.
        self.bot = self.make_bot(voice=True)
        self.send("/status")
        self.api.reset_mock()
        task = Task()
        self.bot.active[11] = task
        cleared = threading.Event()
        original_api = self.api.side_effect

        def track_api(method, body):
            if method == "editMessageReplyMarkup":
                cleared.set()
            return {"message_id": 88}

        self.api.side_effect = track_api

        def cancel_mid_stream(_run_id):
            yield {"type": "assistant.delta", "text": "Partial answer"}
            self.bot.cancel(task)
            self.assertTrue(cleared.wait(timeout=1.0))
            yield {"type": "assistant.delta", "text": " ignored"}
            yield {"type": "run.cancelled"}

        self.client.events.side_effect = cancel_mid_stream
        with patch("h_agent.telegram_bot.telegram_voice.render") as render:
            self.bot.execute(11, task, turn, 1)
            render.assert_not_called()
        self.api.side_effect = original_api
        methods = [c.args[0] for c in self.api.call_args_list]
        self.assertIn("editMessageReplyMarkup", methods)
        self.assertNotIn("sendVoice", methods)
        self.assertEqual(self.api.call_args_list[-1].args[0], "editMessageText")
        self.assertEqual(self.api.call_args_list[-1].args[1]["text"], "Partial answer\n\n⏹ Stopped.")
        self.assertEqual(self.api.call_args_list[-1].args[1]["reply_markup"], {"inline_keyboard": []})

        # Cancelled before start does not submit a run or attach Stop.
        self.api.reset_mock()
        self.client.submit.reset_mock()
        pre_cancelled = Task()
        pre_cancelled.cancelled.set()
        self.bot.execute(11, pre_cancelled, turn, 2)
        self.client.submit.assert_not_called()
        self.assertEqual(len(self.api.call_args_list), 1)
        self.assertEqual(self.api.call_args_list[0].args[1]["text"], "⏹ Stopped.")
        self.assertNotIn("reply_markup", self.api.call_args_list[0].args[1])

        # storage_failed preserves response; whitespace-only completion or storage_failed degrades safely.
        self.client.events.side_effect = None
        for event, expected in [
            ({"type": "run.failed", "error": {"code": "storage_failed"}, "response": "Kept"},
             "Could not save this exchange.\n\nKept"),
            ({"type": "run.failed", "error": {"code": "storage_failed"}, "response": "   \n"},
             "Run failed · storage_failed"),
            ({"type": "run.completed", "response": "   \n\t"}, "Completed without text."),
        ]:
            self.api.reset_mock()
            self.client.events.return_value = [event]
            self.bot.execute(11, Task(), turn, 3)
            self.assertEqual(self.api.call_args_list[-1].args[1]["text"], expected)

    @patch("h_agent.telegram_bot.telegram_voice.render", return_value=b"ogg")
    def test_activity_toggle_is_private_persistent_and_independent_of_text_and_voice(self, render):
        self.bot = self.make_bot(voice=True)
        self.send("/status")
        self.assertIn("Activity · On", self.api.call_args.args[1]["text"])
        self.assertIn("🛠 Activity · On", str(self.api.call_args.args[1]["reply_markup"]))
        self.send("/activity invalid", 2)
        self.assertIn("Use /activity on or /activity off.", self.api.call_args.args[1]["text"])
        self.send("🛠 Activity · On", 3)
        self.send("🛠 Activity · On", 3)  # Telegram redelivery
        self.bot = self.make_bot(voice=True)
        self.send("/status", 4)
        self.assertIn("Activity · Off", self.api.call_args.args[1]["text"])
        self.assertIn("🛠 Activity · Off", str(self.api.call_args.args[1]["reply_markup"]))
        # Chat 22 stays unaffected (default On).
        self.bot.handle({"update_id": 5, "message": {"chat": {"type": "private", "id": 22},
                                                     "from": {"id": 22}, "text": "/status"}})
        self.assertIn("Activity · On", self.api.call_args.args[1]["text"])

        # With Activity Off in chat 11, tool events are muted while streamed text and voice still work.
        self.api.reset_mock()
        self.client.submit.return_value = "run-muted"
        self.client.events.return_value = [
            {"type": "tool.started", "tool": "Bash", "call_id": "c1"},
            {"type": "tool.completed", "tool": "Bash", "call_id": "c1"},
            {"type": "assistant.delta", "text": "streamed"},
            {"type": "run.completed", "response": "final answer"},
        ]
        turn = {"provider": "claude", "conversation_id": "tg-test", "prompt": "run"}
        self.bot.execute(11, Task(), turn, 6)
        texts = [c.args[1]["text"] for c in self.api.call_args_list if c.args[0] in ("sendMessage", "editMessageText")]
        self.assertFalse(any("Bash" in t or "🛠" in t for t in texts), texts)
        self.assertIn("streamed", texts)
        self.assertEqual(texts[-1], "final answer")
        render.assert_called_once()
        self.assertEqual(self.api.call_args_list[-1].args, ("sendVoice", {"chat_id": 11, "voice": b"ogg"}))

        self.send("/activity on", 7)
        self.assertTrue(self.bot.state["11"]["activity"])

    def test_eye_receipt_reacts_only_after_admitted_submit_off_polling_thread(self):
        from h_agent.jobs import Problem
        from h_agent.telegram_api import TelegramError

        self.send("/status")
        self.api.reset_mock()

        # Unauthorized, group, commands, sticky button, callbacks, busy, and duplicate never react.
        self.bot.handle({"update_id": 10, "message": {"message_id": 100, "chat": {"type": "private", "id": 999},
                                                      "from": {"id": 999}, "text": "unauth"}})
        self.bot.handle({"update_id": 11, "message": {"message_id": 101, "chat": {"type": "group", "id": 11},
                                                      "from": {"id": 11}, "text": "group"}})
        self.bot.handle({"update_id": 12, "message": {"message_id": 102, "chat": self.chat,
                                                      "from": {"id": 11}, "text": "/status"}})
        self.bot.handle({"update_id": 13, "message": {"message_id": 103, "chat": self.chat,
                                                      "from": {"id": 11}, "text": "🛠 Activity · On"}})
        self.tap("expired:0", mid=88)
        self.bot.active[11] = Task(message_id=88, run_id="busy")
        self.bot.handle({"update_id": 14, "message": {"message_id": 104, "chat": self.chat,
                                                      "from": {"id": 11}, "text": "while busy"}})
        self.bot.active.pop(11)
        reactions = [c for c in self.api.call_args_list if c.args[0] == "setMessageReaction"]
        self.assertEqual(reactions, [])

        # Admitted prompt reacts off the polling thread after submit, even when Activity is muted.
        polling_tid = threading.get_ident()
        react_tids = []
        done = threading.Event()
        self.send("/activity off", 15)
        self.api.reset_mock()

        def tracking_api(method, body):
            if method == "setMessageReaction":
                react_tids.append(threading.get_ident())
                return {}
            return {"message_id": 88}

        self.api.side_effect = tracking_api
        self.client.submit.return_value = "run-ok"
        self.client.events.return_value = [{"type": "run.completed", "response": "ok"}]

        real_execute = self.bot.execute

        def wrapped_execute(*args):
            try:
                return real_execute(*args)
            finally:
                done.set()

        self.bot.execute = wrapped_execute
        self.bot.handle({"update_id": 16, "message": {"message_id": 505, "chat": self.chat,
                                                      "from": {"id": 11}, "text": "hello"}})
        self.assertTrue(done.wait(timeout=2.0))
        self.assertEqual(len(react_tids), 1)
        self.assertNotEqual(react_tids[0], polling_tid)
        reactions = [c.args for c in self.api.call_args_list if c.args[0] == "setMessageReaction"]
        self.assertEqual(reactions, [(
            "setMessageReaction",
            {"chat_id": 11, "message_id": 505, "reaction": [{"type": "emoji", "emoji": "👀"}]},
        )])
        # Redelivery of update_id=16 does not resubmit or react again.
        self.api.reset_mock()
        self.client.submit.reset_mock()
        self.bot.handle({"update_id": 16, "message": {"message_id": 505, "chat": self.chat,
                                                      "from": {"id": 11}, "text": "hello"}})
        self.client.submit.assert_not_called()
        self.assertEqual([c for c in self.api.call_args_list if c.args[0] == "setMessageReaction"], [])

        # Rejected submit never reacts.
        self.bot.execute = real_execute
        self.api.reset_mock()
        self.client.submit.side_effect = Problem(429, "busy")
        self.bot.execute(11, Task(prompt_message_id=506),
                         {"provider": "claude", "conversation_id": "tg-test", "prompt": "hi"}, 17)
        self.assertEqual([c for c in self.api.call_args_list if c.args[0] == "setMessageReaction"], [])

        # Unavailable reactions (400) do not disrupt the run or cause double submit.
        self.api.reset_mock()
        self.client.submit.reset_mock()
        self.client.submit.side_effect = None
        self.client.submit.return_value = "run-ok2"
        self.client.events.return_value = [{"type": "run.completed", "response": "still works"}]

        def fail_reaction(method, body):
            if method == "setMessageReaction":
                raise TelegramError(400)
            return {"message_id": 88}

        self.api.side_effect = fail_reaction
        self.bot.execute(11, Task(prompt_message_id=507),
                         {"provider": "claude", "conversation_id": "tg-test", "prompt": "hi"}, 18)
        self.client.submit.assert_called_once()
        self.assertEqual(self.api.call_args_list[-1].args[1]["text"], "still works")
