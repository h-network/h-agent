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


class HistoryPageTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enter_patch(patch.dict(os.environ, {"HOME": tmp.name}, clear=True))
        self.home = Path(tmp.name)
        self.cancel = threading.Event()
        self.invoke = self.enter_patch(patch.object(worker, "invoke"))
        self.invoke.return_value = {
            "status": "completed",
            "response": "answer",
            "usage": {"input_tokens": 99, "output_tokens": 11},
        }

    def enter_patch(self, mock):
        self.addCleanup(mock.stop)
        return mock.start()

    def commit(self, name, run_id, prompt, response, scope=None):
        with sessions.locked(name, scope=scope) as chat:
            chat.commit(run_id, prompt, response)

    def test_latest_and_older_page_ordering_and_committed_fields_only(self):
        for i in range(5):
            self.invoke.return_value = {
                "status": "completed",
                "response": f"resp-{i}",
                "usage": {"input_tokens": 100 + i},
            }
            run = Run("claude", lambda event: None, run_id=f"run-{i}")
            # Recall turns=1 proves display pagination is independent of recall.
            worker.turn(
                run,
                f"prompt-{i}",
                env={},
                cwd=None,
                cancel=self.cancel,
                limits=Limits(turns=1),
                conversation_id="research",
                scope="team-a",
            )

        page1 = sessions.history_page("research", scope="team-a", limit=2)
        self.assertEqual(page1["conversation_id"], "research")
        self.assertEqual([e["run_id"] for e in page1["exchanges"]], ["run-3", "run-4"])
        self.assertEqual([e["prompt"] for e in page1["exchanges"]], ["prompt-3", "prompt-4"])
        self.assertEqual([e["response"] for e in page1["exchanges"]], ["resp-3", "resp-4"])
        for ex in page1["exchanges"]:
            self.assertEqual(set(ex.keys()), {"run_id", "prompt", "response", "completed_at"})
            self.assertNotIn("Prior conversation", ex["prompt"])
        self.assertTrue(page1["has_more"])
        self.assertIsInstance(page1["next_cursor"], str)

        page2 = sessions.history_page(
            "research", scope="team-a", limit=2, before=page1["next_cursor"]
        )
        self.assertEqual([e["run_id"] for e in page2["exchanges"]], ["run-1", "run-2"])
        self.assertTrue(page2["has_more"])
        self.assertIsNotNone(page2["next_cursor"])

        page3 = sessions.history_page(
            "research", scope="team-a", limit=2, before=page2["next_cursor"]
        )
        self.assertEqual([e["run_id"] for e in page3["exchanges"]], ["run-0"])
        self.assertFalse(page3["has_more"])
        self.assertIsNone(page3["next_cursor"])

    def test_appends_during_pagination_do_not_duplicate_or_skip(self):
        for i in range(4):
            self.commit("chat", f"r{i}", f"q{i}", f"a{i}", scope="s1")

        p1 = sessions.history_page("chat", scope="s1", limit=2)
        self.assertEqual([e["run_id"] for e in p1["exchanges"]], ["r2", "r3"])

        # Append two more exchanges before requesting the older page.
        self.commit("chat", "r4", "q4", "a4", scope="s1")
        self.commit("chat", "r5", "q5", "a5", scope="s1")

        p2 = sessions.history_page("chat", scope="s1", limit=2, before=p1["next_cursor"])
        self.assertEqual([e["run_id"] for e in p2["exchanges"]], ["r0", "r1"])
        self.assertFalse(p2["has_more"])
        self.assertIsNone(p2["next_cursor"])

        # Fresh latest page sees the newly appended exchanges.
        latest = sessions.history_page("chat", scope="s1", limit=2)
        self.assertEqual([e["run_id"] for e in latest["exchanges"]], ["r4", "r5"])

    def test_deletion_and_recreation_invalidates_cursor(self):
        for i in range(3):
            self.commit("ephemeral", f"old-{i}", f"q{i}", f"a{i}", scope="s1")
        p1 = sessions.history_page("ephemeral", scope="s1", limit=1)
        old_cursor = p1["next_cursor"]
        self.assertIsNotNone(old_cursor)

        sessions.forget("ephemeral", scope="s1")
        with self.assertRaises(FileNotFoundError):
            sessions.history_page("ephemeral", scope="s1")
        with self.assertRaises(FileNotFoundError):
            sessions.history_page("ephemeral", scope="s1", before=old_cursor)

        # Recreate with same name and enough rows to cover old index.
        for i in range(3):
            self.commit("ephemeral", f"new-{i}", f"q{i}", f"a{i}", scope="s1")
        with self.assertRaises(sessions.InvalidCursorError) as ctx:
            sessions.history_page("ephemeral", scope="s1", limit=1, before=old_cursor)
        self.assertTrue(ctx.exception.stale)

    def test_scope_isolation_and_cross_scope_cursor_rejection(self):
        for i in range(3):
            self.commit("shared", f"a-{i}", f"alpha-{i}", "ok", scope="alpha")
            self.commit("shared", f"b-{i}", f"beta-{i}", "ok", scope="beta")
            self.commit("shared", f"l-{i}", f"local-{i}", "ok", scope=None)

        pa = sessions.history_page("shared", scope="alpha", limit=1)
        pb = sessions.history_page("shared", scope="beta", limit=1)
        pl = sessions.history_page("shared", scope=None, limit=1)
        self.assertEqual(pa["exchanges"][0]["prompt"], "alpha-2")
        self.assertEqual(pb["exchanges"][0]["prompt"], "beta-2")
        self.assertEqual(pl["exchanges"][0]["prompt"], "local-2")

        with self.assertRaises(sessions.InvalidCursorError) as ctx:
            sessions.history_page("shared", scope="beta", limit=1, before=pa["next_cursor"])
        self.assertTrue(ctx.exception.stale)

        with self.assertRaises(FileNotFoundError):
            sessions.history_page("shared", scope="gamma")

    def test_busy_writer_and_atomic_replace_race(self):
        self.commit("busy", "r0", "first", "one", scope="s1")

        # Holding the session lock (e.g. during a slow LLM turn) must not block reads.
        with sessions.locked("busy", scope="s1"):
            page = sessions.history_page("busy", scope="s1")
            self.assertEqual([e["run_id"] for e in page["exchanges"]], ["r0"])

        # Simulate atomic os.replace() unlinking the old inode right after os.open().
        with sessions.directory("s1") as dir_fd:
            path = sessions.filename("busy")
            real_open = os.open
            raced = False

            def racing_open(target, *args, **kwargs):
                nonlocal raced
                fd = real_open(target, *args, **kwargs)
                if not raced and target == path:
                    raced = True
                    # Commit a new row while caller holds old inode fd (st_nlink drops to 0).
                    self.commit("busy", "r1", "second", "two", scope="s1")
                return fd

            with patch("os.open", side_effect=racing_open):
                page = sessions.history_page("busy", scope="s1")
            self.assertTrue(raced)
            self.assertEqual([e["run_id"] for e in page["exchanges"]], ["r0", "r1"])
            _ = dir_fd

    def test_unicode_and_encoded_ids(self):
        for name in ("../review", "a/b", "a%2Fb", "日本語 🚀"):
            with self.subTest(name=name):
                self.commit(name, "r0", "こんにちは", "世界 🌍", scope="uni")
                self.commit(name, "r1", "café", "résumé", scope="uni")
                p1 = sessions.history_page(name, scope="uni", limit=1)
                self.assertEqual(p1["conversation_id"], name)
                self.assertEqual(p1["exchanges"][0]["prompt"], "café")
                self.assertTrue(p1["has_more"])
                p2 = sessions.history_page(name, scope="uni", limit=1, before=p1["next_cursor"])
                self.assertEqual(p2["exchanges"][0]["prompt"], "こんにちは")
                self.assertEqual(p2["exchanges"][0]["response"], "世界 🌍")
                self.assertFalse(p2["has_more"])

    def test_oversized_rows_make_forward_progress_and_enforce_hard_ceiling(self):
        self.commit("big", "r0", "small-old", "ok", scope="s1")
        self.commit("big", "r1", "x" * 2000, "y" * 2000, scope="s1")
        self.commit("big", "r2", "small-new", "ok", scope="s1")

        # Page 1 fits r2, stops before oversized r1.
        p1 = sessions.history_page("big", scope="s1", limit=10, max_bytes=512)
        self.assertEqual([e["run_id"] for e in p1["exchanges"]], ["r2"])
        self.assertTrue(p1["has_more"])

        # Page 2 returns oversized r1 alone so pagination always makes progress.
        p2 = sessions.history_page(
            "big", scope="s1", limit=10, max_bytes=512, before=p1["next_cursor"]
        )
        self.assertEqual([e["run_id"] for e in p2["exchanges"]], ["r1"])
        self.assertTrue(p2["has_more"])

        # Page 3 reaches r0 cleanly.
        p3 = sessions.history_page(
            "big", scope="s1", limit=10, max_bytes=512, before=p2["next_cursor"]
        )
        self.assertEqual([e["run_id"] for e in p3["exchanges"]], ["r0"])
        self.assertFalse(p3["has_more"])
        self.assertIsNone(p3["next_cursor"])

        # A single row above MAX_EXCHANGE_BYTES raises ExchangeTooLargeError when
        # selected, without blocking newer pages that fit before it.
        with patch.object(sessions, "MAX_EXCHANGE_BYTES", 1024):
            newer = sessions.history_page("big", scope="s1", limit=10, max_bytes=512)
            self.assertEqual([e["run_id"] for e in newer["exchanges"]], ["r2"])
            with self.assertRaises(sessions.ExchangeTooLargeError):
                sessions.history_page(
                    "big", scope="s1", limit=10, max_bytes=512, before=newer["next_cursor"]
                )

        # A row exceeding MAX_STORED_ROW_BYTES fails with HistoryUnavailableError (OSError).
        with patch.object(sessions, "MAX_STORED_ROW_BYTES", 1024):
            with self.assertRaises(sessions.HistoryUnavailableError):
                sessions.history_page("big", scope="s1")

    def test_unsafe_files_and_corrupt_jsonl(self):
        self.commit("safe", "r0", "q", "a", scope="sec")
        with sessions.directory("sec") as dir_fd:
            base = Path(os.path.realpath(f"/proc/self/fd/{dir_fd}"))
        file_path = base / sessions.filename("safe")

        # World-readable permissions rejected.
        file_path.chmod(0o644)
        with self.assertRaises(PermissionError):
            sessions.history_page("safe", scope="sec")
        file_path.chmod(0o600)

        # Hardlink rejected.
        hard = base / "extra-link"
        os.link(file_path, hard)
        with self.assertRaises(PermissionError):
            sessions.history_page("safe", scope="sec")
        hard.unlink()

        # Symlink rejected.
        outside = self.home / "outside.jsonl"
        outside.write_bytes(file_path.read_bytes())
        outside.chmod(0o600)
        file_path.unlink()
        file_path.symlink_to(outside)
        with self.assertRaises(OSError):
            sessions.history_page("safe", scope="sec")
        file_path.unlink()

        # Corrupt/truncated/extra-key JSONL rejected with HistoryUnavailableError.
        for bad in (
            b'{"run_id":"r0","prompt":"q","response":"a","completed_at":"2026-12-17T00:00:00Z"}',
            b'{"run_id":"r0","prompt":"q","response":"a","completed_at":"bad-ts"}\n',
            b'{"run_id":"r0","prompt":"q","response":"a","completed_at":"2026-12-17T00:00:00Z","extra":1}\n',
            b'{"run_id":"r0","run_id":"r1","prompt":"q","response":"a","completed_at":"2026-12-17T00:00:00Z"}\n',
            b'not-json\n',
            b"[" * 2000 + b"]" * 2000 + b"\n",
        ):
            file_path.write_bytes(bad)
            file_path.chmod(0o600)
            with self.subTest(bad=bad), self.assertRaises(sessions.HistoryUnavailableError):
                sessions.history_page("safe", scope="sec")

    def test_invalid_cursors_and_invalid_parameters(self):
        self.commit("cur", "r0", "q0", "a0", scope="s1")
        self.commit("cur", "r1", "q1", "a1", scope="s1")
        valid = sessions.history_page("cur", scope="s1", limit=1)["next_cursor"]
        assert valid is not None

        for bad_cursor in (
            "",
            "not-base64!!!",
            valid + "=",
            "☃",
            "a" * 600,
            123,
            "e30",  # {}
        ):
            with self.subTest(bad_cursor=bad_cursor):
                with self.assertRaises(sessions.InvalidCursorError):
                    sessions.history_page("cur", scope="s1", before=bad_cursor)

        for kwargs in (
            {"limit": 0},
            {"limit": -1},
            {"limit": sessions.MAX_PAGE_LIMIT + 1},
            {"limit": True},
            {"max_bytes": 0},
            {"max_bytes": sessions.MAX_PAGE_BYTES + 1},
            {"max_bytes": False},
        ):
            with self.subTest(kwargs=kwargs):
                with self.assertRaises(ValueError):
                    sessions.history_page("cur", scope="s1", **kwargs)

        for bad_name in ("", " ", ".", "..", "a\nb"):
            with self.subTest(bad_name=bad_name):
                with self.assertRaises(ValueError):
                    sessions.history_page(bad_name, scope="s1")

    def test_cursor_survives_service_restart(self):
        # Cursors depend only on the JSONL on disk, not on in-memory state.
        for i in range(4):
            self.commit("persist", f"r{i}", f"q{i}", f"a{i}", scope="s1")
        p1 = sessions.history_page("persist", scope="s1", limit=2)
        cursor = p1["next_cursor"]
        assert cursor is not None

        # Simulate a fresh process reading the same HOME with the saved cursor.
        import importlib

        reloaded = importlib.reload(sessions)
        p2 = reloaded.history_page("persist", scope="s1", limit=2, before=cursor)
        self.assertEqual([e["run_id"] for e in p2["exchanges"]], ["r0", "r1"])
        self.assertFalse(p2["has_more"])
        self.assertIsNone(p2["next_cursor"])

    def test_large_transcript_retains_bounded_memory(self):
        import tracemalloc

        with sessions.directory("mem") as dir_fd:
            base = Path(os.path.realpath(f"/proc/self/fd/{dir_fd}"))
        file_path = base / sessions.filename("large")
        # Write ~2 MiB of committed JSONL (500 rows of ~4 KiB each).
        payload = "x" * 4000
        with file_path.open("wb") as out:
            for i in range(500):
                row = {
                    "run_id": f"r-{i:04d}",
                    "prompt": f"q-{i}",
                    "response": payload,
                    "completed_at": "2026-12-17T00:00:00Z",
                }
                out.write((json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8"))
        file_path.chmod(0o600)
        file_size = file_path.stat().st_size
        self.assertGreater(file_size, 2_000_000)

        tracemalloc.start()
        try:
            tracemalloc.reset_peak()
            p1 = sessions.history_page("large", scope="mem", limit=1)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        self.assertEqual([e["run_id"] for e in p1["exchanges"]], ["r-0499"])
        self.assertTrue(p1["has_more"])
        # Peak traced allocation must stay far below the full 2 MiB file size.
        self.assertLess(peak, file_size // 4)

        # Older page via cursor also stays bounded and returns the exact preceding row.
        p2 = sessions.history_page(
            "large", scope="mem", limit=1, before=p1["next_cursor"]
        )
        self.assertEqual([e["run_id"] for e in p2["exchanges"]], ["r-0498"])
        self.assertTrue(p2["has_more"])
