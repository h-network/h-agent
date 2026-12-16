# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Entrypoint used by the Bash launcher for run and serve."""

import argparse
import json
import os
from pathlib import Path
import signal
import sys
import threading

# h-agent launches this file with -I. Import siblings from the installation,
# even when the working directory contains an unrelated h_agent package.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from h_agent.runner import EFFORTS, PROVIDERS, Run, invoke


def output(record):
    print(json.dumps(record, separators=(",", ":"), allow_nan=False), flush=True)


def main(argv):
    if sys.version_info < (3, 10):
        sys.exit("h-agent run and serve require Python 3.10 or newer")
    if argv[0] == "serve":
        from h_agent.server import main as serve
        return serve(argv[1:])
    parser = argparse.ArgumentParser(prog="h-agent run", allow_abbrev=False)
    parser.add_argument("provider", choices=PROVIDERS)
    parser.add_argument("prompt", nargs="?", help="single prompt or - to read stdin")
    parser.add_argument("--model")
    parser.add_argument("--effort", help="empty string delegates to the vendor")
    parser.add_argument("--profile", help="tuning profile")
    parser.add_argument("--account", help="vendor account")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="one terminal JSON object")
    mode.add_argument("--stream", action="store_true", help="ordered JSON Lines events")
    args = parser.parse_intermixed_args(argv[1:])
    if args.effort is not None and args.effort not in EFFORTS[args.provider]:
        parser.error(f"unsupported effort for {args.provider}")
    prompt = args.prompt
    if prompt is None or prompt == "-":
        if sys.stdin.isatty() and prompt is None:
            parser.error("supply a prompt or pipe it on stdin")
        prompt = sys.stdin.read()
    if not prompt.strip() or "\0" in prompt:
        parser.error("supply a nonempty text prompt")
    env = os.environ.copy()
    for option in ("model", "effort", "profile", "account"):
        value = getattr(args, option)
        if value is not None:
            env["AGENT_" + option.upper()] = value

    cancel = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: cancel.set())
    run = Run(args.provider, output if args.stream else lambda event: None,
              agent_name=env.get("AGENT_NAME"),
              requested_model=env.get("AGENT_MODEL") or env.get("AGENT_PROVIDER_MODEL"))
    run.send("run.started")
    result = invoke(run, prompt, env=env, cwd=None, cancel=cancel)
    terminal = run.finish(result)
    if args.json:
        output({k: v for k, v in terminal.items() if k not in ("type", "sequence")})
    elif not args.stream:
        if result["status"] == "completed":
            text = result["response"]
            sys.stdout.write(text if text.endswith("\n") else text + "\n")
        else:
            print(result.get("error", {}).get("message", "Run cancelled."), file=sys.stderr)
    if result["status"] == "completed":
        return 0
    if result["status"] == "cancelled":
        return 130
    return 127 if result["error"]["code"] == "missing_vendor" else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        # A disconnected pipe should not leave a vendor child running.
        sys.stdout = None
        sys.exit(1)
