# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the Telegram handoff without importing any optional UI package."""
from collections import namedtuple
from pathlib import Path
import sys
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "h-app"))
from h_agent_context import prepare_context
from h_agent_messages import MessageBuffer
from h_agent_telegram import BufferedChat


class Core:
    SubmitPrompt = namedtuple("SubmitPrompt", "chat_id text dedup_key")
    TurnTerminal = namedtuple("TurnTerminal", "turn_id outcome")
    TurnBusy = namedtuple("TurnBusy", "turn_id")
    TurnRejected = namedtuple("TurnRejected", "turn_id")
    SelectProvider = SetModel = SetEffort = SetMemory = SetHistoryAge = SetHistoryBudget = str
    ControllerError = ValueError


class Controller:
    def __init__(self):
        self.sent = []
        self.seen = set()

    def is_duplicate(self, key):
        return key in self.seen

    def dispatch(self, intent):
        if self.is_duplicate(intent.dedup_key):
            return None
        self.seen.add(intent.dedup_key)
        self.sent.append(intent.text)
        return len(self.sent)


class MessagesTest(unittest.TestCase):
    def setUp(self):
        self.notices = []
        self.chat = BufferedChat(Core, "1", threading.Event(), self.notices.append)
        self.chat.controller = Controller()
        self.sent = self.chat.controller.sent

    def submit(self, messages):
        for text in messages:
            self.chat.dispatch(Core.SubmitPrompt("1", text, "id-" + text))

    def event(self, event):
        self.chat.events.put(event)
        self.assertIs(self.chat.events.get(), event)

    def test_arrival_during_handoff(self):
        pending = MessageBuffer()
        pending.add(1, "a")
        keys, _ = pending.peek()
        pending.add(2, "b")
        with self.assertRaises(ValueError):
            pending.acknowledge([2])
        pending.acknowledge(keys)
        self.assertFalse(pending.add(1, "duplicate"))
        self.assertEqual(pending.peek(), ((2,), ["b"]))

    def test_pairs_one_at_a_time(self):
        self.submit("abccdef")
        self.assertEqual(self.sent, ["a"])
        with self.assertRaises(Core.ControllerError):
            self.chat.dispatch("switch")
        self.event(Core.TurnTerminal(1, "completed"))
        self.submit("cb")
        self.event(Core.TurnTerminal(1, "completed"))
        self.assertEqual(self.sent, ["a", "b\n\nc"])
        self.event(Core.TurnTerminal(2, "failed"))
        self.event(Core.TurnTerminal(3, "cancelled"))
        self.event(Core.TurnTerminal(4, "completed"))
        self.submit("abcdef")
        self.assertEqual(self.sent, ["a", "b\n\nc", "d\n\ne", "f"])
        self.assertFalse(self.chat.pending)

    def test_busy_retains_unsent_and_uncertain_is_never_replayed(self):
        self.submit("abcd")
        self.event(Core.TurnTerminal(1, "completed"))
        self.event(Core.TurnBusy(2))
        self.assertIn("3 unsent", self.notices[-1])
        self.submit("e")
        self.assertEqual(self.sent, ["a", "b\n\nc", "b\n\nc"])
        self.event(Core.TurnTerminal(3, "uncertain"))
        self.assertIn("2 unsent", self.notices[-1])
        self.submit("f")
        self.assertEqual(self.sent[-1], "d\n\ne")
        self.chat.stop.set()
        self.event(Core.TurnTerminal(4, "cancelled"))
        self.assertEqual(len(self.sent), 4)

    def test_caller_managed_history(self):
        with prepare_context('{"messages":["One","Two"]}', input_format="json") as ctx:
            self.assertEqual(ctx.prompt, "One\n\nTwo")
        for raw in ('{"messages":[]}', '{"messages":["x","y","z"]}', '{"messages":"x"}',
                    '{"messages":["x"," "]}', '{"messages":["x",null]}',
                    '{"messages":["x"],"prompt":"y"}', '{"messages":["x\\u0000"]}'):
            with self.assertRaises(ValueError):
                with prepare_context(raw, input_format="json"):
                    self.fail("invalid batch accepted")


if __name__ == "__main__":
    unittest.main()
