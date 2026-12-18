# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Validate and publish a complete historical comparison without contacting a model."""
import argparse
from collections import Counter
from pathlib import Path
from statistics import median

from compare import CASES, CLIENTS, REVISIONS, schedule
from meter import accounting
from publish import counters, lines, measurements, read, require

REASONS = {"completed", "end_turn", "length", "max_output_tokens", "max_tokens",
           "stop", "tool_calls", "tool_use", "failed", "error", "incomplete"}


def sanitize(row):
    """Retain numeric measurements and known categories. No request or response text."""
    require(row["arm"] in REVISIONS and row["case"] in CASES and row["vendor"] in CLIENTS,
            "unexpected sample")
    require(row["inline"] is False and row["limit"] == 2048, "expected fixed shell conditions")
    require(row["totals"] is not None and row["totals"] == accounting(row["requests"])
            and row["totals"]["requests"] > 0, "missing or inconsistent metering")
    data = measurements(row)
    data["arm"] = row["arm"]
    if row.get("error"):
        require(row["error"] in {"vendor_error", "vendor_failed", "limit_reached", "refused",
                                 "invalid_vendor_output"}, "unexpected error code")
        data["error"] = row["error"]
    for raw, item in zip(row["requests"], data["requests"]):
        item.update(counters(raw, "tool_bytes"))
        if "finish_reason" in raw:
            require(raw["finish_reason"] in REASONS, "unexpected finish reason")
            item["finish_reason"] = raw["finish_reason"]
    requests = data["requests"]
    calls = [i for i, req in enumerate(requests) if req.get("calls")]
    verified = (len(calls) == 1 and requests[calls[0]]["calls"] == 1 and row["tools"] == 1
                and not any(req.get("blocked") for req in requests)
                and any(req.get("evidence") and req.get("tools") and req.get("http") == 200
                        for req in requests[calls[0] + 1:]))
    require(row["verified"] is verified, "inconsistent shell evidence")
    passed = verified and row["status"] == "completed" and row["grade"]["correct"]
    require(row["passed"] is passed, "inconsistent verdict")
    return data


def prepare(rows, reps):
    expected = Counter(schedule(reps, CLIENTS, CASES))
    actual = Counter((r["rep"], r["case"], r["vendor"], r["arm"]) for r in rows)
    require(reps > 0 and expected == actual, "incomplete or duplicated comparison")
    require(len({r["model"] for r in rows}) == 1 and rows[0]["model"], "mixed or missing models")
    return [sanitize(r) for r in rows]


def tokens(row):
    return row["totals"]["input"] + row["totals"]["output"]


def metrics(rows):
    passed = sum(r["passed"] for r in rows)
    spent = sum(map(tokens, rows))
    requests = [q for r in rows for q in r["requests"]]
    return [
        len(rows), sum(r["status"] == "completed" for r in rows),
        sum(r["verified"] for r in rows), passed,
        sum(any(q.get("blocked") for q in r["requests"]) for r in rows),
        sum(bool(q.get("repeat")) for q in requests),
        sum(any(q.get("repeat") for q in r["requests"]) for r in rows),
        sum(r["totals"]["input"] for r in rows), sum(r["totals"]["output"] for r in rows),
        spent, round(spent / passed) if passed else "—",
    ]


def table_line(values):
    return "| " + " | ".join(f"{n:,}" if type(n) is int else n for n in values) + " |"


def render(sources):
    lines = ["# Paired launcher measurements", "",
             "Tokens per pass includes the input and output of all attempts, "
             "including failed and blocked runs. "
             "A dash means no attempts passed. [Method and caveats](README.md)", ""]
    for label, rows in sources.items():
        lines.extend([f"## {label}", "",
                      "| CLI | Launcher | Runs | Completed | Tool verified | Passed | Blocked runs | "
                      "Repeat POSTs | Runs with repeats | Input | Output | Total | Tokens/pass |",
                      "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"])
        for vendor in (*CLIENTS, "Three native routes"):
            for arm in REVISIONS:
                subset = [r for r in rows if r["arm"] == arm and
                          (r["vendor"] == vendor if vendor in CLIENTS else r["vendor"] != "agy")]
                lines.append(table_line([vendor, arm, *metrics(subset)]))
        lines.extend(["", "Each task cell shows exact passes / attempts. "
                      "Tool bytes are the median compact UTF-8 size of the first successful "
                      "request containing tools in each run, after translation for agy.", "",
                      "| CLI | Launcher | Linux service | Junos export | Review | Tool bytes |",
                      "| --- | --- | ---: | ---: | ---: | ---: |"])
        for vendor in CLIENTS:
            for arm in REVISIONS:
                subset = [r for r in rows if r["vendor"] == vendor and r["arm"] == arm]
                scores = []
                for case in CASES:
                    sample = [r for r in subset if r["case"] == case]
                    scores.append(f"{sum(r['passed'] for r in sample)}/{len(sample)}")
                sizes = [next((q["tool_bytes"] for q in r["requests"]
                               if q.get("http") == 200 and q.get("tools")), None) for r in subset]
                size = round(median(sizes)) if all(sizes) else "—"
                lines.append(table_line([vendor, arm, *scores, size]))
        lines.append("")
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("small", type=Path, help="8B raw JSONL")
    parser.add_argument("large", type=Path, help="35B raw JSONL")
    parser.add_argument("dest", type=Path, help="new output directory")
    parser.add_argument("--reps", type=int, default=3)
    args = parser.parse_args()
    small, large = read(args.small), read(args.large)
    sources = {"8B": prepare(small, args.reps), "35B": prepare(large, args.reps)}
    require(small[0]["model"] != large[0]["model"], "expected two distinct models")
    report = render(sources)
    args.dest.mkdir()
    for label, rows in sources.items():
        (args.dest / f"{label.lower()}.jsonl").write_text(lines(rows), encoding="utf-8")
    (args.dest / "tables.md").write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
