# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Process-local run queue and bounded event log for serve."""

import hashlib
import json
import threading
import uuid
from collections import deque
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
    def __init__(self, owner, key, digest, provider):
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
        self.append({"run_id": self.id, "sequence": self.sequence + 1,
                     "type": "run." + status, "status": status, "provider": self.provider})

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
    def __init__(self, cwd):
        self.cwd = cwd
        self.changed = threading.Condition()
        self.runs = {}
        self.pending = {}
        self.busy = set()
        self.pool = ThreadPoolExecutor(WORKERS)
        self.closed = False

    def submit(self, owner, scope, key, params):
        digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).digest()
        # Do not hold the event lock across a Redis call. Recheck retries
        # under the lock after readiness to make admission atomic.
        for ready in (False, True):
            with self.changed:
                if self.closed:
                    raise Problem(503, "unavailable")
                if key:
                    for run in self.runs.values():
                        if run.owner == owner and run.key == key:
                            if run.digest != digest:
                                raise Problem(409, "key_conflict")
                            return run.snapshot()
                if len(self.pending) + len(self.busy) >= MAX_ACTIVE:
                    raise Problem(429, "busy")
                if ready:
                    if len(self.runs) >= MAX_RUNS:
                        oldest = next(k for k, r in self.runs.items() if r.result)
                        del self.runs[oldest]
                    run = Run(owner, key, digest, params["provider"])
                    self.runs[run.id] = run
                    self.pending[run.id] = (scope, params)
                    self._dispatch()
                    return run.snapshot()
            try:
                from .worker import check_ready
                check_ready()
            except Exception:
                raise Problem(503, "unavailable") from None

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
        for rid, (scope, params) in list(self.pending.items()):
            if len(self.busy) >= WORKERS:
                break
            chat = (scope, params["chat_id"])
            if chat not in self.busy:
                self.busy.add(chat)
                del self.pending[rid]
                run = self.runs[rid]
                run.status = "running"
                self.pool.submit(self._work, run, chat, params)

    def _work(self, run, chat, params):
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
                execute(run_id=run.id, scope=chat[0], **params,
                        cwd=self.cwd, emit=emit, cancel=run.cancel)
        except Exception:
            pass  # Never publish exception text or subprocess diagnostics.
        finally:
            with self.changed:
                if not run.result:
                    run.finish("failed")
                self._trim(run)
                self.busy.remove(chat)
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
