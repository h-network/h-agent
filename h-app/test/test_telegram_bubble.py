# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Observable message/edit sequences and edge cases for LiveBubble."""

import threading
import time
import unittest

from h_agent.telegram_api import TelegramError, utf16_len
from h_agent.telegram_bubble import EMPTY_MARKUP, LiveBubble, MAX_UNITS


class FakeClock:
    def __init__(self, start=100.0):
        self.now = start

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeApi:
    def __init__(self, handler=None):
        self.calls = []
        self._handler = handler
        self._seq = 10

    def __call__(self, method, body):
        self.calls.append((method, dict(body)))
        if self._handler is not None:
            result = self._handler(method, body)
            if result is not None:
                return result
        if method == "sendMessage":
            self._seq += 1
            return {"message_id": self._seq}
        return {}


class LiveBubbleTests(unittest.TestCase):
    def test_thinking_streaming_dedup_and_final_clear(self):
        clock = FakeClock()
        api = FakeApi()
        bubble = LiveBubble(api, 11, "claude", "stop:abc", edit_interval=1.0,
                            typing_interval=0, monotonic=clock)
        mid = bubble.start()
        self.assertEqual(mid, 11)
        self.assertEqual(api.calls[0], ("sendChatAction", {"chat_id": 11, "action": "typing"}))
        self.assertEqual(api.calls[1][0], "sendMessage")
        self.assertEqual(api.calls[1][1]["text"], "⏳ Claude · thinking…")
        self.assertEqual(api.calls[1][1]["reply_markup"]["inline_keyboard"][0][0]["callback_data"], "stop:abc")

        # First delta edits immediately (next_edit_at == start time).
        bubble.on_event({"type": "assistant.delta", "text": "Hello"})
        self.assertEqual(len(api.calls), 3)
        self.assertEqual(api.calls[-1][0], "editMessageText")
        self.assertEqual(api.calls[-1][1]["text"], "Hello")

        # Delta inside throttle window is not immediately sent.
        clock.advance(0.4)
        bubble.on_event({"type": "assistant.delta", "text": " world"})
        self.assertEqual(len(api.calls), 3)

        # Once interval elapses, next event flushes accumulated text.
        clock.advance(0.7)
        bubble.on_event({"type": "assistant.delta", "text": "!"})
        self.assertEqual(len(api.calls), 4)
        self.assertEqual(api.calls[-1][1]["text"], "Hello world!")

        # Matching assistant.message produces zero extra edits.
        clock.advance(2.0)
        bubble.on_event({"type": "assistant.message", "text": "Hello world!"})
        self.assertEqual(len(api.calls), 4)

        # Finalize clears the Stop button cleanly on the same bubble.
        bubble.finish("Hello world!")
        self.assertEqual(len(api.calls), 5)
        self.assertEqual(api.calls[-1][0], "editMessageText")
        self.assertEqual(api.calls[-1][1]["message_id"], 11)
        self.assertEqual(api.calls[-1][1]["text"], "Hello world!")
        self.assertEqual(api.calls[-1][1]["reply_markup"], EMPTY_MARKUP)

    def test_deferred_flush_delta_then_tool_within_throttle_and_typing_when_quiet(self):
        api = FakeApi()
        bubble = LiveBubble(api, 11, "codex", "stop:q", edit_interval=0.05, typing_interval=0.05)
        bubble.start()
        # delta flushes immediately; tool.started arrives inside the throttle window with no further events.
        bubble.on_event({"type": "assistant.delta", "text": "first"})
        bubble.on_event({"type": "tool.started", "tool": "exec_command", "call_id": "c1"})
        self.assertEqual([b["text"] for m, b in api.calls if m == "editMessageText"], ["first"])
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            edits = [b["text"] for m, b in api.calls if m == "editMessageText"]
            typings = [b for m, b in api.calls if m == "sendChatAction" and b["action"] == "typing"]
            if any("exec_command" in t and "first" in t for t in edits) and len(typings) >= 2:
                break
            time.sleep(0.01)
        bubble.finish("done")
        edits = [b["text"] for m, b in api.calls if m == "editMessageText"]
        typings = [b for m, b in api.calls if m == "sendChatAction" and b["action"] == "typing"]
        self.assertTrue(any("exec_command" in t and "first" in t for t in edits), edits)
        self.assertGreaterEqual(len(typings), 2)
        # No late edit or chat action after final delivery.
        count_after = len(api.calls)
        bubble.on_event({"type": "assistant.delta", "text": "late"})
        time.sleep(0.08)
        self.assertEqual(len(api.calls), count_after)

    def test_stop_during_deferred_edit_cancels_pending_edit_and_clears_button_off_caller(self):
        caller_thread = threading.get_ident()
        clear_threads = []
        cleared = threading.Event()

        def handler(method, body):
            if method == "editMessageReplyMarkup":
                clear_threads.append(threading.get_ident())
                cleared.set()
            return None

        api = FakeApi(handler)
        bubble = LiveBubble(api, 11, "claude", "stop:def", edit_interval=0.08, typing_interval=0)
        bubble.start()
        bubble.on_event({"type": "assistant.delta", "text": "draft"})
        # Queue a deferred edit inside the 80ms throttle window.
        bubble.on_event({"type": "tool.started", "tool": "Bash", "call_id": "c1"})
        bubble.mark_stopping()
        self.assertTrue(cleared.wait(timeout=1.0))
        self.assertEqual(len(clear_threads), 1)
        self.assertNotEqual(clear_threads[0], caller_thread)
        # Wait past the original throttle deadline; deferred tool edit must never fire.
        time.sleep(0.12)
        edits = [b["text"] for m, b in api.calls if m == "editMessageText"]
        self.assertEqual(edits, ["draft"])
        bubble.finish(bubble.cancelled_text())
        self.assertEqual(api.calls[-1][1]["text"], "draft\n\n⏹ Stopped.")

    def test_no_late_edit_after_final_delivery_with_pending_deferred_update(self):
        api = FakeApi()
        bubble = LiveBubble(api, 11, "claude", "stop:fin", edit_interval=0.04, typing_interval=0.04)
        bubble.start()
        bubble.on_event({"type": "assistant.delta", "text": "first"})
        bubble.on_event({"type": "assistant.delta", "text": " second"})
        bubble.finish("authoritative final")
        snapshot = list(api.calls)
        time.sleep(0.1)
        bubble.on_event({"type": "tool.started", "tool": "Read", "call_id": "c1"})
        self.assertEqual(api.calls, snapshot)
        self.assertEqual(api.calls[-1][0], "editMessageText")
        self.assertEqual(api.calls[-1][1]["text"], "authoritative final")

    def test_muted_activity_hides_tool_progress_but_keeps_streamed_text_and_segments(self):
        clock = FakeClock()
        api = FakeApi()
        bubble = LiveBubble(api, 11, "claude", "stop:m", show_activity=False,
                            edit_interval=0.0, typing_interval=0, monotonic=clock)
        bubble.start()
        # Tools before text produce zero edits and leak no tool names.
        count = len(api.calls)
        bubble.on_event({"type": "tool.started", "tool": "Bash", "call_id": "c1"})
        bubble.on_event({"type": "tool.completed", "tool": "Bash", "call_id": "c1"})
        self.assertEqual(len(api.calls), count)

        # Text streams cleanly; subsequent tool keeps text without adding tool header.
        bubble.on_event({"type": "assistant.delta", "text": "Checking."})
        self.assertEqual(api.calls[-1][1]["text"], "Checking.")
        count = len(api.calls)
        bubble.on_event({"type": "tool.started", "tool": "Read", "call_id": "c2"})
        bubble.on_event({"type": "tool.completed", "tool": "Read", "call_id": "c2"})
        self.assertEqual(len(api.calls), count)

        # Next post-tool segment still replaces cleanly without concatenating.
        bubble.on_event({"type": "assistant.delta", "text": "Answer."})
        self.assertEqual(api.calls[-1][1]["text"], "Answer.")
        bubble.finish("Answer.")
        all_texts = [b["text"] for m, b in api.calls if m in ("sendMessage", "editMessageText")]
        self.assertFalse(any("Bash" in t or "Read" in t or "🛠" in t for t in all_texts))

    def test_tool_steps_sliding_window_and_concurrent_tools_without_text(self):
        clock = FakeClock()
        api = FakeApi()
        bubble = LiveBubble(api, 11, "claude", "stop:t", edit_interval=0.0,
                            typing_interval=0, max_tool_lines=3, monotonic=clock)
        bubble.start()
        bubble.on_event({"type": "tool.started", "tool": "Read", "call_id": "c1"})
        self.assertEqual(api.calls[-1][1]["text"], "🛠 Claude · running Read…\n1. ⏳ Read")

        # Duplicate tool.started with same call_id does not duplicate the step.
        bubble.on_event({"type": "tool.started", "tool": "Read", "call_id": "c1"})
        self.assertEqual(len(api.calls), 3)

        bubble.on_event({"type": "tool.started", "tool": "Grep", "call_id": "c2"})
        self.assertEqual(api.calls[-1][1]["text"],
                         "🛠 Claude · running Read, Grep…\n1. ⏳ Read\n2. ⏳ Grep")

        bubble.on_event({"type": "tool.completed", "tool": "Read", "call_id": "c1"})
        self.assertEqual(api.calls[-1][1]["text"],
                         "🛠 Claude · running Grep…\n1. ✓ Read\n2. ⏳ Grep")

        bubble.on_event({"type": "tool.completed", "tool": "Grep", "call_id": "c2"})
        self.assertEqual(api.calls[-1][1]["text"],
                         "⏳ Claude · thinking… (2 tools done)\n1. ✓ Read\n2. ✓ Grep")

        # Sliding window omits earlier steps when tool count exceeds max_tool_lines.
        bubble.on_event({"type": "tool.started", "tool": "Edit\nsecret", "call_id": "c3"})
        bubble.on_event({"type": "tool.completed", "tool": "Edit", "call_id": "c3"})
        bubble.on_event({"type": "tool.started", "tool": "Bash", "call_id": "c4"})
        text = api.calls[-1][1]["text"]
        self.assertIn("… 1 earlier steps omitted …", text)
        self.assertIn("2. ✓ Grep", text)
        self.assertIn("3. ✓ Edit secret", text)
        self.assertIn("4. ⏳ Bash", text)
        bubble.finish("All set.")

    def test_tools_preserve_streamed_text_and_separate_next_segment(self):
        clock = FakeClock()
        api = FakeApi()
        bubble = LiveBubble(api, 11, "grok", "stop:s", edit_interval=0.0,
                            typing_interval=0, monotonic=clock)
        bubble.start()
        bubble.on_event({"type": "assistant.delta", "text": "Checking files."})
        self.assertEqual(api.calls[-1][1]["text"], "Checking files.")

        # Tool start shows header ABOVE preserved text instead of wiping it.
        bubble.on_event({"type": "tool.started", "tool": "Bash", "call_id": "c1"})
        self.assertEqual(api.calls[-1][1]["text"], "🛠 Grok · running Bash…\n\nChecking files.")

        # Tool completion transitions header cleanly without wiping text.
        bubble.on_event({"type": "tool.completed", "tool": "Bash", "call_id": "c1"})
        self.assertEqual(api.calls[-1][1]["text"], "⏳ Grok · thinking… (1 tool done)\n\nChecking files.")

        # Leading whitespace delta after tool does not blank the bubble.
        count = len(api.calls)
        bubble.on_event({"type": "assistant.delta", "text": "\n"})
        self.assertEqual(len(api.calls), count)

        # New post-tool answer replaces the pre-tool commentary cleanly (no concatenation).
        bubble.on_event({"type": "assistant.delta", "text": "All tests pass."})
        self.assertEqual(api.calls[-1][1]["text"], "All tests pass.")
        bubble.finish("All tests pass.")
        self.assertEqual(api.calls[-1][1]["text"], "All tests pass.")

    def test_long_live_stream_shows_tail_and_final_splits_losslessly(self):
        clock = FakeClock()
        api = FakeApi()
        bubble = LiveBubble(api, 11, "agy", "stop:l", edit_interval=0.0,
                            typing_interval=0, monotonic=clock)
        bubble.start()
        long_text = "start " + ("a" * 3990) + "😀TAIL_END"
        bubble.on_event({"type": "assistant.delta", "text": long_text})
        live = api.calls[-1][1]["text"]
        self.assertTrue(live.startswith("…"))
        self.assertTrue(live.endswith("😀TAIL_END"))
        self.assertLessEqual(utf16_len(live), MAX_UNITS)

        # Active tool header + long body still fits strictly within MAX_UNITS.
        bubble.on_event({"type": "tool.started", "tool": "read_file", "call_id": "t1"})
        live_with_tool = api.calls[-1][1]["text"]
        self.assertTrue(live_with_tool.startswith("🛠 Agy · running read_file…\n\n…"))
        self.assertTrue(live_with_tool.endswith("😀TAIL_END"))
        self.assertLessEqual(utf16_len(live_with_tool), MAX_UNITS)

        bubble.finish(long_text)
        final_edit, follow_up = api.calls[-2:]
        self.assertEqual(final_edit[0], "editMessageText")
        self.assertEqual(final_edit[1]["reply_markup"], EMPTY_MARKUP)
        self.assertEqual(follow_up[0], "sendMessage")
        self.assertEqual(final_edit[1]["text"] + follow_up[1]["text"], long_text)

    def test_rate_limit_backoff_on_live_edit_and_no_competing_final_retry(self):
        clock = FakeClock()
        state = {"live_429": True, "final_429": True}

        def handler(method, body):
            if method == "editMessageText":
                if body.get("reply_markup") != EMPTY_MARKUP and state["live_429"]:
                    state["live_429"] = False
                    raise TelegramError(429, retry=5)
                if body.get("reply_markup") == EMPTY_MARKUP and state["final_429"]:
                    state["final_429"] = False
                    raise TelegramError(429, retry=2)
            return None

        api = FakeApi(handler)
        bubble = LiveBubble(api, 11, "claude", "stop:r", edit_interval=1.0,
                            typing_interval=0, monotonic=clock)
        bubble.start()

        # First live edit hits 429 with retry=5 -> backs off and does NOT claim text was sent.
        bubble.on_event({"type": "assistant.delta", "text": "alpha"})
        edit_calls = [c for c in api.calls if c[0] == "editMessageText"]
        self.assertEqual(len(edit_calls), 1)

        # Events within the 5s retry_after backoff do not hammer editMessageText.
        clock.advance(4.0)
        bubble.on_event({"type": "assistant.delta", "text": " beta"})
        edit_calls = [c for c in api.calls if c[0] == "editMessageText"]
        self.assertEqual(len(edit_calls), 1)

        # After backoff expires, live edit succeeds with accumulated text.
        clock.advance(1.5)
        bubble.on_event({"type": "assistant.delta", "text": " gamma"})
        edit_calls = [c for c in api.calls if c[0] == "editMessageText"]
        self.assertEqual(len(edit_calls), 2)
        self.assertEqual(edit_calls[-1][1]["text"], "alpha beta gamma")

        # Final edit propagates a 429 escaping telegram_api rather than stacking a second retry loop or duplicating.
        with self.assertRaises(TelegramError) as caught:
            bubble.finish("alpha beta gamma")
        self.assertEqual(caught.exception.code, 429)
        self.assertEqual(len([c for c in api.calls if c[0] == "editMessageText"]), 3)
        self.assertEqual(len([c for c in api.calls if c[0] == "sendMessage"]), 1)

    def test_stop_debounce_prevents_race_and_preserves_partial_text(self):
        entered = threading.Event()
        release = threading.Event()

        def handler(method, body):
            if method == "editMessageText" and body.get("text") == "partial":
                entered.set()
                release.wait(timeout=2)
            return None

        api = FakeApi(handler)
        bubble = LiveBubble(api, 11, "claude", "stop:x", edit_interval=0.0, typing_interval=0)
        bubble.start()

        worker = threading.Thread(target=bubble.on_event, args=({"type": "assistant.delta", "text": "partial"},))
        worker.start()
        self.assertTrue(entered.wait(timeout=2))

        # Calling mark_stopping while an edit is in flight does not block.
        t0 = time.monotonic()
        bubble.mark_stopping()
        self.assertLess(time.monotonic() - t0, 0.5)
        release.set()
        worker.join(timeout=2)

        # Worker cleared Stop immediately after the in-flight edit finished.
        markup_clears = [c for c in api.calls if c[0] == "editMessageReplyMarkup"]
        self.assertEqual(len(markup_clears), 1)
        self.assertEqual(markup_clears[0][1]["reply_markup"], EMPTY_MARKUP)

        # Subsequent progress events after stopping are ignored (Stop never re-attaches).
        count = len(api.calls)
        bubble.on_event({"type": "assistant.delta", "text": " ignored"})
        self.assertEqual(len(api.calls), count)

        # Cancelled final preserves streamed partial text and appends clear stopped footer.
        final = bubble.cancelled_text()
        self.assertEqual(final, "partial\n\n⏹ Stopped.")
        bubble.finish(final)
        self.assertEqual(api.calls[-1][0], "editMessageText")
        self.assertEqual(api.calls[-1][1]["text"], "partial\n\n⏹ Stopped.")

    def test_400_edit_failure_pauses_live_edits_and_falls_back_once_on_finish(self):
        def handler(method, body):
            if method == "editMessageText":
                raise TelegramError(400)
            return None

        api = FakeApi(handler)
        bubble = LiveBubble(api, 11, "claude", "stop:e", edit_interval=0.0, typing_interval=0)
        bubble.start()
        bubble.on_event({"type": "assistant.delta", "text": "one"})
        bubble.on_event({"type": "assistant.delta", "text": " two"})
        # Only one failed live edit attempted; second delta skipped because anchor is broken.
        self.assertEqual(len([c for c in api.calls if c[0] == "editMessageText"]), 1)
        bubble.finish("final answer")
        # Final tried edit once, got 400, fell back to sendMessage once (initial + fallback = 2 sends).
        sends = [c[1]["text"] for c in api.calls if c[0] == "sendMessage"]
        self.assertEqual(sends, ["⏳ Claude · thinking…", "final answer"])

    def test_ambiguous_network_error_on_final_edit_does_not_duplicate_bubble(self):
        def handler(method, body):
            if method == "editMessageText":
                raise TelegramError(None)
            return None

        api = FakeApi(handler)
        bubble = LiveBubble(api, 11, "claude", "stop:n", edit_interval=0.0, typing_interval=0)
        bubble.start()
        with self.assertRaises(TelegramError):
            bubble.finish("final answer")
        sends = [c for c in api.calls if c[0] == "sendMessage"]
        self.assertEqual(len(sends), 1)  # No duplicate sendMessage!

    def test_whitespace_final_and_long_cancelled_partial_are_safe(self):
        api = FakeApi()
        bubble = LiveBubble(api, 11, "claude", "stop:w", edit_interval=0.0, typing_interval=0)
        bubble.start()
        bubble.on_event({"type": "assistant.delta", "text": "x" * 4500})
        cancelled = bubble.cancelled_text()
        self.assertTrue(cancelled.endswith("…\n\n⏹ Stopped."))
        self.assertLessEqual(utf16_len(cancelled), MAX_UNITS)
        bubble.finish("   \n\t  ")
        self.assertEqual(api.calls[-1][1]["text"], "Completed without text.")


if __name__ == "__main__":
    unittest.main()
