# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""h-agent run with normalized output, structured input or a local session.

The launcher execs this file as
    python3 -I h_agent_run.py <launcher> <cli> [h-agent options] -- [native options] <prompt|->
with h-agent options already separated from native ones and written as
--json, --stream or --name=value. The native CLI still starts through the
launcher's plain run, so profiles, precedence, MCP and capture are shared.
"""

from contextlib import ExitStack
import json
import os
import queue
import signal
import subprocess
import sys
import threading
import time
import uuid

# -I leaves the script's directory off sys.path. The modules are installed
# beside the launcher.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h_agent_adapters import ADAPTERS, METADATA, REPEAT_THRESHOLD  # noqa: E402
from h_agent_context import TurnNotFound, forget_session, fork_session, list_sessions, prepare_context  # noqa: E402

MAX_LINE = 8 * 1024 * 1024
# Seconds a cancelled CLI gets between SIGTERM and SIGKILL.
GRACE = 3
HISTORY = ("session", "input-format", "history-turns", "history-bytes", "history-age")


class Usage(Exception):
    pass


class Cancelled(Exception):
    pass


def failure(code, message, result=None, exit_code=None):
    """A failure keeps native metadata but never a draft answer."""
    error = {"code": code, "message": message}
    if exit_code is not None:
        error["exit_code"] = exit_code
    meta = {k: v for k, v in (result or {}).items() if k in METADATA}
    return {**meta, "status": "failed", "error": error}


def cancelled(result=None):
    return {**{k: v for k, v in (result or {}).items() if k in METADATA}, "status": "cancelled"}


def parse(argv):
    launcher, cli, *rest = argv
    split = rest.index("--")
    options, native = rest[:split], rest[split + 1:]
    prompt = native.pop()
    opts = {"output": "text", "input-format": "text"}
    for option in options:
        name, _, value = option[2:].partition("=")
        if name in ("json", "stream"):
            if opts["output"] != "text":
                raise Usage("use either --json or --stream")
            opts["output"] = name
        elif name in HISTORY:
            opts[name] = value
    if opts["input-format"] not in ("text", "json"):
        raise Usage("--input-format must be text or json")
    if opts["input-format"] == "json" and prompt != "-":
        raise Usage("--input-format json reads the request from stdin; use -")
    if opts["output"] != "text" and any(a == "--output-format" or a.startswith("--output-format=")
                                        for a in native):
        raise Usage("--json and --stream set the native output format; "
                    "use 'h-agent " + cli + " ...' for native output")
    return launcher, cli, native, prompt, opts


def read_prompt(prompt):
    try:
        if prompt == "-":
            return sys.stdin.buffer.read().decode("utf-8")
        prompt.encode("utf-8")
        return prompt
    except UnicodeError:
        raise Usage("the prompt is not valid UTF-8") from None


class Runner:
    def __init__(self, cli, output):
        self.cli = cli
        self.output = output
        self.base = {"run_id": uuid.uuid4().hex, "provider": cli}
        self.sequence = 0
        self.tool_repetition = None
        self.started = time.monotonic()
        self.child = None
        self.term_at = None
        self.phase = "prepare"
        self.cancel = threading.Event()

    def emit(self, kind, **fields):
        self.sequence += 1
        if self.output == "stream":
            record = {**self.base, "sequence": self.sequence, "type": kind, **fields}
            print(json.dumps(record, separators=(",", ":")), flush=True)

    def signal(self, *_):
        self.cancel.set()
        if self.phase == "prepare":
            # Waiting for the session lock: nothing has started yet.
            raise Cancelled

    def stop(self, sig):
        # Only the CLI's own process group, which this run created.
        try:
            os.killpg(self.child.pid, sig)
        except ProcessLookupError:
            pass
        except PermissionError:
            # OpenShell can permit signalling our child while denying group
            # signals. Popen checks for exit before signalling the owned PID.
            self.child.send_signal(sig)

    def running(self):
        """False once a cancelled CLI has exited.

        Cancellation sends SIGTERM to the CLI's group, then SIGKILL after
        GRACE seconds, so a CLI that ignores SIGTERM cannot hold the run.
        """
        if self.cancel.is_set():
            if self.term_at is None:
                self.term_at = time.monotonic()
                self.stop(signal.SIGTERM)
            elif time.monotonic() - self.term_at > GRACE:
                self.stop(signal.SIGKILL)
            if self.child.poll() is not None:
                return False
        return True

    def invoke(self, launcher, native, text):
        adapter = ADAPTERS[self.cli]()
        # The adapter's options go first so a native -- cannot swallow them.
        argv = [launcher, "run", "--native-run", self.cli, *adapter.ARGS, *native, "-"]
        if self.cancel.is_set():
            return cancelled()
        try:
            self.child = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          start_new_session=True)
        except OSError:
            return failure("launch_failed", "Unable to start the CLI.")
        threading.Thread(target=self.feed_stdin, args=(adapter.stdin(text),), daemon=True).start()
        # A few lines of backlog; a full queue pauses the CLI's output.
        lines = queue.Queue(maxsize=16)
        threading.Thread(target=self.pump, args=(lines,), daemon=True).start()
        try:
            self.read(adapter, lines)
            if not self.cancel.is_set() and hasattr(adapter, "flush"):
                # The stream ended: let the adapter settle a pending failure.
                adapter.flush()
            while self.child.poll() is None and self.running():
                time.sleep(0.05)
        except ValueError:
            self.stop(signal.SIGKILL)
            self.child.wait()
            return failure("invalid_vendor_output", "Oversized vendor output.", adapter.result)
        except BaseException:
            # A closed stdout or an internal error must not orphan the CLI.
            self.stop(signal.SIGKILL)
            self.child.wait()
            raise
        if self.cancel.is_set():
            # Also ends any descendant still holding the output pipe.
            self.stop(signal.SIGKILL)
            self.child.wait()
            return cancelled(adapter.result)
        code = self.child.returncode
        result = adapter.result
        if result and result["status"] != "completed":
            if code and result["status"] == "failed":
                result["error"]["exit_code"] = code
            return result
        if code == 127:
            return failure("missing_vendor", f"Install {self.cli} and check PATH.", result, code)
        if code:
            return failure("vendor_failed", "The CLI exited unsuccessfully.", result, code)
        if not result:
            return failure("invalid_vendor_output", "The CLI exited without a completed result.")
        return result

    def feed_stdin(self, text):
        try:
            self.child.stdin.write(text.encode("utf-8"))
            self.child.stdin.close()
        except OSError:
            pass

    def pump(self, lines):
        """Hand native stdout lines to the main thread; b"" marks the end."""
        try:
            while True:
                line = self.child.stdout.readline(MAX_LINE + 1)
                lines.put(line)
                if not line or len(line) > MAX_LINE:
                    return
        except (OSError, ValueError):
            lines.put(b"")

    def read(self, adapter, lines):
        size = 0
        while True:
            if self.cancel.is_set():
                # No progress after a cancel: stop the CLI and drop its output.
                while self.running():
                    time.sleep(0.05)
                return
            try:
                line = lines.get(timeout=0.05)
            except queue.Empty:
                continue
            if not line:
                return
            if len(line) > MAX_LINE:
                raise ValueError
            try:
                event = json.loads(line)
            except ValueError:
                event = None
            if not isinstance(event, dict):
                # Not part of the native stream: keep it visible as a diagnostic.
                sys.stderr.buffer.write(line)
                sys.stderr.flush()
                continue
            try:
                updates = adapter.feed(event)
            except (KeyError, TypeError, AttributeError, ValueError):
                continue
            for update in updates:
                kind = update.pop("type")
                if kind == "assistant.delta":
                    size += len(update["text"])
                    if size > MAX_LINE:
                        raise ValueError
                if kind == "tool.started" and "repeat_count" in update:
                    count = update["repeat_count"]
                    if not self.tool_repetition or count > self.tool_repetition["count"]:
                        self.tool_repetition = {"tool": update["tool"], "count": count}
                    if count == REPEAT_THRESHOLD and self.output == "text":
                        print(f"h-agent run: same tool and input {count} times in a row, continuing",
                              file=sys.stderr, flush=True)
                self.emit(kind, **update)

    def finish(self, result, ctx=None):
        terminal = {"status": result["status"],
                    "duration_ms": int(1000 * (time.monotonic() - self.started))}
        terminal.update((k, v) for k, v in result.items() if k != "status" and v is not None)
        if self.tool_repetition:
            terminal["tool_repetition"] = self.tool_repetition
        for name in ("history_turns_included", "history_truncated", "history_bytes_included",
                     "rendered_prompt_bytes"):
            value = getattr(ctx, name, None)
            if value is not None:
                terminal[name] = value
        self.emit("run." + result["status"], **terminal)
        if self.output == "json":
            print(json.dumps({**self.base, **terminal}, separators=(",", ":")), flush=True)
        elif self.output == "text":
            if result["status"] == "completed":
                text = result["response"]
                sys.stdout.write(text if text.endswith("\n") else text + "\n")
                sys.stdout.flush()
            else:
                message = result["error"]["message"] if "error" in result else "Run cancelled."
                print("h-agent run: " + message, file=sys.stderr)
        if result["status"] == "completed":
            return 0
        if result["status"] == "cancelled":
            return 130
        return 127 if result["error"]["code"] == "missing_vendor" else 1


def run(argv):
    try:
        launcher, cli, native, prompt, opts = parse(argv)
        text = read_prompt(prompt)
        if opts["input-format"] == "text" and not text.strip():
            raise Usage("supply a nonblank prompt")
    except Usage as exc:
        print(f"h-agent run: {exc}", file=sys.stderr)
        return 2
    runner = Runner(cli, opts["output"])
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, runner.signal)
    with ExitStack() as stack:
        try:
            ctx = stack.enter_context(prepare_context(
                text, session=opts.get("session"), input_format=opts["input-format"],
                history_turns=opts.get("history-turns"), history_bytes=opts.get("history-bytes"),
                history_age=opts.get("history-age")))
            runner.phase = "run"
        except ValueError as exc:
            runner.phase = "done"
            print(f"h-agent run: {exc}", file=sys.stderr)
            return 2
        except Cancelled:
            runner.phase = "done"
            runner.emit("run.started")
            return runner.finish(cancelled())
        except OSError:
            runner.phase = "done"
            runner.emit("run.started")
            return runner.finish(failure("history_unavailable", "Could not read the session."))
        runner.emit("run.started")
        result = runner.invoke(launcher, native, ctx.prompt)
        runner.phase = "commit"
        if result["status"] == "completed" and runner.cancel.is_set():
            result = cancelled(result)
        elif result["status"] == "completed":
            # Once the commit starts, completion wins over a late cancel.
            try:
                ctx.commit(result["response"], runner.base["run_id"])
            except (OSError, ValueError):
                result = failure("storage_failed",
                                 "The response was generated but could not be stored.", result)
        return runner.finish(result, ctx)


SESSION_USAGE = """usage: h-agent session COMMAND

Saved conversations
  list [--json]           Show local session names
  fork SOURCE TARGET      Copy a conversation through a turn or the end
  forget [--] NAME        Delete a local transcript

Native sessions
  info CLI                Show the latest context use as JSON
  export CLI ID           Export user and assistant messages as JSON

Use h-agent session COMMAND --help for options.

Examples
  h-agent session fork lab draft --turn 2
  h-agent session info codex --cwd .
"""


def session_fork(argv):
    import argparse
    parser = argparse.ArgumentParser(
        prog="h-agent session fork", allow_abbrev=False,
        description="Copy a conversation through the selected turn or the end.")
    parser.add_argument("source", metavar="SOURCE")
    parser.add_argument("target", metavar="TARGET")
    point = parser.add_mutually_exclusive_group()
    point.add_argument("--turn", type=int, metavar="N", help="include the first N successful exchanges")
    point.add_argument("--run-id", metavar="ID", help="include exchanges through this saved run ID")
    args = parser.parse_args(argv)
    try:
        fork_session(args.source, args.target, turn=args.turn, run_id=args.run_id)
        return 0
    except ValueError as exc:
        parser.error(str(exc))
    except TurnNotFound:
        message = "no matching turn in the source session"
    except FileNotFoundError:
        message = "source session not found"
    except FileExistsError:
        message = "destination already exists"
    except BlockingIOError:
        message = "source or destination is busy"
    except OSError:
        message = "could not copy the transcript safely"
    print("session fork: " + message, file=sys.stderr)
    return 1


def session(argv):
    """Inspect native CLI usage or manage local h-agent run conversations."""
    if argv[:1] in (["info"], ["export"]):
        from h_agent_session_info import main
        return main(argv[1:], export=argv[0] == "export")
    if argv[:1] == ["fork"]:
        return session_fork(argv[1:])
    if argv in (["-h"], ["--help"], ["help"]):
        sys.stdout.write(SESSION_USAGE)
        return 0
    if argv in (["list", "--help"], ["list", "-h"]):
        print("usage: h-agent session list [--json]")
        return 0
    if argv in (["list"], ["list", "--json"]):
        try:
            names = list_sessions()
        except OSError:
            print("session: check the session storage permissions", file=sys.stderr)
            return 1
        if argv[1:]:
            print(json.dumps(names))
        else:
            for name in names:
                print(name)
        return 0
    # Only after -- may a name start with a dash, so no option deletes.
    if argv[:1] == ["forget"] and argv[1:2] in (["-h"], ["--help"]):
        print("usage: h-agent session forget [--] NAME")
        print("Use -- before names that start with a dash.")
        return 0
    if argv[1:2] == ["--"]:
        argv = argv[:1] + argv[2:]
    elif argv[1:2] and argv[1].startswith("-"):
        argv = []
    if len(argv) != 2 or argv[0] != "forget":
        sys.stderr.write(SESSION_USAGE)
        return 2
    name = argv[1]
    try:
        forget_session(name)
        return 0
    except ValueError:
        print("session: invalid session name", file=sys.stderr)
    except FileNotFoundError:
        print(f"session: no local session '{name}'", file=sys.stderr)
    except BlockingIOError:
        print(f"session: '{name}' is in use by a running h-agent run", file=sys.stderr)
    except OSError:
        print("session: check the session storage permissions", file=sys.stderr)
    return 1


if __name__ == "__main__":
    try:
        if sys.argv[1:2] == ["session"]:
            sys.exit(session(sys.argv[2:]))
        sys.exit(run(sys.argv[1:]))
    except BrokenPipeError:
        sys.stdout = None
        sys.exit(1)
