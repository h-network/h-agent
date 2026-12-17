# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Process-local run queue and bounded event log for serve."""

import hashlib
import json
import threading
import uuid
from collections import deque
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor

WORKERS = 4
MAX_ACTIVE = 32
MAX_RUNS = 128
MAX_EVENTS = 512
MAX_RETAINED = 64 * 2 ** 20
MAX_BYTES = 2 ** 20
TERMINALS = {"run.completed", "run.cancelled", "run.failed"}


class Problem(Exception):
    def __init__(self, status, code):
        self.status = status
        self.code = code


class Run:
    def __init__(self, owner, key, digest, provider, chat):
        self.chat = chat
        self.id = uuid.uuid4().hex
        self.owner = owner
        self.key = key
        self.digest = digest
        self.provider = provider
        self.status = "queued"
        self.cancel = threading.Event()
        self.events = deque()
        self.size = self.sequence = self.result_size = 0
        self.result = None

    def snapshot(self):
        data = {"run_id": self.id, "status": self.status}
        if self.result:
            data["result"] = self.result
        return data

    def finish(self, status):
        event = {"run_id": self.id, "sequence": self.sequence + 1,
                 "type": "run." + status, "status": status, "provider": self.provider}
        if status == "failed":
            event["error"] = {"code": "internal_error", "message": "The worker did not return a result."}
        self.append(event)

    def append(self, event):
        if self.result:
            return
        if event["run_id"] != self.id or event["sequence"] != self.sequence + 1:
            raise ValueError
        data = json.dumps(event, allow_nan=False, separators=(",", ":")).encode()
        self.sequence += 1
        self.events.append(data)
        self.size += len(data)
        while len(self.events) > MAX_EVENTS or self.size > MAX_BYTES:
            self.size -= len(self.events.popleft())
        if event["type"] in TERMINALS:
            self.status = event["type"][4:]
            self.result = event
            self.result_size = len(data)

    def check_cursor(self, cursor):
        if cursor < self.sequence - len(self.events):
            raise Problem(410, "replay_gap")
        if cursor > self.sequence:
            raise Problem(400, "invalid_cursor")


class Jobs:
    def __init__(self, cwd, policy):
        self.policy = policy
        self.deleting = set()
        self.cwd = cwd
        self.changed = threading.Condition()
        self.runs = {}
        self.pending = {}
        self.busy = set()
        self.pool = ThreadPoolExecutor(WORKERS)
        self.closed = False

    @contextmanager
    def deleting_session(self, scope, name):
        # Exclude submissions for this conversation without holding the
        # shared event lock over filesystem operations.
        chat = (scope, name)
        with self.changed:
            if chat in self.deleting or any(r.chat == chat and not r.result for r in self.runs.values()):
                raise Problem(409, "session_busy")
            self.deleting.add(chat)
        try:
            yield
        finally:
            with self.changed:
                self.deleting.remove(chat)

    def submit(self, owner, scope, key, params, *, legacy=False):
        self.policy.authorize(scope, params, legacy=legacy)
        chat = (scope, params["conversation_id"])
        digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).digest()
        with self.changed:
            if self.closed:
                raise Problem(503, "unavailable")
            if key:
                for run in self.runs.values():
                    if run.owner == owner and run.key == key:
                        if run.digest != digest:
                            raise Problem(409, "key_conflict")
                        return run.snapshot()
            if chat in self.deleting:
                raise Problem(409, "session_busy")
            if len(self.pending) + len(self.busy) >= MAX_ACTIVE:
                raise Problem(429, "busy")
            if len(self.runs) >= MAX_RUNS:
                oldest = next(k for k, r in self.runs.items() if r.result)
                del self.runs[oldest]
            run = Run(owner, key, digest, params["provider"], chat)
            self.runs[run.id] = run
            self.pending[run.id] = params
            self._dispatch()
            return run.snapshot()

    def _trim(self, latest):
        # Keep the latest terminal accessible even when it alone exceeds
        # the replay budget. In-flight records are never evicted.
        total = sum(r.size + r.result_size for r in self.runs.values())
        for rid, run in list(self.runs.items()):
            if total <= MAX_RETAINED:
                break
            if run.result and run is not latest:
                total -= run.size + run.result_size
                del self.runs[rid]

    def _dispatch(self):
        # Keep same-chat waiters out of the pool so unrelated chats can run.
        for rid, params in list(self.pending.items()):
            if len(self.busy) >= WORKERS:
                break
            run = self.runs[rid]
            if run.chat not in self.busy:
                self.busy.add(run.chat)
                del self.pending[rid]
                run.status = "running"
                self.pool.submit(self._work, run, params)

    def _work(self, run, params):
        def emit(event):
            with self.changed:
                run.append(event)
                self.changed.notify_all()

        try:
            from .worker import execute
            if run.cancel.is_set():
                with self.changed:
                    run.finish("cancelled")
            else:
                execute(run_id=run.id, scope=run.chat[0], policy=self.policy, **params,
                        cwd=self.cwd, emit=emit, cancel=run.cancel)
        except Exception:
            pass  # Never publish exception text or subprocess diagnostics.
        finally:
            with self.changed:
                if not run.result:
                    run.finish("failed")
                self._trim(run)
                self.busy.remove(run.chat)
                self._dispatch()
                self.changed.notify_all()

    def cancel(self, run):
        with self.changed:
            if not run.result:
                run.cancel.set()
                if self.pending.pop(run.id, None):
                    run.finish("cancelled")
                    self._trim(run)
                    self.changed.notify_all()
                else:
                    run.status = "cancelling"
            return run.snapshot()

    def close(self):
        with self.changed:
            self.closed = True
            for run in list(self.runs.values()):
                self.cancel(run)
        self.pool.shutdown()
