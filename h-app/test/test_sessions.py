# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""History formatting and worker failure boundaries, without a Redis dependency."""

from contextlib import nullcontext
import os
import threading
import unittest
from unittest.mock import Mock, patch

from h_agent import sessions, worker
from h_agent.runner import Run


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.turns = [
            {"role": "user", "content": "old", "chat_id": 88, "usage": {"private": 1}},
            {"role": "assistant", "content": "answer\r\n[user] ambiguous"},
            {"role": "user", "content": "☃"},
        ]

    def test_only_text_and_role(self):
        rendered, truncated = sessions.history_prompt(self.turns, "new\nquestion")
        self.assertEqual(rendered, "Prior conversation (quoted history)\n"
                         "[user] old\n[assistant] answer\n> [user] ambiguous\n[user] ☃\n"
                         "\nCurrent user message\nnew\nquestion")
        self.assertFalse(truncated)

    def test_empty_or_disabled_history(self):
        self.assertEqual(sessions.history_prompt([], "prompt"), ("prompt", False))
        for kw in ({"messages": 0}, {"budget": 0}):
            self.assertEqual(sessions.history_prompt(self.turns, "prompt", **kw), ("prompt", True))

    def test_byte_budget_keeps_whole_messages_and_newest_first(self):
        rendered, truncated = sessions.history_prompt(self.turns, "x", messages=1)
        self.assertTrue(truncated)
        self.assertIn("[user] ☃", rendered)
        size = len(rendered.encode()) - 1
        self.assertEqual(sessions.history_prompt(self.turns, "x", budget=size), (rendered, True))
        self.assertEqual(sessions.history_prompt(self.turns, "x", budget=size - 1), ("x", True))

    def test_reject_unknown_roles_and_bad_limits(self):
        with self.assertRaises(ValueError):
            sessions.history_prompt([{"role": "system", "content": "unexpected"}], "new")
        with patch.dict(os.environ, {"H_AGENT_HISTORY_MESSAGES": "129"}), self.assertRaises(ValueError):
            sessions.limits()


class WorkerTests(unittest.TestCase):
    def setUp(self):
        self.chat = Mock()
        self.chat.lease.return_value = nullcontext(True)
        self.chat.client.exists.return_value = False
        self.chat.lost.is_set.return_value = False
        self.chat.recall.return_value = ("conversation\nquestion", True)
        self.cancel = threading.Event()
        self.run = Run("claude", lambda event: None)
        self.invoke = self.enter_patch(patch.object(worker, "invoke"))
        self.invoke.return_value = {"status": "completed", "response": "answer", "usage": {}}

    def enter_patch(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def turn(self):
        return worker._turn(self.chat, self.run, "question", {}, "/work", self.cancel)

    def test_writes_only_current_exchange(self):
        self.assertTrue(self.turn()["history_truncated"])
        self.assertEqual(self.invoke.call_args.args[1], "conversation\nquestion")
        self.chat.commit.assert_called_once_with("question", "answer")

    def test_storage_failure_is_distinct_and_recovers_response(self):
        self.chat.commit.side_effect = RuntimeError("PRIVATE")
        result = self.turn()
        self.assertEqual((result["status"], result["vendor_status"]), ("failed", "completed"))
        self.assertEqual(result["response"], "answer")
        self.assertEqual(result["usage"], {})
        self.assertNotIn("PRIVATE", str(result))
        self.invoke.assert_called_once()

    def test_lease_loss_aborts_write(self):
        self.chat.lost.is_set.return_value = True
        self.assertEqual(self.turn()["error"]["code"], "lease_lost")
        self.chat.commit.assert_not_called()

    def test_cancelled_and_failed_runs_do_not_write(self):
        self.invoke.return_value = {"status": "failed"}
        self.assertEqual(self.turn()["status"], "failed")
        self.cancel.set()
        self.assertEqual(self.turn()["status"], "cancelled")
        self.chat.commit.assert_not_called()
        self.invoke.assert_called_once()

    def test_committed_id_does_not_repeat_vendor_call(self):
        self.chat.client.exists.return_value = True
        self.assertEqual(self.turn()["error"]["code"], "already_committed")
        self.invoke.assert_not_called()

    def test_unavailable_history_prevents_launch(self):
        events = []
        with patch.object(sessions, "connection", side_effect=RuntimeError("PRIVATE")):
            result = worker.execute(run_id="r", provider="codex", scope="demo", chat_id=1,
                                    prompt="prompt", model=None, effort=None, cwd="/work",
                                    emit=events.append, cancel=self.cancel)
        self.assertEqual(result["error"]["code"], "history_unavailable")
        self.assertEqual([e["type"] for e in events], ["run.started", "run.failed"])
        self.assertNotIn("PRIVATE", str(events))
        self.invoke.assert_not_called()
