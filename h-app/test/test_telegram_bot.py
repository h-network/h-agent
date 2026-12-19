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
        self.info = {"model": {"allowed": ["alpha", "beta"]}, "efforts": ["high", "low"]}
        self.client = Mock()
        self.api = Mock(return_value={"message_id": 88})
        self.bot = self.make_bot()
        self.chat = {"type": "private", "id": 11}

    def make_bot(self):
        return Bot(self.api, self.client, self.info, {"provider": "claude"}, {11, 22}, "123")

    def send(self, text, uid=1):
        self.bot.handle({"update_id": uid, "message": {"chat": self.chat, "from": {"id": 11}, "text": text}})

    def tap(self, data, mid=88, sender=11):
        self.bot.handle({"callback_query": {"from": {"id": sender}, "id": "test", "data": data,
                                          "message": {"chat": self.chat, "message_id": mid}}})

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
        self.assertFalse(saved["recall"])
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_draft_is_replaced_on_failure_or_long_reply(self):
        self.client.submit.return_value = "id"
        turn = {"conversation_id": "tg-test", "prompt": "private"}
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
