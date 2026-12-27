# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Explicit synthetic dataset lab. No default lab, live history, provider or network."""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h_agent_dataset import Denied, Lab  # noqa: E402


def decide(messages):
    for message in messages:
        print(message["role"], json.dumps(message["content"], ensure_ascii=True), file=sys.stderr)
    print("Approve this exact, authorized, self-contained and correct pair for training format? [y/N]",
          file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() in ("y", "yes")


def main():
    parser = argparse.ArgumentParser(prog="h-agent dataset", description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init", help="create a private disposable lab and print its absolute path")
    for action, description in (
        ("enroll", "allow local preview of a generated session, invalidating earlier enrollment"),
        ("review", "review each eligible pair and print the review ID"),
        ("build", "write a new private export inside the lab (Linux only)"),
        ("verify", "check an issued export against its live source and approvals"),
        ("withdraw", "revoke a review or a training origin across forks"),
        ("audit", "check issued versions and quarantine withdrawn or interrupted exports"),
    ):
        cmd = commands.add_parser(action, help=description, description=description, allow_abbrev=False)
        cmd.add_argument("--lab", required=True, help="absolute path printed by dataset init")
        if action in ("enroll", "review"):
            cmd.add_argument("--session", required=True, help="generated session name, e.g. demo")
        if action == "review":
            cmd.add_argument("--purpose", required=True, choices=["train"])
        elif action == "build":
            cmd.add_argument("--review", required=True)
            cmd.add_argument("--out", required=True, help="unused directory name under LAB/exports")
        elif action == "verify":
            cmd.add_argument("version", help="directory name under LAB/exports")
        elif action == "withdraw":
            opt = cmd.add_mutually_exclusive_group(required=True)
            opt.add_argument("--review")
            opt.add_argument("--origin")
    args = parser.parse_args()
    if args.action == "init":
        print(Lab.create().home)
        return
    lab = Lab(args.lab)
    if args.action == "enroll":
        lab.enroll(args.session)
    elif args.action == "review":
        print(lab.review(args.session, args.purpose, decide))
    elif args.action == "build":
        lab.build(args.review, args.out)
        print(lab.exports / args.out)
    elif args.action == "verify":
        print(f"verified {lab.verify(args.version)} synthetic examples")
    elif args.action == "withdraw":
        print(json.dumps(dict(withdrawn=lab.withdraw(review_id=args.review, origin=args.origin))))
    elif args.action == "audit":
        report = lab.audit()
        print(json.dumps(report, sort_keys=True))
        if any(result == "retry" or result.endswith("manual cleanup required")
               for result in report.values()):
            sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except Denied as exc:
        sys.exit(f"h-agent dataset: {exc}")
    except BlockingIOError:
        sys.exit("h-agent dataset: session busy")
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        sys.exit("h-agent dataset: missing, unsafe or invalid lab data or storage failure")
    except KeyboardInterrupt:
        sys.exit(130)
