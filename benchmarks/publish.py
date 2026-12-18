# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Publish a new dated comparison from saved benchmark measurements, offline."""
import argparse
from collections import Counter
from contextlib import redirect_stdout
from datetime import date
import fcntl
import io
import json
import os
from pathlib import Path
import re
import tempfile

from grading import _unique
from meter import ROUTES
import report

RESULTS = Path(__file__).resolve().parent / "results"
BASELINE = RESULTS / "2026-12-17" / "outputs-8b.jsonl"
USAGE_KEYS = set("""
cache_creation cache_creation_input_tokens cache_read_tokens cache_read_input_tokens cache_write_input_tokens
cache_write_tokens cached_input_tokens cached_tokens cached_tokens_per_turn completion_tokens
completion_tokens_details ephemeral_1h_input_tokens ephemeral_5m_input_tokens fallback_credit
inference_geo input_tokens input_tokens_details input_tokens_per_turn iterations output_tokens
output_tokens_details output_tokens_per_turn prompt_tokens prompt_tokens_details reasoning_output_tokens
reasoning_tokens server_tool_use service_tier speed thinking_tokens tool_output_tokens
tool_output_tokens_per_turn total_tokens web_fetch_requests web_search_requests audio_tokens
accepted_prediction_tokens rejected_prediction_tokens
""".split())


def require(ok, message):
    if not ok:
        raise ValueError(message)


def read(path):
    return [json.loads(line, object_pairs_hook=_unique)
            for line in path.read_text(encoding="utf-8").splitlines()]


def check_usage(value):
    # Reject unfamiliar usage rather than silently deleting or editing native data.
    if isinstance(value, dict):
        require(value.keys() <= USAGE_KEYS, "unknown usage field")
        for item in value.values():
            check_usage(item)
    elif isinstance(value, list):
        for item in value:
            check_usage(item)
    else:
        require(value is None or type(value) in (int, bool, float)
                or value in ("", "standard", "default", "priority", "auto", "fast"),
                "unknown usage value")


def counters(row, fields):
    data = {k: row[k] for k in fields.split() if k in row}
    require(all(v is None or type(v) in (int, bool) for v in data.values()), "invalid counter")
    return data


def measurements(row):
    data = counters(row, "rep ms inline limit cached tools history verified passed")
    require(row["status"] in ("failed", "cancelled", "timeout", "completed"), "invalid status")
    data.update(vendor=row["vendor"], case=row["case"], status=row["status"],
                totals=counters(row["totals"], "input output requests"),
                grade=counters(row["grade"], "correct true_positives false_positives missed functions_found"),
                requests=[])
    for request in row["requests"]:
        item = counters(request, "tools http calls first_delta_ms since_start_ms elapsed_ms "
                                "repeat evidence disconnected")
        if "route" in request:
            require(request["route"] in ROUTES, "unexpected route")
            item["route"] = request["route"]
        if request.get("blocked"):
            item["blocked"] = True
        if "usage" in request:
            check_usage(request["usage"])
            item["usage"] = request["usage"]
        data["requests"].append(item)
    check_usage(row["usage"])
    data["usage"] = row["usage"]
    return data


def source(folder, label, reps):
    rows = [r for name in ("shell", "history", "inline") for r in read(folder / f"{name}.jsonl")]
    listings = read(folder / "outputs.jsonl")
    models = {r["model"] for r in rows + listings}
    require(len(models) == 1 and all(isinstance(m, str) and m for m in models), "mixed or missing model")
    report.check(rows, reps)

    # Match the checked-in suite without executing the listing commands.
    def commands(records):
        return Counter((r["fixture"], r["command"]) for r in records)

    require(commands(listings) == commands(read(BASELINE)), "unexpected or incomplete listings")
    outputs = []
    for row in listings:
        counts = counters(row, "command_tokens stdout_bytes stdout_tokens")
        require(len(counts) == 3 and all(type(n) is int and n >= 0 for n in counts.values()),
                "invalid listing counts")
        outputs.append(dict(model=label, fixture=row["fixture"], command=row["command"], **counts))
    return [dict(model=label, **measurements(r)) for r in rows], outputs


def lines(records):
    return "".join(json.dumps(r, separators=(",", ":"), allow_nan=False) + "\n" for r in records)


def overview(day, rows):
    """Keep the CLI choice visible in the index without hand-copying scores."""
    data = []
    for model in sorted({r["model"] for r in rows}):
        for vendor in report.VENDORS:
            sample = [r for r in rows if r["model"] == model and r["vendor"] == vendor]
            listing = [r for r in sample if r["case"] == "long" and not r.get("inline")
                       and r["verified"] and r["status"] == "completed"]
            tasks = [r for r in sample if r["case"] in report.TASKS]
            shell = report.task_metrics([r for r in tasks if not r.get("inline")])
            inline = report.task_metrics([r for r in tasks if r.get("inline")])
            data.append([model, vendor, report.mid(listing, report.tokens),
                         shell[0], shell[2], inline[0], inline[2]])
    with redirect_stdout(io.StringIO()) as table:
        report.table(["Model", "CLI", "`ls -l` tokens", "Shell pass", "Shell tokens/pass",
                      "Inline pass", "Inline tokens/pass"], data, last=True)
    return (f"## Latest comparison • [{day}]({day}/tables.md)\n\n"
            "Shell tasks require the CLI to read the evidence. Inline tasks supply it in the prompt. "
            "Tokens per pass include failed attempts. The listing column is the median total for "
            "a verified ten-file `ls -l` turn. Compare CLIs within one model.\n\n" + table.getvalue())


def publish(args, root=RESULTS):
    day = date.fromisoformat(args.date).isoformat()
    require(day == args.date and args.reps > 0, "use YYYY-MM-DD and positive reps")
    require(re.fullmatch("[0-9a-f]{7,40}", args.revision), "expected Git revision in hex")
    intro = [f"# Local CLI comparison for {day}", "",
             f"Revision `{args.revision}`. {args.reps} repetitions per case and mode.", ""]
    for vendor in report.VENDORS:
        version = getattr(args, vendor)
        require(re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[-+][A-Za-z0-9.-]+)?", version),
                "expected CLI version like 1.2.3")
        intro.append(f"- {vendor} `{version}`")
    intro.extend(["", "[Comparison tables](tables.md) · [Method](../../README.md)", ""])
    require(len({Path(folder).resolve() for _, folder in args.source}) == len(args.source),
            "repeated source directory")
    files, rows, labels = {}, [], set()
    for i, (label, folder) in enumerate(args.source, 1):
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ()_-]{0,63}", label)
                and label == label.strip() and label.casefold() not in labels, "invalid or duplicate label")
        labels.add(label.casefold())
        runs, outputs = source(Path(folder), label, args.reps)
        rows.extend(runs)
        files[f"runs-{i}.jsonl"] = lines(runs)
        files[f"outputs-{i}.jsonl"] = lines(outputs)
        intro.append(f"- {label} · [Runs](runs-{i}.jsonl) · [Listings](outputs-{i}.jsonl)")
    with redirect_stdout(io.StringIO()) as tables:
        report.render(rows, args.reps)
    files["tables.md"] = tables.getvalue()
    intro.extend(["", f"Each request allows up to {rows[0].get('limit', 2048)} tokens.", ""])
    files["README.md"] = "\n".join(intro)
    save(root, day, files, overview(day, rows))


def save(root, day, files, summary):
    root.mkdir(exist_ok=True, parents=True)
    target = root / day
    index = root / "README.md"
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        stage = Path(tmp) / "snapshot"
        stage.mkdir()
        for name, body in files.items():
            (stage / name).write_text(body, encoding="utf-8")
        # Serialize cooperating publishers. Preserve any hand-written index notes.
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            require(not target.exists() and not target.is_symlink(), "snapshot already exists")
            require(not index.is_symlink(), "invalid results index")
            text = index.read_text(encoding="utf-8") if index.exists() else "# Benchmark results\n\n"
            dates = {p.name for p in root.iterdir() if re.fullmatch(r"\d{4}-\d\d-\d\d", p.name)
                     and (p / "README.md").is_file()}
            if not dates or day > max(dates):
                start, end = "<!-- latest -->", "<!-- /latest -->"
                section = f"{start}\n{summary}{end}"
                if start in text:
                    before, _, rest = text.partition(start)
                    _, closed, after = rest.partition(end)
                    require(closed, "incomplete comparison in index")
                    text = before + section + after
                else:
                    text = text.rstrip() + "\n\n" + section + "\n\n## Archive\n\n"
            for name in sorted(dates | {day}, reverse=True):
                if f"]({name}/README.md)" not in text:
                    text += ("" if text.endswith("\n") else "\n") + f"- [{name}]({name}/README.md)\n"
            updated = Path(tmp) / "index"
            updated.write_text(text, encoding="utf-8")
            stage.rename(target)
            updated.replace(index)
        finally:
            os.close(fd)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", nargs=2, action="append", required=True, metavar=("LABEL", "DIR"))
    parser.add_argument("--reps", type=int, default=3)
    for name in ("date", "revision", *report.VENDORS):
        parser.add_argument("--" + name, required=True)
    args = parser.parse_args(argv)
    try:
        publish(args)
    except (ValueError, KeyError, TypeError, OSError, StopIteration, RecursionError) as exc:
        parser.error(str(exc) if type(exc) is ValueError else "check inputs and results directory")


if __name__ == "__main__":
    main()
