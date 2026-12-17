# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Exercise the actual launcher and context selection without model credentials."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from grading import grade
from history_cases import CASES, prepare_history
from listings import output, patterns
from publish import BASELINE, read
from report import check, task_metrics
from run import prepare, run_cli, SHELL, TASKS, VENDORS


class Cases(unittest.TestCase):
    def test_listing_commands_match_published_suite(self):
        root = Path(__file__).resolve().parents[1]
        if not (root / ".git").exists() or subprocess.check_output(
                ["git", "rev-parse", "--is-shallow-repository"], cwd=root, text=True).strip() == "true":
            self.skipTest("Historical listings require a full clone")
        rows = list(patterns())
        expected = read(BASELINE)
        self.assertEqual([(fixture, command) for fixture, command, _ in rows],
                         [(row["fixture"], row["command"]) for row in expected])
        for (_, command, text), row in zip(rows, expected):
            if command.startswith("git diff --name-only"):
                self.assertEqual(len(text.encode()), row["stdout_bytes"])

    def test_commands_and_rubrics(self):
        for case in [*SHELL, *TASKS]:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                command, prompt, expected, args = prepare(work, case)
                if command:
                    self.assertTrue(output(work, command).strip())
                self.assertFalse((work / "case.json").exists())
                self.assertEqual(args, [])
                self.assertTrue(grade(expected if isinstance(expected, str) else json.dumps(expected),
                                      expected)["correct"])
                self.assertTrue(prompt)

    def test_session_and_external_history_boundaries(self):
        for case in CASES:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp)
                prompt, expected, flags = prepare_history(home, case)
                vendor = home / "claude"
                vendor.write_text("""#!/bin/sh
data=$(cat)
case $data in *W-3817*) order=W-3817;; *) order=UNKNOWN;; esac
case $data in *K-6429*) lab=K-6429;; *) lab=UNKNOWN;; esac
printf '{"type":"result","subtype":"success","is_error":false,"result":"%s %s"}\\n' "$order" "$lab"
""")
                vendor.chmod(0o700)
                env = dict(HOME=tmp, PATH=f"{tmp}:/usr/local/bin:/usr/bin:/bin", AGENT_MCP="0",
                           AGENT_CAPTURE="0", AGENT_EFFORT="", LANG="C.UTF-8")
                result, tools = run_cli("claude", home, env, prompt, flags)
                self.assertEqual(result["status"], "completed")
                self.assertEqual(result["response"], f"{expected['work_order']} {expected['lab']}")
                turns = int(case.split("-")[1])
                self.assertEqual(result["history_turns_included"], turns)
                self.assertIs(result["history_truncated"], turns < 6)
                self.assertEqual((home / ".h-agent/sessions").is_dir(), case.startswith("session-"))
                self.assertEqual(tools, 0)

    def test_accounting_includes_failed_attempts(self):
        a = dict(totals=dict(input=100, output=10), passed=True, cached=30, ms=50,
                 status="completed", requests=[dict(since_start_ms=10)])
        b = dict(a, totals=dict(input=120, output=30), passed=False, cached=20, status="failed")
        self.assertEqual(task_metrics([a, b]), ["1/2", "260", "260", "50", "210", "10", "50"])
        self.assertEqual(task_metrics([b])[2], "—")
        self.assertEqual(task_metrics([a, dict(b, cached=None)])[3:5], ["—", "—"])

    def test_no_missing_or_duplicate_samples(self):
        rows = [dict(model="offline", vendor=v, case=c, rep=1, inline=inline, passed=False,
                     status="failed", totals=dict(input=0, output=0, requests=0), requests=[])
                for v in VENDORS for c in [*SHELL, *TASKS, *CASES]
                for inline in ([False] if c in CASES or c == "control" else [True, False])]
        self.assertEqual(check(rows, 1), ["offline"])
        for bad in (rows[:-1], [*rows, rows[0]], [], [*rows[1:], dict(rows[0], totals=None)]):
            with self.assertRaises(ValueError):
                check(bad, 1)
