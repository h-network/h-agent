# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""One native CLI process per run. Adapters only see complete JSON records."""

import importlib
import json
import math
import os
from pathlib import Path
import selectors
import signal
import subprocess
import time
import uuid

PROVIDERS = ("claude", "codex", "agy", "grok")
COMMON_EFFORTS = {"", "low", "medium", "high", "xhigh", "max"}
EFFORTS = {
    "claude": COMMON_EFFORTS,
    "codex": COMMON_EFFORTS | {"none", "minimal", "ultra"},
    "agy": COMMON_EFFORTS | {"none"},
    "grok": COMMON_EFFORTS | {"none", "minimal"},
}
LAUNCHER = Path(__file__).resolve().parents[1] / "h-agent"
MAX_RECORD = 8 * 1024 * 1024
METADATA = ("model", "vendor_session_id", "usage", "usage_is_incomplete")
PROGRESS = {"assistant.delta", "assistant.message", "tool.started", "tool.completed"}


def failure(code, message, result=None, exit_code=None):
    """Discard draft answers on failure while retaining terminal accounting."""
    fields = {k: v for k, v in (result or {}).items() if k in METADATA}
    error = {"code": code, "message": message}
    if exit_code is not None:
        error["exit_code"] = exit_code
    return {**fields, "status": "failed", "error": error}


def cancelled(result=None):
    return {"status": "cancelled", **{k: v for k, v in (result or {}).items() if k in METADATA}}


class Run:
    """Hold the terminal event until both the process and any storage finish."""

    def __init__(self, provider, emit, *, run_id=None, agent_name=None, requested_model=None):
        self.emit = emit
        self.started = time.monotonic()
        self.sequence = 0
        self.base = {"run_id": run_id or uuid.uuid4().hex, "provider": provider}
        if agent_name:
            self.base["agent_name"] = agent_name
        if requested_model:
            self.base["requested_model"] = requested_model

    def send(self, kind, **fields):
        self.sequence += 1
        event = {**self.base, "sequence": self.sequence, "type": kind, **fields}
        self.emit(event)
        return event

    def finish(self, result):
        return self.send("run." + result["status"],
                         duration_ms=int(1000 * (time.monotonic() - self.started)), **result)


def _stop(process):
    # The wrapper execs the vendor. Tool subprocesses may still hold stdout
    # after their parent exits, so target the entire isolated process group.
    try:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


class OutputError(Exception):
    pass


def _records(process, stdin, cancel):
    """Multiplex pipe input and output, including prompts larger than a pipe."""
    pending = memoryview((stdin or "").encode("utf-8"))
    buffer = bytearray()
    with selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        if pending:
            selector.register(process.stdin, selectors.EVENT_WRITE)
        else:
            process.stdin.close()
        while selector.get_map() or process.poll() is None:
            if cancel.is_set():
                return
            for key, _ in selector.select(0.1):
                if key.fileobj is process.stdin:
                    try:
                        # A select-ready pipe accepts at least PIPE_BUF bytes.
                        count = os.write(key.fd, pending[:4096])
                        pending = pending[count:]
                    except BrokenPipeError:
                        pending = b""
                    if not pending:
                        selector.unregister(process.stdin)
                        process.stdin.close()
                    continue
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    selector.unregister(process.stdout)
                    if buffer.strip():
                        yield bytes(buffer)
                    continue
                lines = chunk.split(b"\n")
                for line in lines[:-1]:
                    buffer.extend(line)
                    if len(buffer) > MAX_RECORD:
                        raise OutputError
                    if buffer.strip():
                        yield bytes(buffer)
                    buffer.clear()
                buffer.extend(lines[-1])
                if len(buffer) > MAX_RECORD:
                    raise OutputError


def _invalid_number(_):
    raise ValueError("non-finite number")


def _finite_float(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("out of range")
    return number


def _consume(process, stdin, adapter, run, cancel):
    output_size = 0
    for line in _records(process, stdin, cancel):
        try:
            event = json.loads(line.decode("utf-8"), parse_constant=_invalid_number,
                               parse_float=_finite_float)
            if not isinstance(event, dict):
                raise ValueError
            updates = adapter.feed(event)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise OutputError from exc
        for update in updates:
            kind = update.get("type")
            if kind not in PROGRESS:
                continue
            keys = ("text",) if kind.startswith("assistant.") else ("tool", "call_id")
            fields = {k: update[k] for k in keys if isinstance(update.get(k), str)}
            if kind == "assistant.delta":
                output_size += len(fields.get("text", "").encode("utf-8"))
                if output_size > MAX_RECORD:
                    raise OutputError
            run.send(kind, **fields)


def invoke(run, prompt, *, env, cwd, cancel):
    """Return one validated result. The caller publishes it via Run.finish."""
    provider = run.base["provider"]
    if cancel.is_set():
        return cancelled()
    if provider not in PROVIDERS or not prompt.strip() or "\0" in prompt:
        return failure("invalid_request", "Select a supported CLI and supply a text prompt.")
    if env.get("AGENT_PROVIDER_URL"):
        if provider == "agy":
            return failure("invalid_request", "Local inference supports claude, codex and grok.")
        if not env.get("AGENT_PROVIDER_MODEL"):
            return failure("invalid_configuration", "Set AGENT_PROVIDER_MODEL for local inference.")
        if env.get("AGENT_MODEL"):
            return failure("invalid_request", "The local model is selected by AGENT_PROVIDER_MODEL.")
    module = importlib.import_module("." + provider, __package__)
    adapter = module.Adapter()
    args, stdin = module.command(prompt)
    # One-shot requests never inherit an interactive continue directive.
    child_env = dict(env, AGENT_RESUME="0")
    try:
        process = subprocess.Popen(
            [str(LAUNCHER), provider, *args], env=child_env, cwd=cwd,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            # The service never forwards native diagnostics to a client.
            stderr=subprocess.DEVNULL if env.get("H_AGENT_SERVICE_RUN") else None,
            start_new_session=True, bufsize=0,
        )
    except (OSError, ValueError):
        return failure("launch_failed", "Unable to start the CLI.")
    with process:
        try:
            _consume(process, stdin, adapter, run, cancel)
        except (OutputError, UnicodeError):
            _stop(process)
            return failure("invalid_vendor_output", "Invalid or oversized vendor output.", adapter.result)
        except BaseException:
            _stop(process)
            raise
        if cancel.is_set():
            _stop(process)
            return cancelled(adapter.result)
        code = process.wait()
    result = adapter.result
    if result and result["status"] in ("failed", "cancelled"):
        if code and "error" in result:
            result["error"]["exit_code"] = code
        return result
    if code == 127:
        return failure("missing_vendor", f"Install {provider} and check PATH.", result, code)
    if code:
        return failure("vendor_failed", "The CLI exited unsuccessfully.", result, code)
    if not result or not isinstance(result.get("response"), str):
        return failure("invalid_vendor_output", "The CLI exited without a completed result.", result)
    return result
