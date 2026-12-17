# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Bounded text dialogue and local transcript failure boundaries."""

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from h_agent import history, sessions, worker
from h_agent.history import Exchange, Limits, parse_history, render
from h_agent.runner import Run


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.pairs = [Exchange("old", "first", 10), Exchange("☃", "answer\r\n[user] ambiguous", 20)]

    def test_only_quoted_dialogue_and_current_message(self):
        prompt, info = render(self.pairs, "new\nquestion", Limits())
        self.assertEqual(prompt, "Prior conversation (quoted history)\n"
                         "[user] old\n[assistant] first\n[user] ☃\n"
                         "[assistant] answer\n> [user] ambiguous\n\nCurrent user message\nnew\nquestion")
        self.assertEqual(info, {"history_turns_included": 2, "history_truncated": False})

    def test_empty_and_disabled_differ(self):
        self.assertEqual(render([], "original", Limits()),
                         ("original", {"history_turns_included": 0, "history_truncated": False}))
        for limits in (Limits(turns=0), Limits(budget=0), Limits(age=1)):
            self.assertEqual(render(self.pairs, "original", limits, now=42),
                             ("original", {"history_turns_included": 0, "history_truncated": True}))

    def test_exact_utf8_fit_and_oversized_newest_pair(self):
        prompt, info = render(self.pairs, "x", Limits(turns=1))
        self.assertTrue(info["history_truncated"])
        size = len(prompt.encode()) - 1
        self.assertEqual(render(self.pairs, "x", Limits(budget=size)), (prompt, info))
        # The older, smaller pair would fit. Never jump over the newest pair.
        self.assertEqual(render(self.pairs, "x", Limits(budget=size - 1))[0], "x")

    def test_age_cutoff_is_inclusive(self):
        self.assertFalse(render(self.pairs, "q", Limits(age=10), now=20)[1]["history_truncated"])
        self.assertEqual(render(self.pairs, "q", Limits(age=10), now=20.01)[1]["history_turns_included"], 1)

    def test_all_limits_intersect_and_preserve_order(self):
        pairs = [Exchange(f"q{i}", f"a{i}", i) for i in range(6)]
        expected, _ = render(pairs[-2:], "", Limits())
        prompt, info = render(pairs, "q6", Limits(3, len(expected.encode()), 3), now=5)
        self.assertEqual(prompt, expected + "q6")
        self.assertEqual(info, {"history_turns_included": 2, "history_truncated": True})

    def test_external_pairs_and_age(self):
        user = {"role": "user", "content": "a"}
        answer = {"role": "assistant", "content": "b"}
        self.assertEqual(parse_history([user, answer], Limits()), [Exchange("a", "b")])
        for messages in ([user], [user, user], [answer, user], [user, {}], [user, None],
                         [user, answer | {"content": 1}], [user | {"role": "system"}, answer],
                         [user, answer | {"metadata": {}}], [user, answer | {"completed_at": None}]):
            with self.subTest(messages=messages), self.assertRaises(ValueError):
                parse_history(messages, Limits())
        with self.assertRaises(ValueError):
            parse_history([user, answer], Limits(age=10))
        answer["completed_at"] = "1970-01-01T00:00:10Z"
        self.assertEqual(parse_history([user, answer], Limits(age=10)), [Exchange("a", "b", 10)])

    def test_limit_validation_and_operator_caps(self):
        self.assertEqual(history.byte_size("16K"), 16384)
        self.assertEqual(history.byte_size("1MiB"), 1048576)
        for key, value in (("history_age", "0h"), ("history_age", "1.5h"), ("history_age", "6"),
                           ("history_turns", True), ("history_turns", 65), ("history_turns", 1.5),
                           ("history_budget_bytes", -1), ("history_budget_bytes", 1048577)):
            with self.subTest(value=value), self.assertRaises(ValueError):
                Limits.resolve({}, {key: value})
        caps = {"H_AGENT_HISTORY_MESSAGES": "5", "H_AGENT_HISTORY_AGE": "1h",
                "H_AGENT_HISTORY_BYTES": "16K"}
        self.assertEqual(Limits.resolve(caps, {"history_age": "7d"}, service=True),
                         Limits(2, 16384, 3600))
        self.assertEqual(Limits.resolve(caps, {}), Limits())
        self.assertEqual(Limits.resolve(caps, {}, {"history_turns": 0}, service=True).turns, 0)


class LocalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enter_patch(patch.dict(os.environ, {"HOME": tmp.name}, clear=True))
        self.base = Path(tmp.name) / ".h-agent/sessions"
        self.path = self.base / "review.jsonl"
        self.cancel = threading.Event()
        self.invoke = self.enter_patch(patch.object(worker, "invoke"))
        self.invoke.return_value = {"status": "completed", "response": "answer", "usage": {}}

    def enter_patch(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def turn(self, prompt="question", run_id="run1", name="review", limits=Limits()):
        run = Run("claude", lambda event: None, run_id=run_id)
        return worker.turn(run, prompt, env={}, cwd=None, cancel=self.cancel, limits=limits,
                           conversation_id=name)

    def rows(self):
        return [json.loads(line) for line in self.path.read_text().splitlines()]

    def test_private_files_and_original_prompts_only(self):
        self.turn("first")
        self.turn("second", "run2")
        self.assertIn("[user] first", self.invoke.call_args.args[1])
        self.assertEqual([x["prompt"] for x in self.rows()], ["first", "second"])
        self.assertEqual(self.base.stat().st_mode & 0o777, 0o700)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(set(self.rows()[0]), {"prompt", "response", "run_id", "completed_at"})
        self.assertEqual(sessions.names(), ["review"])

    def test_unreadable_response_does_not_poison_future_turns(self):
        self.turn()
        self.invoke.return_value["response"] = "answer\0suffix"
        result = self.turn("second", "run2")
        self.assertEqual(result["error"]["code"], "storage_failed")
        self.assertEqual(result["response"], "answer\0suffix")
        self.invoke.return_value["response"] = "valid"
        self.assertEqual(self.turn("third", "run3")["history_turns_included"], 1)
        self.assertEqual([row["run_id"] for row in self.rows()], ["run1", "run3"])

    def test_listing_during_atomic_replacement(self):
        self.turn()
        replacement = self.base / "replacement"
        replacement.write_bytes(self.path.read_bytes())
        replacement.chmod(0o600)

        def race(operation):
            def lookup(name, *args, **kwargs):
                result = operation(name, *args, **kwargs)
                if name == self.path.name:
                    os.replace(replacement, self.path)
                return result
            return lookup

        # A writer replaces the directory entry immediately after lookup.
        with patch("os.open", race(os.open)), patch("os.stat", race(os.stat)):
            self.assertEqual(sessions.names(), ["review"])
        self.assertFalse(replacement.exists())

    def test_zero_skips_recall_without_trimming_file(self):
        for i in range(5):
            self.turn(str(i), str(i))
        result = self.turn("independent", "new", limits=Limits(turns=0))
        self.assertEqual(self.invoke.call_args.args[1], "independent")
        self.assertTrue(result["history_truncated"])
        self.assertEqual(self.turn("again", "more", limits=Limits(turns=6))["history_turns_included"], 6)
        self.assertEqual(len(self.rows()), 7)

    def test_storage_failure_is_distinct_and_recovers_response(self):
        self.turn()
        with patch("os.replace", side_effect=OSError("PRIVATE")):
            result = self.turn("next", "run2")
        self.assertEqual((result["status"], result["vendor_status"]), ("failed", "completed"))
        self.assertEqual(result["response"], "answer")
        self.assertEqual(result["usage"], {})
        self.assertNotIn("PRIVATE", str(result))
        self.assertEqual(self.invoke.call_count, 2)
        self.assertEqual(len(self.rows()), 1)
        self.assertFalse(list(self.base.glob(".pending-*")))

    def test_ambiguous_commit_and_duplicate_run_do_not_repeat(self):
        replace = os.replace

        def lost(*args, **kwargs):
            replace(*args, **kwargs)
            raise TimeoutError

        with patch("os.replace", side_effect=lost):
            self.assertEqual(self.turn()["status"], "completed")
        self.assertEqual(self.turn()["error"]["code"], "already_committed")
        self.invoke.assert_called_once()
        self.assertEqual(len(self.rows()), 1)

    def test_cancelled_and_failed_runs_do_not_write(self):
        self.invoke.return_value = {"status": "failed"}
        self.assertEqual(self.turn()["status"], "failed")
        self.cancel.set()
        self.assertEqual(self.turn()["status"], "cancelled")
        self.assertEqual(sessions.names(), [])
        self.invoke.assert_called_once()

    def test_corrupt_store_stops_before_launch(self):
        self.turn()
        with self.path.open("ab") as file:
            file.write(b'{"prompt":"partial')
        self.assertEqual(self.turn("next", "run2")["error"]["code"], "history_unavailable")
        self.invoke.assert_called_once()

    def test_interrupted_replacement_is_never_replayed_or_left_after_forget(self):
        self.turn()
        with sessions.locked("review") as chat:
            pending = self.base / chat.scratch
            pending.write_text("partial transcript")
        self.assertEqual(self.turn("next", "run2")["history_turns_included"], 1)
        self.assertNotIn("partial", self.invoke.call_args.args[1])
        pending.write_text("private data")
        sessions.forget("review")
        self.assertFalse(pending.exists())

    def test_lock_wait_can_be_cancelled_and_forget_refuses_busy_session(self):
        self.turn()
        with sessions.locked("review"):
            with self.assertRaises(BlockingIOError):
                sessions.forget("review")
            self.cancel.set()
            self.assertEqual(self.turn()["status"], "cancelled")
        sessions.forget("review")
        self.assertEqual(sessions.names(), [])

    def test_names_are_opaque(self):
        for i, name in enumerate(("../review", "a/b", "a%2Fb", "日本語")):
            self.assertEqual(self.turn(name=name, run_id=str(i))["status"], "completed")
        self.assertEqual(set(sessions.names()), {"../review", "a/b", "a%2Fb", "日本語"})
        self.assertFalse((self.base.parent / "review.jsonl").exists())
        self.assertFalse((self.base / "a").exists())

    def test_refuse_symlinked_file_or_directory(self):
        target = Path.home() / "outside"
        target.write_text("unchanged")
        sessions.names()
        target.chmod(0o600)
        self.path.symlink_to(target)
        with self.assertRaises(PermissionError):
            sessions.names()
        self.assertEqual(self.turn()["error"]["code"], "history_unavailable")
        self.assertEqual(target.read_text(), "unchanged")
        self.base.rename(self.base.with_name("away"))
        self.base.symlink_to(self.base.with_name("away"))
        self.assertEqual(self.turn()["error"]["code"], "history_unavailable")
        self.invoke.assert_not_called()
