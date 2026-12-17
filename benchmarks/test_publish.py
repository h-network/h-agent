# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Republish the archived comparison into private temporary directories."""
from argparse import Namespace
import json
from pathlib import Path
import tempfile
import unittest

import publish
import report


class PublishTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.root = self.work / "results"
        old = self.root / "2026-12-17"
        old.mkdir(parents=True)
        (old / "README.md").write_text("keep")
        self.args = Namespace(date="2026-12-18", revision="a237f68", reps=3,
                              claude="2.1.311", codex="0.166.0", grok="1.0.112", source=[])
        self.target = self.root / self.args.date
        self.add_source("8b")

    def add_source(self, name):
        folder = self.work / name
        folder.mkdir()
        self.args.source.append(({"8b": "A 8B", "35b": "B 35B"}[name], folder))
        archive = publish.BASELINE.parent
        runs = publish.read(archive / f"runs-{name}.jsonl")
        outputs = publish.read(archive / f"outputs-{name}.jsonl")
        batches = {"shell": [], "inline": [], "history": [], "outputs": outputs}
        for row in runs:
            batch = "history" if row["case"] in report.HISTORY else "inline" if row.get("inline") else "shell"
            batches[batch].append(row)
        for key, rows in batches.items():
            (folder / f"{key}.jsonl").write_text(publish.lines(rows))
        return runs

    def test_comparison(self):
        original = self.add_source("35b")
        publish.publish(self.args, self.root)
        runs = publish.read(self.target / "runs-2.jsonl")
        self.assertEqual(len(runs), 198)
        self.assertEqual([r["usage"] for r in runs], [r["usage"] for r in original])
        self.assertEqual([q.get("usage") for r in runs for q in r["requests"]],
                         [q.get("usage") for r in original for q in r["requests"]])
        self.assertEqual(report.check(runs, 3), ["B 35B"])
        self.assertEqual(len(publish.read(self.target / "outputs-2.jsonl")), 29)
        tables = (self.target / "tables.md").read_text()
        archive = (publish.BASELINE.parent / "tables.md").read_text()
        expected = archive.replace("Qwen3-VL-8B-Instruct", "A 8B").replace("Qwen4-35B-A3B (local build)", "B 35B")
        self.assertEqual(tables, expected)
        index = (self.root / "README.md").read_text()
        for day in ("2026-12-17", "2026-12-18"):
            self.assertIn(f"]({day}/README.md)", index)
        self.assertIn("B 35B | claude | 6,425 | 10/18", index)
        self.assertIn("14/18 | 11,183", index)
        self.assertIn("2026-12-18/tables.md", index)

    def test_private_fields_and_new_dates(self):
        path = self.work / "8b/shell.jsonl"
        rows = publish.read(path)
        private = "http://private.invalid:1234"
        rows[0].update(endpoint=private, prompt=private, response=private, session_id=private)
        rows[0]["requests"][0]["body"] = private
        rows[0]["grade"]["reason"] = private
        path.write_text(publish.lines(rows))
        publish.publish(self.args, self.root)
        for file in self.target.iterdir():
            self.assertNotIn(private, file.read_text())
            self.assertNotIn(rows[0]["model"], file.read_text())
        index = self.root / "README.md"
        index.write_text(index.read_text() + "Keep this note.\n")
        before = {p: p.read_bytes() for p in self.root.rglob("*") if p.is_file()}
        with self.assertRaises(ValueError):
            publish.publish(self.args, self.root)
        for p, contents in before.items():
            self.assertEqual(p.read_bytes(), contents)
        self.args.date = "2026-12-19"
        publish.publish(self.args, self.root)
        self.assertIn("Keep this note.", index.read_text())
        self.assertEqual(index.read_text().count("2026-12-18/README.md"), 1)
        self.assertIn("2026-12-19/README.md", index.read_text())
        self.assertNotIn("2026-12-18/tables.md", index.read_text())
        self.args.date = "2026-12-16"
        publish.publish(self.args, self.root)
        self.assertIn("2026-12-19/tables.md", index.read_text())
        self.assertIn("2026-12-16/README.md", index.read_text())

    def test_published_index_matches_dated_measurements(self):
        latest = max(p for p in publish.RESULTS.glob("????-??-??") if (p / "README.md").is_file())
        rows = [r for path in latest.glob("runs-*.jsonl") for r in publish.read(path)]
        index = (publish.RESULTS / "README.md").read_text()
        self.assertIn(publish.overview(latest.name, rows), index)

    def test_reject_invalid_inputs_before_writing(self):
        for name in ("history", "outputs"):
            path = self.work / f"8b/{name}.jsonl"
            rows = publish.read(path)
            for bad in (rows[:-1], rows + rows[:1], rows[:-1] + [rows[-1] | {"model": "other"}]):
                path.write_text(publish.lines(bad))
                with self.assertRaises(ValueError):
                    publish.publish(self.args, self.root)
                self.assertFalse(self.target.exists())
            path.write_text(publish.lines(rows))
        self.args.source *= 2
        with self.assertRaises(ValueError):
            publish.publish(self.args, self.root)
        self.args.source = [("http://private.invalid", self.work / "8b")]
        with self.assertRaises(ValueError):
            publish.publish(self.args, self.root)
        self.assertFalse(self.target.exists())

    def test_conflicting_comparison(self):
        self.add_source("35b")
        for name in ("shell", "history", "inline"):
            path = self.work / f"35b/{name}.jsonl"
            path.write_text(publish.lines([row | {"limit": 4096} for row in publish.read(path)]))
        with self.assertRaisesRegex(ValueError, "mixed request budgets"):
            publish.publish(self.args, self.root)
        self.args.source[1] = ("A 8B", self.work / "35b")
        with self.assertRaisesRegex(ValueError, "duplicate label"):
            publish.publish(self.args, self.root)
        self.assertFalse(self.target.exists())

    def test_unknown_usage_is_never_copied(self):
        path = self.work / "8b/inline.jsonl"
        rows = publish.read(path)
        rows[0]["requests"][0]["usage"]["private_id"] = "private"
        path.write_text(publish.lines(rows))
        with self.assertRaises(ValueError):
            publish.publish(self.args, self.root)
        self.assertFalse(self.target.exists())
