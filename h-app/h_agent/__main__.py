# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Entrypoint used by the Bash launcher for run, session and serve."""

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
from h_agent import history, profiles, sessions, worker
from h_agent.runner import EFFORTS, PROVIDERS, Run


def output(record):
    print(json.dumps(record, separators=(",", ":"), allow_nan=False), flush=True)


def manage(argv):
    parser = argparse.ArgumentParser(prog="h-agent session", allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("list").add_argument("--json", action="store_true")
    commands.add_parser("forget").add_argument("name")
    args = parser.parse_args(argv)
    try:
        if args.action == "list":
            names = sessions.names()
            if args.json:
                output(names)
            else:
                for name in names:
                    print(name)
        else:
            sessions.forget(args.name)
        return 0
    except BlockingIOError:
        print("session: conversation is busy", file=sys.stderr)
    except FileNotFoundError:
        print("session: conversation not found", file=sys.stderr)
    except (OSError, ValueError):
        print("session: check the session name and storage permissions", file=sys.stderr)
    return 1


def read_request(args, env):
    prompt = args.prompt
    if prompt is None or prompt == "-":
        if sys.stdin.isatty() and prompt is None:
            raise ValueError("supply a prompt or pipe it on stdin")
        prompt = sys.stdin.read()
    elif args.input_format == "json":
        raise ValueError("--input-format json requires stdin")
    data = {}
    if args.input_format == "json":
        try:
            data = json.loads(prompt, object_pairs_hook=history.unique)
        except (ValueError, RecursionError):
            raise ValueError("invalid JSON input") from None
        if not isinstance(data, dict) or data.keys() - ({"prompt", "history"} | history.FIELDS):
            raise ValueError("expected an object with prompt, optional history and history limits")
        prompt = data.get("prompt")
    if not history.text(prompt).strip():
        raise ValueError("supply a nonempty text prompt")
    if args.session is not None:
        sessions.filename(args.session)
        if "history" in data:
            raise ValueError("cannot combine --session with external history")
    flags = {k: v for k, v in vars(args).items() if k in history.FIELDS and v is not None}
    limits = history.Limits.resolve(env, data, flags, profile=profiles.selected(env))
    exchanges = history.parse_history(data.get("history", []), limits)
    return prompt, limits, exchanges


def main(argv):
    if sys.version_info < (3, 10):
        sys.exit("h-agent run, session, serve and telegram require Python 3.10 or newer")
    if argv[0] == "telegram":
        from h_agent.telegram import main as telegram
        return telegram(argv[1:])
    if argv[0] == "serve":
        from h_agent.server import main as serve
        return serve(argv[1:])
    if argv[0] == "session":
        return manage(argv[1:])
    parser = argparse.ArgumentParser(prog="h-agent run", allow_abbrev=False)
    parser.add_argument("provider", choices=PROVIDERS)
    parser.add_argument("prompt", nargs="?", help="single prompt or - to read stdin")
    parser.add_argument("--model")
    parser.add_argument("--effort", help="empty string delegates to the vendor")
    parser.add_argument("--profile", help="tuning profile")
    parser.add_argument("--account", help="vendor account")
    parser.add_argument("--session", metavar="NAME", help="load and save a local conversation")
    parser.add_argument("--input-format", choices=("text", "json"), default="text",
                        help="read plain text (default) or a JSON request on stdin")
    parser.add_argument("--history-turns", type=int, help="complete prior exchanges (0 skips recall)")
    parser.add_argument("--history-age", help="maximum age, e.g. 30m, 2h, 7d")
    parser.add_argument("--history-bytes", dest="history_budget_bytes", type=history.byte_size,
                        metavar="SIZE", help="rendered UTF-8 bytes, e.g. 16384 or 16K")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="one terminal JSON object")
    mode.add_argument("--stream", action="store_true", help="ordered JSON Lines events")
    args = parser.parse_intermixed_args(argv[1:])
    if args.effort is not None and args.effort not in EFFORTS[args.provider]:
        parser.error(f"unsupported effort for {args.provider}")
    env = os.environ.copy()
    for option in ("model", "effort", "profile", "account"):
        value = getattr(args, option)
        if value is not None:
            env["AGENT_" + option.upper()] = value
    try:
        prompt, limits, exchanges = read_request(args, env)
    except UnicodeError:
        parser.error("invalid UTF-8 input")
    except ValueError as exc:
        parser.error(str(exc))

    cancel = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: cancel.set())
    run = Run(args.provider, output if args.stream else lambda event: None,
              agent_name=env.get("AGENT_NAME"),
              requested_model=env.get("AGENT_MODEL") or env.get("AGENT_PROVIDER_MODEL"))
    run.send("run.started")
    result = worker.turn(run, prompt, env=env, cwd=None, cancel=cancel, limits=limits,
                         conversation_id=args.session, exchanges=exchanges)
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
        sys.stdout = None
        sys.exit(1)
