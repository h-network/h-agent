# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Bounded recall and atomic exchange writes for the h-sessions hot tier."""

from contextlib import contextmanager, suppress
import hashlib
import json
import os
import threading
import time


def history_prompt(turns, prompt, messages=6, budget=30 * 1024):
    """Quote complete messages, including multiline text, newest first to fit."""
    heading = "Prior conversation (quoted history)\n"
    end = "\nCurrent user message\n"
    left = budget - len((heading + end).encode())
    selected = []
    for turn in reversed(turns):
        if len(selected) >= messages:
            break
        role = turn["role"]
        if role not in ("assistant", "user"):
            raise ValueError("Unexpected conversation role")
        content = turn["content"].replace("\r\n", "\n").replace("\r", "\n")
        line = f"[{role}] " + content.replace("\n", "\n> ") + "\n"
        left -= len(line.encode("utf-8"))
        if left < 0:
            break
        selected.append(line)
    prefix = heading + "".join(reversed(selected)) + end if selected else ""
    return prefix + prompt, len(selected) < len(turns)


def limits():
    messages = int(os.environ.get("H_AGENT_HISTORY_MESSAGES", "6"))
    budget = int(os.environ.get("H_AGENT_HISTORY_BYTES", str(30 * 1024)))
    if not 0 <= messages <= 128 or not 0 <= budget <= 1024 * 1024:
        raise ValueError("Invalid history budget")
    return messages, budget


def connection():
    import redis

    # No implicit localhost or inherited Redis database. Only the operator's
    # explicit service URL may select the h-sessions instance.
    return redis.Redis.from_url(os.environ["H_AGENT_REDIS_URL"], decode_responses=True,
                                socket_timeout=3, socket_connect_timeout=3)


def check_ready():
    try:
        import h_sessions  # noqa: F401
        limits()
        with connection() as client:
            info = client.execute_command("COMMAND", "INFO", "JSON.MSET", "FT.SEARCH")
            if len(info) != 2 or not all(info.values()):
                raise RuntimeError
    except Exception:
        raise RuntimeError("h-sessions requires Redis with JSON and Search") from None


# SessionStore.write_turn writes one role at a time. JSON.MSET commits both
# documents as a unit. Check the lease in the same Redis script as the write
# so a worker that lost ownership cannot commit over a newer conversation.
_COMMIT = """
if redis.call('EXISTS', KEYS[2]) == 1 then return 0 end
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return -1 end
if redis.call('EXISTS', KEYS[3], KEYS[4]) > 0 then return -2 end
redis.call('JSON.MSET', KEYS[3], '$', ARGV[3], KEYS[4], '$', ARGV[4])
redis.call('EXPIRE', KEYS[3], ARGV[2])
redis.call('EXPIRE', KEYS[4], ARGV[2])
redis.call('SET', KEYS[2], '1', 'EX', ARGV[2])
return 1
"""

_MONITOR = """
if redis.call('EXISTS', KEYS[2]) == 0 then
    redis.call('XADD', KEYS[1], 'MAXLEN', '~', 10000, '*', 'record', ARGV[1])
    redis.call('SET', KEYS[2], '1', 'EX', ARGV[2])
end
return 1
"""


class Conversation:
    def __init__(self, client, scope, chat_id, run_id):
        from h_bus import Vab
        from h_sessions import SessionStore

        # Hash the exact authorized scope, without case folding or punctuation
        # substitutions that could merge two different callers' histories.
        segment = hashlib.sha256(scope.encode()).hexdigest()[:48]
        self.vab = Vab("h-agent", segment)
        self.store = SessionStore(self.vab, os.environ["H_AGENT_REDIS_URL"])
        self.store.r = self.client = client
        self.store._ensure_indexes()
        self.chat_id = chat_id
        self.prefix = f"{self.vab.prefix()}:h-agent"
        chat = f"{self.prefix}:chat:{chat_id}"
        self.marker = f"{chat}:commit:{run_id}"
        self.lock = client.lock(f"{chat}:lease", timeout=30, thread_local=False)
        self.lost = threading.Event()

    @contextmanager
    def lease(self, cancel):
        """Serialize this chat across processes, allowing unrelated chats to run."""
        while not cancel.is_set():
            if self.lock.acquire(blocking=False):
                break
            cancel.wait(0.1)
        else:
            yield False
            return
        stop = threading.Event()

        def renew():
            while not stop.wait(8):
                try:
                    self.lock.reacquire()
                except Exception:
                    self.lost.set()
                    cancel.set()
                    return

        thread = threading.Thread(target=renew, daemon=True)
        thread.start()
        try:
            yield True
        finally:
            stop.set()
            thread.join()
            with suppress(Exception):
                self.lock.release()  # Redis also expires a lost lease.

    def recall(self, prompt):
        messages, budget = limits()
        turns = self.store.recent_for_chat(self.chat_id, limit=messages + 1)
        self.last = int(turns[-1]["__key"].rsplit(":", 1)[1]) if turns else 0
        return history_prompt(turns, prompt, messages, budget)

    def commit(self, prompt, answer):
        from h_sessions import HOT_TTL_SEC, _hot_key

        seconds, micros = self.client.time()
        timestamp = max(seconds * 1_000_000 + micros, self.last + 1)
        keys = [self.lock.name, self.marker]
        args = [self.lock.local.token, HOT_TTL_SEC]
        for offset, (role, content) in enumerate((("user", prompt), ("assistant", answer))):
            stamp = timestamp + offset
            keys.append(_hot_key(self.vab, self.chat_id, stamp))
            args.append(json.dumps(dict(chat_id=str(self.chat_id), role=role,
                                        content=content, ts=stamp / 1_000_000)))
        # Retrying the same commit also covers a lost reply after a successful
        # write. Never repeat the vendor call as part of storage recovery.
        for delay in (0, 0.1, 0.4):
            if delay:
                time.sleep(delay)
            try:
                code = self.client.eval(_COMMIT, len(keys), *keys, *args)
            except Exception:
                if delay == 0.4:
                    raise
            else:
                if code < 0:
                    raise RuntimeError("Chat commit lost ownership or timestamp")
                return

    def monitor(self, event):
        from h_sessions import HOT_TTL_SEC

        fields = ("run_id", "agent_name", "provider", "model", "requested_model",
                  "status", "duration_ms", "usage", "usage_is_incomplete")
        record = {key: event[key] for key in fields if key in event}
        self.client.eval(_MONITOR, 2, self.prefix + ":completions",
                         self.prefix + ":reported:" + event["run_id"],
                         json.dumps(record, allow_nan=False), HOT_TTL_SEC)
