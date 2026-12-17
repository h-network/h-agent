# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Render Markdown tables from the matched suite. Reject incomplete or duplicate samples."""
import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median

from history_cases import CASES as HISTORY
from meter import accounting
from run import SHELL, TASKS, VENDORS


def check(rows, reps):
    keys = [(x["model"], x["vendor"], x["case"], x["rep"], x.get("inline", False)) for x in rows]
    models = sorted({key[0] for key in keys})
    expected = {(m, v, case, rep, mode)
                for m in models for v in VENDORS for rep in range(1, reps + 1)
                for case in [*SHELL, *TASKS, *HISTORY]
                for mode in ([False] if case in HISTORY or case == "control" else [True, False])}
    if not keys or len(set(keys)) != len(keys) or set(keys) != expected:
        raise ValueError("incomplete or duplicated matrix")
    if len({r.get("limit", 2048) for r in rows}) != 1:
        raise ValueError("mixed request budgets")
    for r in rows:
        if not r["totals"] or r["totals"] != accounting(r["requests"]):
            raise ValueError("missing or inconsistent metering")
        if r["passed"] != (r["status"] == "completed" and r["verified"] and r["grade"]["correct"]):
            raise ValueError("inconsistent result")
        if r["passed"] and any(q.get("blocked") for q in r["requests"]):
            raise ValueError("accepted a blocked request")
        if r["passed"] and r["tools"]:
            idx = next(i for i, t in enumerate(r["requests"]) if t.get("calls"))
            if not any(t.get("evidence") and t.get("tools") for t in r["requests"][idx+1:]):
                raise ValueError("missing evidence after a tool call")
    return models


def tokens(row):
    return row["totals"]["input"] + row["totals"]["output"]


def mid(rows, fn):
    return f"{median(map(fn, rows)):,.0f}" if rows else "—"


def passes(rows):
    return sum(r["passed"] for r in rows)


def per_pass(n, wins):
    return f"{n / wins:,.0f}" if wins else "—"


def table(headers, lines, *, last=False):
    def line(items):
        print("| " + " | ".join(map(str, items)) + " |")
    line(headers)
    line(["---"] * len(headers))
    for items in lines:
        line(items)
    if not last:
        print()


def task_metrics(records):
    wins = passes(records)
    spent = sum(map(tokens, records))
    hits = [r["cached"] for r in records]
    cache = sum(hits) if None not in hits else None
    times = [r for r in records if r["status"] != "timeout"]
    first = [next((x["since_start_ms"] for x in r["requests"] if "since_start_ms" in x), None)
             for r in records]
    return [f"{wins}/{len(records)}", f"{spent:,}", per_pass(spent, wins),
            f"{cache:,}" if cache is not None else "—",
            per_pass(spent - cache, wins) if cache is not None else "—",
            mid([v for v in first if v is not None], int), mid(times, lambda r: r["ms"])]


def diagnostics(records):
    counts = Counter()
    for r in records:
        if any(q.get("blocked") for q in r["requests"]):
            counts["blocked"] += 1
        elif r["status"] != "completed":
            counts["failed"] += 1
        elif not r["verified"]:
            counts["unverified"] += 1
        elif not r["passed"]:
            counts["incorrect"] += 1
        else:
            counts["correct"] += 1
    requests = [q for r in records for q in r["requests"]]
    usage = [q["usage"] for q in requests if q.get("http") == 200]
    return [sum(r["tools"] for r in records), len(usage),
            sum(q.get("http") == 404 for q in requests),
            sum(bool(q.get("repeat")) for q in requests),
            sum(u.get("output_tokens", u.get("completion_tokens")) == records[0].get("limit", 2048)
                for u in usage),
            *(counts[k] for k in ("blocked", "failed", "unverified", "incorrect", "correct"))]


def render(rows, reps):
    models = check(rows, reps)
    for model in models:
        print(f"## {model}\n")
        data = [x for x in rows if x["model"] == model]
        print("### Shell command costs\n")
        print("Median server tokens per turn with the verified sample count in parentheses. "
              "Inline means the caller supplied stdout. Control already supplies the answer.\n")
        commands, history, scores, quality, detail = [], [], [], [], []
        for v in VENDORS:
            subset = [r for r in data if r["vendor"] == v]
            cols = []
            for name, mode in (("control", False), ("long", False), ("names", False),
                               ("long", True), ("names", True)):
                sample = [r for r in subset if r["case"] == name and r.get("inline", False) == mode
                          and r["verified"] and r["status"] == "completed"]
                cols.append(f"{mid(sample, tokens)} ({len(sample)})")
            commands.append([v, *cols])
            memory = []
            for name in HISTORY:
                sample = [r for r in subset if r["case"] == name]
                memory.append(f"{mid(sample, lambda r: r['totals']['input'])} ({passes(sample)}/{reps})")
            history.append([v, *memory])
            for mode in (False, True):
                selected = [r for r in subset if r["case"] in TASKS and r.get("inline", False) == mode]
                prefix = [v, "inline" if mode else "shell"]
                scores.append([*prefix, *task_metrics(selected)])
                quality.append([*prefix, *(passes([r for r in selected if r["case"] == c]) for c in TASKS)])
                detail.append([*prefix, *diagnostics(selected)])
        table(["CLI", "Control", "ls -l", "ls -1", "Inline long", "Inline names"], commands)
        print("### Workload totals\n")
        print("Every attempted workload contributes tokens, including failures. Cache hits are a "
              "subset of input. The final two columns give median milliseconds since launch.\n")
        table(["CLI", "Mode", "Pass", "Tokens", "Tokens/pass", "Cached", "Uncached + output/pass",
               "First delta", "Exit"], scores)
        print(f"Correct answers out of {reps} attempts per workload\n")
        table(["CLI", "Mode", *TASKS], quality)
        print("Tool starts and HTTP counts cover all attempts. Repeat counts byte-identical bodies. "
              "At cap counts requests that used the whole output allowance. The last five "
              "columns classify attempts in order of precedence.\n")
        table(["CLI", "Mode", "Tools", "HTTP 200", "404", "Repeat", "At cap", "Blocked",
               "Other failure", "Unverified", "Wrong answer or format", "Correct"], detail)
        print("### History\n")
        print("Median server input tokens with exact answer counts in parentheses. "
              "A missing fact must be reported as UNKNOWN.\n")
        table(["CLI", *HISTORY], history, last=model == models[-1])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--reps", type=int, default=3)
    args = parser.parse_args()
    render([json.loads(line) for p in args.files for line in p.read_text().splitlines()], args.reps)
