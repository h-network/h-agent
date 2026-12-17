# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Two direct h-agent runs against one vLLM server, no meter or proxy, to check
named-session recall of a random marker with no tools. One summary line on stdout.

usage: direct_recall.py ENDPOINT
"""
import json
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from listings import request  # noqa: E402
from run import LAUNCHER, environment  # noqa: E402


def run(vendor, env, work, session, prompt):
    try:
        proc = subprocess.run([LAUNCHER, "run", vendor, "--session", session, "--stream", "-"],
                              input=prompt, text=True, capture_output=True, cwd=work, env=env,
                              timeout=90, start_new_session=True)
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}, 0, None
    events = [json.loads(line) for line in proc.stdout.splitlines() if line.startswith("{")]
    terminal = [e for e in events if e.get("type") in ("run.completed", "run.failed", "run.cancelled")]
    done = terminal[0] if len(terminal) == 1 else {"status": "no_result"}
    tools = sum(e.get("type") == "tool.started" for e in events)
    return done, tools, proc.returncode


def main():
    if len(sys.argv) != 2:
        sys.exit("usage: direct_recall.py ENDPOINT")
    endpoint = sys.argv[1]
    vendors = ["claude", "codex"]
    served, = request(endpoint, "/v1/models")["data"]
    marker = "mk-" + secrets.token_hex(6)
    with tempfile.TemporaryDirectory() as tmp:
        home, work = Path(tmp) / "home", Path(tmp) / "work"
        home.mkdir()
        work.mkdir()
        subprocess.run(["git", "init", "-q", work], check=True)
        # One home so the second vendor reads the first vendor's conversation.
        env = environment_for(vendors[0], home, endpoint, served)
        first, tools1, rc1 = run(vendors[0], env, work, "recall-qa",
                                 f"Use no tools. Remember this marker: {marker}. Reply only with: noted")
        env = environment_for(vendors[1], home, endpoint, served)
        second, tools2, rc2 = run(vendors[1], env, work, "recall-qa",
                                  "Use no tools. What marker did I ask you to remember? Reply with only the marker.")
        answer = second.get("response", "").strip()
        passed = (rc1 == rc2 == 0 and first["status"] == second["status"] == "completed"
                  and tools1 == tools2 == 0 and second.get("history_turns_included") == 1
                  and answer == marker)
        print(json.dumps(dict(model=served["id"], vendors=vendors,
                              first=dict(status=first["status"], tools=tools1, exit=rc1, usage=first.get("usage")),
                              second=dict(status=second["status"], tools=tools2, exit=rc2, usage=second.get("usage"),
                                          history=second.get("history_turns_included"),
                                          recalled=answer == marker, contains_marker=marker in answer),
                              passed=passed)))
        return 0 if passed else 1


def environment_for(vendor, home, endpoint, served):
    # environment() creates per-vendor config under HOME; the second vendor shares HOME
    # so ~/.h-agent/sessions is common. It points the proxy variables at a dead port and
    # exempts only localhost (for the meter), so a direct run must exempt the endpoint host.
    env = environment(home, vendor, endpoint, served["id"], served["max_model_len"])
    env["NO_PROXY"] += "," + urlsplit(endpoint).hostname
    if vendor == "claude":
        env.update(AGENT_CLAUDE_TOOLS="none", CLAUDE_CODE_MAX_OUTPUT_TOKENS="1024")
    return env


if __name__ == "__main__":
    sys.exit(main())
