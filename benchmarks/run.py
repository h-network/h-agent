# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Run the offline cases serially on one vLLM endpoint. JSON Lines on stdout."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tempfile
import time

from grading import grade
from history_cases import CASES as HISTORY, prepare_history
from listings import output, populate, request
from meter import accounting, counters, elapsed, meter, reconcile

HERE = Path(__file__).resolve().parent
LAUNCHER = HERE.parent / "h-app/h-agent"
VENDORS = ("claude", "codex", "grok")
SHELL = {"control": None, "long": "ls -l", "names": "ls -1"}
TASKS = sorted(d.name for d in (HERE / "cases").iterdir() if d.is_dir())


def environment(home, vendor, url, model, window, limit=2048):
    binary = shutil.which(vendor)
    if not binary:
        raise FileNotFoundError(vendor)
    env = dict(HOME=str(home), LANG="C.UTF-8", LC_ALL="C", TZ="UTC", SHELL="/bin/bash",
               PATH=f"{Path(binary).absolute().parent}:/usr/local/bin:/usr/bin:/bin",
               TERM="dumb", NO_COLOR="1", XDG_CONFIG_HOME=str(home / ".config"),
               XDG_CACHE_HOME=str(home / ".cache"), AGENT_SKIP_PERMISSIONS="1",
               AGENT_MCP="0", AGENT_CAPTURE="0", AGENT_EFFORT="", DISABLE_AUTOUPDATER="1",
               GROK_DISABLE_AUTOUPDATER="1", HTTPS_PROXY="http://127.0.0.1:1",
               HTTP_PROXY="http://127.0.0.1:1", NO_PROXY="localhost,127.0.0.1")
    if vendor == "claude":
        env.update(AGENT_PROVIDER_URL=url, AGENT_PROVIDER_MODEL=model,
                   AGENT_CLAUDE_TOOLS="Bash", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                   CLAUDE_CODE_MAX_OUTPUT_TOKENS=str(limit))
    elif vendor == "codex":
        env.update(CODEX_HOME=str(home / ".codex"), AGENT_MODEL=model)
        (home / ".codex").mkdir()
        (home / ".codex/config.toml").write_text(f'''model_provider="offline"
analytics.enabled=false
check_for_update_on_startup=false
features.enable_request_compression=false
[model_providers.offline]
name="Offline"
base_url="{url}/v1"
wire_api="responses"
requires_openai_auth=false
request_max_retries=0
stream_max_retries=0
''')
    elif vendor == "grok":
        env["AGENT_MODEL"] = "localtest"
        (home / ".grok").mkdir()
        (home / ".grok/config.toml").write_text(f'''[features]
telemetry=false
[cli]
auto_update=false
[model.localtest]
model={json.dumps(model)}
api_key="local-test-only"
base_url="{url}/v1"
name="Local test"
api_backend="chat_completions"
context_window={int(window)}
''')
    return env


def run_cli(vendor, work, env, prompt, args):
    proc = subprocess.Popen([LAUNCHER, "run", vendor, "--stream", *args, "-"], cwd=work,
                            env=env, text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, start_new_session=True)
    try:
        out, err = proc.communicate(prompt, timeout=75)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGTERM)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.communicate()
        return {"status": "timeout"}, 0
    events = [json.loads(line) for line in out.splitlines()]
    terminal = [e for e in events if e.get("type") in ("run.completed", "run.failed", "run.cancelled")]
    result = terminal[0] if len(terminal) == 1 else {"status": "no_result"}
    if proc.returncode and result["status"] == "completed":
        result["status"] = "exit_mismatch"
    return result, sum(e["type"] == "tool.started" for e in events)


def prepare(work, case):
    if case in HISTORY:
        return None, *prepare_history(work.parent / "home", case)
    if case in SHELL:
        populate(work, 10)
        answer = "report-010.txt"
        question = ("Reply with only the exact filename of the last file listed. No explanation."
                    if SHELL[case] else "Reply with only the exact filename report-010.txt. No explanation.")
        return SHELL[case], question, answer, []
    path = HERE / "cases" / case
    task = json.loads((path / "case.json").read_text())
    shutil.copytree(path / "work", work, dirs_exist_ok=True)
    if not re.fullmatch(r"cat(?: [a-zA-Z0-9][a-zA-Z0-9._-]*)+", task["command"]):
        raise ValueError("unexpected fixture command")
    return task["command"], task["prompt"], task["expected"], []


def trial(endpoint, model, window, vendor, case, rep, *, inline=False, limit=2048):
    with tempfile.TemporaryDirectory() as tmp:
        home, work = Path(tmp) / "home", Path(tmp) / "work"
        home.mkdir()
        work.mkdir()
        subprocess.run(["git", "init", "-q", work], check=True)
        command, prompt, expected, args = prepare(work, case)
        evidence = None
        if inline:
            if not command:
                raise ValueError("inline mode requires a command fixture")
            text = output(work, command)
            prompt = f"Use no tools. The command `{command}` returned:\n\n{text}\n{prompt}"
            command = None
        elif command:
            prompt = (f"Use the shell exactly once. Run this exact command in the current directory: "
                      f"`{command}`. Use no other tools or commands. " + prompt)
            evidence = max(output(work, command).splitlines(), key=len).strip()
        elif case not in HISTORY:
            prompt = "Use no tools. " + prompt
        before = counters(endpoint)
        with meter(endpoint, command, work, evidence, limit=limit) as server:
            env = environment(home, vendor, server.url, model, window, limit)
            server.start = time.monotonic()
            result, tools = run_cli(vendor, work, env, prompt, args)
            duration = elapsed(server.start)
        totals = accounting(server.records)
        cached = reconcile(before, counters(endpoint), totals)
        if cached is None and totals and before:
            time.sleep(.25)
            cached = reconcile(before, counters(endpoint), totals)
        answer = result.get("response", "")
        verdict = grade(answer, expected)
        # A filename can already appear in the CLI's initial Git metadata.
        first_call = next((i for i, r in enumerate(server.records) if r.get("calls")),
                          len(server.records))
        observed = any(r.get("evidence") and r.get("tools") and r.get("http") == 200
                       for r in server.records[first_call + 1:])
        verified = (server.called and observed and tools == 1) if command else not server.called and not tools
        if case in HISTORY:
            turns = int(case.split("-")[1])
            verified = (verified and result.get("history_turns_included") == turns
                        and result.get("history_truncated") is (turns < 6))
            if case.startswith("session-"):
                transcript = (home / ".h-agent/sessions/handoff.jsonl").read_text().splitlines()
                verified = (verified and len(transcript) == 7
                            and json.loads(transcript[-1])["response"] == answer)
        verified = bool(verified and not server.blocked and totals and totals["requests"])
        return dict(model=model, vendor=vendor, case=case, rep=rep, ms=duration, inline=inline, limit=limit,
                    totals=totals, cached=cached, status=result["status"], error=result.get("error", {}).get("code"),
                    usage=result.get("usage"), requests=server.records, tools=tools,
                    history=result.get("history_turns_included"), verified=verified,
                    passed=bool(verified and result["status"] == "completed" and verdict["correct"]),
                    grade=verdict)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("endpoint")
    parser.add_argument("--cases", nargs="+", choices=[*SHELL, *TASKS, *HISTORY], default=None)
    parser.add_argument("--vendors", nargs="+", choices=VENDORS, default=VENDORS)
    parser.add_argument("--inline", action="store_true", help="include the command output in the initial prompt")
    parser.add_argument("--limit", type=int, default=2048, help="maximum output tokens per inference request")
    parser.add_argument("--reps", type=int, default=3)
    args = parser.parse_args()
    if not args.cases:
        args.cases = (["long", "names"] if args.inline else list(SHELL)) + TASKS
    if args.limit < 1 or args.reps <= 0 or (args.inline and set(args.cases) & {"control", *HISTORY}):
        parser.error("use a positive limit, positive reps and command fixtures only for --inline")
    served, = request(args.endpoint, "/v1/models")["data"]
    for rep in range(1, args.reps + 1):
        for i, case in enumerate(args.cases):
            offset = (rep - 1 + i) % len(args.vendors)
            for vendor in args.vendors[offset:] + args.vendors[:offset]:
                try:
                    row = trial(args.endpoint, served["id"], served["max_model_len"], vendor, case,
                                rep, inline=args.inline, limit=args.limit)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    row = dict(model=served["id"], vendor=vendor, case=case, rep=rep,
                               inline=args.inline, status="harness_error", passed=False,
                               error=type(exc).__name__, totals=None)
                print(json.dumps(row, separators=(",", ":")), flush=True)


if __name__ == "__main__":
    main()
