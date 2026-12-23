# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the headless context API with real local files and locks."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "h-app"))
from h_agent_context import TurnNotFound, forget_session, fork_session, list_sessions, prepare_context


class ContextTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        os.environ["HOME"] = home.name
        self.path = Path(home.name) / ".h-agent/sessions/demo.jsonl"

    def test_bytes_are_rendered_utf8_after_selection(self):
        raw = json.dumps({"messages": ["café", "好"], "history": [
            {"role": "user", "content": "omitted"}, {"role": "assistant", "content": "old"},
            {"role": "user", "content": "hé\r\nthere"}, {"role": "assistant", "content": "✓"}]})
        quoted = ("Prior conversation (quoted history)\n[user] hé\n> there\n"
                  "[assistant] ✓\n\nCurrent user message\n").encode()
        current = "café\n\n好".encode()
        for budget, expected in [(len(quoted), quoted), (len(quoted) - 1, b""), (0, b"")]:
            with prepare_context(raw, input_format="json", history_bytes=budget) as ctx:
                self.assertEqual(ctx.prompt.encode(), expected + current)
                self.assertEqual(ctx.history_bytes_included, len(expected))
                self.assertEqual(ctx.rendered_prompt_bytes, len(expected + current))
        with prepare_context("é") as ctx:
            self.assertEqual((ctx.history_bytes_included, ctx.rendered_prompt_bytes), (0, 2))
        with prepare_context("first", session="demo") as ctx:
            ctx.commit("saved", "one")
        with prepare_context("next", session="demo", history_age="0") as ctx:
            self.assertEqual((ctx.history_bytes_included, ctx.rendered_prompt_bytes), (0, 4))

    def test_commit_and_recall(self):
        for i in range(4):
            with prepare_context(f"ask{i}", session="demo") as ctx:
                ctx.commit(f"answer{i}", str(i))
                ctx.commit("duplicate", str(i))
        with prepare_context("new", session="demo") as ctx:
            self.assertTrue(ctx.history_truncated)
            self.assertEqual(ctx.history_turns_included, 3)
            self.assertNotIn("ask0", ctx.prompt)
            self.assertLess(ctx.prompt.index("ask1"), ctx.prompt.index("ask3"))
            self.assertTrue(ctx.prompt.endswith("Current user message\nnew"))
            # No commit on failure.
        with prepare_context("private", session="demo", history_turns="0") as ctx:
            self.assertEqual(ctx.prompt, "private")
            ctx.commit("saved", "4")
        rows = [json.loads(line) for line in self.path.read_text().splitlines()]
        self.assertEqual([row["prompt"] for row in rows], ["ask0", "ask1", "ask2", "ask3", "private"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.path.parent.stat().st_mode & 0o777, 0o700)

    def test_fork_copies_exact_prefix_independent_of_recall(self):
        for i in range(1, 7):
            with prepare_context(f"问{i}\n?", session="demo", history_turns=0) as ctx:
                ctx.commit(f"✓ {i}", f"{i:032x}")
        source = self.path.read_bytes()
        for name, count, opts in (("first", 1, {"turn": 1}), ("middle", 4, {"run_id": f"{4:032x}"}),
                                  ("last", 6, {"turn": 6}), ("whole", 6, {})):
            fork_session("demo", name, **opts)
            path = self.path.with_name(name + ".jsonl")
            self.assertEqual(path.read_bytes(), b"".join(source.splitlines(True)[:count]))
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotEqual(path.stat().st_ino, self.path.stat().st_ino)
            with prepare_context("branch", session=name, history_turns=10) as ctx:
                self.assertEqual(ctx.history_turns_included, count)
                self.assertNotIn(f"问{count + 1}", ctx.prompt)
                ctx.commit("new", "branch")
            self.assertEqual(self.path.read_bytes(), source)

    def test_fork_locks_and_aborts_without_partial_copies(self):
        with prepare_context("original", session="demo") as ctx:
            ctx.commit("ok", "a" * 32)
            with self.assertRaises(BlockingIOError):
                fork_session("demo", "target", turn=1)
        with prepare_context("busy", session="target"):
            with self.assertRaises(BlockingIOError):
                fork_session("demo", "target", turn=1)
        for opts in ({"turn": 2}, {"run_id": "f" * 32}):
            with self.assertRaises(TurnNotFound):
                fork_session("demo", "target", **opts)
        with self.assertRaises(FileExistsError):
            fork_session("demo", "demo", turn=1)
        target = self.path.with_name("target.jsonl")
        self.assertFalse(target.exists())
        target.symlink_to(self.path)
        with self.assertRaises(PermissionError):
            fork_session("demo", "target", turn=1)
        target.unlink()
        with self.path.open("ab") as out:
            out.write(b'{"prompt":')
        with self.assertRaises(OSError):
            fork_session("demo", "target", turn=2)
        self.assertFalse(target.exists())
        self.assertFalse(target.with_name(".target.jsonl.pending").exists())

    def test_local_byte_limit_and_external_default(self):
        big = "é" * 16000
        with prepare_context("first", session="demo") as ctx:
            ctx.commit(big, "one")
        with prepare_context("second", session="demo") as ctx:
            self.assertEqual(ctx.prompt, "second")
            self.assertTrue(ctx.history_truncated)
            ctx.commit("retry", "one")
        with prepare_context("third", session="demo", history_bytes="32K") as ctx:
            self.assertIn(big, ctx.prompt)
            self.assertEqual(ctx.history_turns_included, 1)
        raw = json.dumps({"prompt": "new", "history": [
            {"role": "user", "content": "first"}, {"role": "assistant", "content": big}]})
        with prepare_context(raw, input_format="json") as ctx:
            self.assertIn(big, ctx.prompt)

    def test_session_lock_covers_recall_and_commit(self):
        def run(i):
            with prepare_context(str(i), session="demo", history_turns="10") as ctx:
                ctx.commit("done", str(i))
                return ctx.history_turns_included

        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sorted(pool.map(run, range(6))), list(range(6)))

    def test_list_private_transcript_names_only(self):
        self.assertEqual(list_sessions(), [])
        with self.assertRaises(FileNotFoundError):
            forget_session("demo")
        self.assertFalse(self.path.parent.parent.exists())
        root = self.path.parent
        root.parent.mkdir(mode=0o700)
        root.mkdir(mode=0o700)
        for name in ("z.jsonl", "a.jsonl", "bad..name.jsonl", "notes", ".z.jsonl.pending"):
            (root / name).touch(mode=0o600)
        (root / "a.jsonl").write_bytes(b"not valid JSON")
        self.path.symlink_to("a.jsonl")
        os.mkfifo(root / "pipe.jsonl", 0o600)
        self.assertEqual(list_sessions(), ["a", "z"])
        with self.assertRaises(OSError):
            forget_session("demo")
        self.assertTrue(self.path.is_symlink())

    def test_forget_uses_run_lock_and_removes_pending_copy(self):
        lock = self.path.with_name(".demo.lock")
        pending = self.path.with_name(".demo.jsonl.pending")
        with ThreadPoolExecutor() as pool, prepare_context("ask", session="demo") as ctx:
            ctx.commit("answer", "one")
            inode = lock.stat().st_ino
            pending.touch(mode=0o600)
            with self.assertRaises(BlockingIOError):
                pool.submit(forget_session, "demo").result(timeout=2)
            self.assertTrue(self.path.exists() and pending.exists())
        forget_session("demo")
        self.assertFalse(self.path.exists() or pending.exists())
        self.assertEqual(lock.stat().st_ino, inode)
        pending.touch(mode=0o600)
        with self.assertRaises(FileNotFoundError):
            forget_session("demo")
        self.assertFalse(pending.exists())

    def test_refuse_unsafe_or_damaged_history(self):
        with self.assertRaises(ValueError), prepare_context("test", session="../demo"):
            pass
        self.path.parent.parent.mkdir(mode=0o700)
        self.path.parent.mkdir(mode=0o700)
        self.path.symlink_to("missing")
        with self.assertRaises(OSError), prepare_context("test", session="demo"):
            pass
        self.path.unlink()
        self.path.touch(mode=0o600)
        self.path.write_bytes(b'{"prompt":')
        with self.assertRaises(OSError), prepare_context("test", session="demo"):
            pass
        self.assertEqual(self.path.read_bytes(), b'{"prompt":')

    def test_external_pairs_and_utf8_budget(self):
        pair = [{"role": "user", "content": "é\nsecond"}, {"role": "assistant", "content": "ok"}]
        raw = json.dumps({"prompt": "new", "history": pair * 4})
        with prepare_context(raw) as ctx:
            self.assertEqual(ctx.prompt, raw)
        with prepare_context(raw, input_format="json") as ctx:
            self.assertEqual(ctx.history_turns_included, 4)
            self.assertIn("é\n> second", ctx.prompt)
            ctx.commit("answer", "external")
        self.assertFalse(self.path.parent.exists())
        prefix = "Prior conversation (quoted history)\n[user] é\n> second\n[assistant] ok\n\nCurrent user message\n"
        for delta, expected in [(0, prefix + "new"), (-1, "new")]:
            with prepare_context(raw, input_format="json", history_bytes=len(prefix.encode()) + delta) as ctx:
                self.assertEqual(ctx.prompt, expected)
        with self.assertRaises(ValueError), prepare_context(raw, input_format="json", history_age="1h"):
            pass
        pair[1]["completed_at"] = "2001-01-01T00:00:00Z"
        dated = json.dumps({"prompt": "new", "history": pair})
        with prepare_context(dated, input_format="json", history_age="1h") as ctx:
            self.assertEqual(ctx.prompt, "new")

    def test_invalid_inputs(self):
        for raw in ('{"prompt":"a","prompt":"b"}', '{"prompt":"a","history":[{}]}',
                    '{"prompt":"a","history":[{},{}]}', '{"prompt":"a","extra":1}'):
            with self.assertRaises(ValueError), prepare_context(raw, input_format="json"):
                pass
        with self.assertRaises(ValueError), prepare_context('{"prompt":"a"}', session="demo", input_format="json"):
            pass
        self.assertFalse(self.path.parent.exists())


if __name__ == "__main__":
    unittest.main()
