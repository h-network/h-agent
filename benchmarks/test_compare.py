# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Offline checks for the historical comparison, including real launchers with a fake CLI."""
import json
from pathlib import Path
import tempfile
import unittest

import compare
from compare_report import metrics, prepare, read, render, sanitize
from meter import valid_call

CASE = compare.CASES[0]


def example():
    return dict(model="private-id", vendor="claude", arm="historical", case=CASE, rep=1,
                inline=False, limit=2048, tools=1, verified=True, passed=True, status="completed",
                totals=dict(input=30, output=7, requests=2),
                usage=dict(input_tokens=30, output_tokens=7, cache_read_tokens=12),
                requests=[dict(route="/v1/messages", http=200, tools=7, tool_bytes=11200, calls=1,
                               usage=dict(input_tokens=10, output_tokens=2)),
                          dict(route="/v1/messages", http=200, tools=7, tool_bytes=11200, calls=0,
                               usage=dict(input_tokens=20, output_tokens=5), evidence=True)],
                grade=dict(correct=True))


class Comparison(unittest.TestCase):
    def test_same_adapter_launches_different_real_bash_defaults(self):
        with compare.launchers() as trees, tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            cli = work / "claude"
            cli.write_text("""#!/bin/sh
printf '%s\\n' "$@" > "$HOME/flags"
cat > "$HOME/prompt"
printf '%s\\n' '{"type":"result","subtype":"success","is_error":false,"result":"OK"}'
""")
            cli.chmod(0o700)
            for arm, tree in trees.items():
                env = dict(HOME=tmp, PATH=f"{tmp}:/usr/local/bin:/usr/bin:/bin", AGENT_MCP="0",
                           AGENT_PROVIDER_URL="http://127.0.0.1:1", AGENT_PROVIDER_MODEL="test",
                           AGENT_CAPTURE="0", AGENT_EFFORT="", AGENT_CLAUDE_TOOLS="Bash")
                result, tools = compare.launch("claude", work, env, "sample", [], tree=tree, window=16384)
                self.assertEqual((result["status"], result["response"], tools), ("completed", "OK", 0))
                self.assertEqual((work / "prompt").read_text(), "sample")
                flags = (work / "flags").read_text().splitlines()
                self.assertIn("Bash", flags)
                self.assertIn("stream-json", flags)
                self.assertEqual("Read" in flags, arm == "historical")
                self.assertEqual("--disable-slash-commands" in flags, arm == "lean")

    def test_agy_call_rejects_other_commands_and_daemons(self):
        args = dict(CommandLine="cat log", WaitMsBeforeAsync=5000, toolSummary="Read log")

        def valid(**extra):
            return valid_call("run_command", json.dumps({**args, **extra}), "cat log", "/work")

        self.assertTrue(valid())
        self.assertTrue(valid(IsDaemon=False, NotificationTimeoutSeconds=1))
        for bad in [dict(IsDaemon=True), dict(CommandLine="cat log; date"), dict(cwd="/"),
                    dict(Command="cat log"), dict(WaitMsBeforeAsync=True), dict(toolSummary=None)]:
            self.assertFalse(valid(**bad))

    def test_schedule_pairs_alternate_and_missing_or_duplicate_samples_fail(self):
        rows = [dict(example(), rep=i, case=c, vendor=v, arm=a)
                for i, c, v, a in compare.schedule(2, compare.CLIENTS, compare.CASES)]
        self.assertEqual(len(prepare(rows, 2)), 48)
        self.assertEqual([r["arm"] for r in rows if r["case"] == CASE and r["vendor"] == "claude"],
                         ["historical", "lean", "lean", "historical"])
        for bad in (rows[:-1], [*rows[1:], rows[-1]], [dict(rows[0], model="other"), *rows[1:]]):
            with self.assertRaises(ValueError):
                prepare(bad, 2)

    def test_false_verification_and_partial_metering_are_rejected(self):
        r = example()
        r["requests"][1].pop("evidence")
        with self.assertRaises(ValueError):
            sanitize(r)
        for totals in (None, dict(input=30, output=6, requests=2)):
            with self.assertRaises(ValueError):
                sanitize(dict(example(), totals=totals))

    def test_published_rows_drop_free_text_and_preserve_usage(self):
        row = dict(example(), prompt="private", response="private", endpoint="private")
        row["requests"][0]["body"] = "private"
        clean = sanitize(row)
        self.assertNotIn("private", json.dumps(clean))
        self.assertEqual(clean["usage"], row["usage"])
        self.assertEqual(clean["requests"][0]["usage"], row["requests"][0]["usage"])
        row["usage"]["other"] = "private"
        with self.assertRaises(ValueError):
            sanitize(row)

    def test_failed_attempts_cost_tokens_and_repeat_bodies_are_distinct_from_trials(self):
        failed = dict(example(), passed=False, status="failed")
        failed["requests"][1].update(repeat=True, blocked=True)
        failed["verified"] = False
        self.assertEqual(metrics([sanitize(example()), sanitize(failed)]),
                         [2, 1, 1, 1, 1, 1, 1, 60, 14, 74, 74])
        self.assertEqual(metrics([failed])[-1], "—")

    def test_published_tables_and_readme_match_the_raw_counters(self):
        archive = Path(__file__).parent / "historical"
        readme = (archive.parents[1] / "README.md").read_text()
        sources = {}
        wins = pairs = 0
        for label in ("8B", "35B"):
            rows = read(archive / f"{label.lower()}.jsonl")
            self.assertEqual(prepare([dict(r, model=label) for r in rows], 3), rows)
            sources[label] = rows
            native = [r for r in rows if r["vendor"] != "agy"]
            totals, scores = [], []
            costs = {}
            for arm in compare.REVISIONS:
                sample = [r for r in native if r["arm"] == arm]
                costs[arm] = {(r["vendor"], r["case"], r["rep"]):
                              r["totals"]["input"] + r["totals"]["output"] for r in sample}
                totals.append(sum(costs[arm].values()))
                scores.append(f"{sum(r['passed'] for r in sample)}/{len(sample)}")
            for key, old in costs["historical"].items():
                wins += costs["lean"][key] < old
                pairs += 1
            old, new = totals
            self.assertIn(f"| Qwen {label} | {old:,} | {new:,} | **{1 - new / old:.0%}** | "
                          f"{scores[0]} → {scores[1]} |", readme)
        self.assertIn(f"{wins} of {pairs} paired runs", readme)
        self.assertEqual(render(sources), (archive / "tables.md").read_text())
