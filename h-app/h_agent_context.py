# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Quoted conversation history and private, single-host headless sessions."""

from collections import deque
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import time

from h_agent_messages import prompt_text


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate JSON field")
    return result


def _text(value):
    if not isinstance(value, str) or "\0" in value:
        raise ValueError("expected text without NUL")
    value.encode("utf-8")
    return value


def _timestamp(value):
    if not isinstance(value, str) or not re.fullmatch(
            r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?Z", value):
        raise ValueError("expected UTC completed_at such as 2026-12-16T10:00:00Z")
    fmt = "%Y-%m-%dT%H:%M:%S" + (".%f" if "." in value else "") + "Z"
    try:
        return datetime.strptime(value, fmt).replace(tzinfo=timezone.utc).timestamp()
    except ValueError:
        raise ValueError("invalid completed_at date") from None


def _external(raw, require_time):
    obj = json.loads(raw, object_pairs_hook=_unique)
    if not isinstance(obj, dict) or obj.keys() - {"prompt", "messages", "history"}:
        raise ValueError("expected prompt or messages and optional history")
    prompt = _text(prompt_text(obj))
    messages = obj.get("history", [])
    if not isinstance(messages, list) or len(messages) % 2:
        raise ValueError("history requires complete user/assistant pairs")
    pairs = []
    for i in range(0, len(messages), 2):
        user, assistant = messages[i:i + 2]
        if (not isinstance(user, dict) or user.keys() != {"role", "content"}
                or user["role"] != "user" or not isinstance(assistant, dict)
                or assistant.keys() - {"role", "content", "completed_at"}
                or assistant.get("role") != "assistant"):
            raise ValueError("expected user then assistant messages")
        completed = None
        if require_time or "completed_at" in assistant:
            completed = _timestamp(assistant.get("completed_at"))
        pairs.append((_text(user["content"]), _text(assistant.get("content")), completed))
    return prompt, pairs


def _quote(role, content):
    quoted = re.sub(r"\r\n|[\n\r\v\f\x1c-\x1e\x85\u2028\u2029]", "\n> ", content)
    return f"[{role}] {quoted}\n"


def _render(pairs, prompt, turns, budget, age):
    header = "Prior conversation (quoted history)\n"
    current = "\nCurrent user message\n"
    remaining = budget - len(header + current) if budget is not None else None
    cutoff = time.time() - age if age else None
    blocks = []
    for user, assistant, completed in reversed(pairs):
        if len(blocks) == turns or age == 0:
            break
        if cutoff is not None and completed < cutoff:
            continue
        block = _quote("user", user) + _quote("assistant", assistant)
        if remaining is not None:
            remaining -= len(block.encode("utf-8"))
            if remaining < 0:
                break
        blocks.append(block)
    prefix = header + "".join(reversed(blocks)) + current if blocks else ""
    return prefix + prompt, len(blocks), len(prefix.encode("utf-8"))


def _validate_name(name):
    if (not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]{0,199}", name)
            or ".." in name):
        raise ValueError("invalid session name")


@contextmanager
def _directory(create=False, *, home=None, scope=None):
    parts = [".h-agent", "sessions"]
    if scope is not None:
        _validate_name(scope)
        parts.extend([".served", scope])
    fd = os.open(home or Path.home(), os.O_DIRECTORY | os.O_RDONLY)
    try:
        for part in parts:
            if create:
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            child = os.open(part, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY, dir_fd=fd)
            os.close(fd)
            fd = child
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or info.st_mode & (0o022 if part == ".h-agent" else 0o077):
                raise PermissionError("unsafe session directory")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def _locked(name, *, blocking=True, create=None, home=None, scope=None):
    _validate_name(name)
    if create is None:
        create = blocking
    with _directory(create, home=home, scope=scope) as fd:
        # A separate inode keeps the lock stable across replacement and deletion.
        lock_path = "." + name + ".lock"
        if not create:
            # Do not leave a new lock for a name that has never been used.
            for path in (lock_path, name + ".jsonl", "." + name + ".jsonl.pending"):
                with suppress(FileNotFoundError):
                    _check_file(os.stat(path, dir_fd=fd, follow_symlinks=False))
                    break
            else:
                raise FileNotFoundError("session not found")
        with _file(fd, lock_path, os.O_RDWR | os.O_CREAT) as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB))
            yield fd


def _check_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise PermissionError("unsafe session file")


@contextmanager
def _file(directory, path, flags=os.O_RDONLY):
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory)
    try:
        _check_file(os.fstat(fd))
        yield fd
    finally:
        os.close(fd)


def list_sessions(*, home=None, scope=None):
    names = []
    with suppress(FileNotFoundError), _directory(home=home, scope=scope) as fd:
        for path in os.listdir(fd):
            if not path.endswith(".jsonl"):
                continue
            name = path[:-6]
            with suppress(ValueError, FileNotFoundError, PermissionError):
                _validate_name(name)
                _check_file(os.stat(path, dir_fd=fd, follow_symlinks=False))
                names.append(name)
    return sorted(names)


def _clear_enrollment(directory, path):
    """Invalidate an opt-in dataset approval before changing a session's lifetime."""
    marker = "." + path[:-len(".jsonl")] + ".enrollment"
    try:
        info = os.stat(marker, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return
    _check_file(info)
    os.unlink(marker, dir_fd=directory)
    os.fsync(directory)


def forget_session(name, *, home=None, scope=None):
    with _locked(name, blocking=False, home=home, scope=scope) as fd:
        path = name + ".jsonl"
        # A writer killed before rename may have left another copy.
        pending = "." + path + ".pending"
        with suppress(FileNotFoundError):
            _check_file(os.stat(pending, dir_fd=fd, follow_symlinks=False))
            os.unlink(pending, dir_fd=fd)
        _check_file(os.stat(path, dir_fd=fd, follow_symlinks=False))
        _clear_enrollment(fd, path)
        os.unlink(path, dir_fd=fd)
        os.fsync(fd)


class InvalidSessionData(OSError):
    """The stored transcript failed validation, distinct from a failed read."""


def _rows(directory, path, ids, *, max_bytes=None):
    try:
        with _file(directory, path) as fd, os.fdopen(fd, "rb", closefd=False) as src:
            if max_bytes is not None and os.fstat(fd).st_size > max_bytes:
                raise InvalidSessionData("session too large")
            for line in src:
                if not line.endswith(b"\n"):
                    raise ValueError("incomplete session record")
                row = json.loads(line.decode(), object_pairs_hook=_unique)
                if not isinstance(row, dict) or row.keys() != {
                        "run_id", "prompt", "response", "completed_at"}:
                    raise ValueError("invalid session record")
                run_id = _text(row["run_id"])
                if not run_id or run_id in ids:
                    raise ValueError("invalid or duplicate session run_id")
                ids.add(run_id)
                _text(row["prompt"])
                _text(row["response"])
                yield row, _timestamp(row["completed_at"]), line
    except (ValueError, RecursionError):
        raise InvalidSessionData("invalid session data") from None


def _read(directory, path, turns, age):
    pairs, ids = deque(maxlen=turns), set()
    cutoff = time.time() - age if age else None
    with suppress(FileNotFoundError):
        for row, completed, _ in _rows(directory, path, ids):
            if cutoff is None or completed >= cutoff:
                pairs.append((row["prompt"], row["response"], completed))
    return pairs, ids


class ServedSessions:
    """Only the startup name shares its ordinary CLI transcript."""

    def __init__(self, home, agent):
        _validate_name(agent)
        self.home = home
        self.agent = agent

    def scope(self, name):
        _validate_name(name)
        return None if name == self.agent else self.agent

    def names(self):
        names = set(list_sessions(home=self.home, scope=self.agent))
        names.discard(self.agent)
        with suppress(FileNotFoundError), _directory(home=self.home) as fd:
            info = os.stat(self.agent + ".jsonl", dir_fd=fd, follow_symlinks=False)
            with suppress(PermissionError):
                _check_file(info)
                names.add(self.agent)
        return sorted(names)

    def lock(self, name, create=False):
        return _locked(name, home=self.home, scope=self.scope(name), blocking=False, create=create)

    def forget(self, name):
        forget_session(name, home=self.home, scope=self.scope(name))

    def history(self, name, limit, before):
        # A cursor binds to the conversation and the rows preceding the page.
        # Appending later turns leaves it valid.
        digest = hashlib.sha256(f"{self.agent}\0{name}\0".encode())
        window = deque()
        size = 0
        more = found = False
        with self.lock(name) as directory:
            for row, _, _ in _rows(directory, name + ".jsonl", set()):
                digest.update(row["run_id"].encode() + b"\0")
                cursor = digest.hexdigest()
                if cursor == before:
                    found = True
                    break
                length = len(json.dumps(row, ensure_ascii=False, separators=(",", ":")).encode())
                window.append((cursor, row, length))
                size += length
                while len(window) > 1 and (len(window) > limit or size > 256 * 1024):
                    size -= window.popleft()[2]
                    more = True
        if before is not None and not found:
            raise ValueError("invalid cursor")
        if size > 4 * 1024 * 1024:
            raise OverflowError("exchange too large")
        return {"conversation_id": name, "exchanges": [row for _, row, _ in window],
                "has_more": more, "next_cursor": window[0][0] if more else None}

    def transfer(self, source, target, *, copy, turn=None, run_id=None):
        _transfer(source, target, copy=copy, turn=turn, run_id=run_id, home=self.home,
                  source_scope=self.scope(source), target_scope=self.scope(target))


class TurnNotFound(LookupError):
    """No committed exchange matches the requested fork point."""


def fork_session(source, target, *, turn=None, run_id=None):
    """Fork local run sessions. Served conversations use their own scope."""
    _transfer(source, target, copy=True, turn=turn, run_id=run_id)


def _transfer(source, target, *, copy, turn, run_id, home=None, source_scope=None, target_scope=None):
    _validate_name(source)
    _validate_name(target)
    if turn is not None:
        if not copy or run_id is not None or type(turn) is not int or turn < 1:
            raise ValueError("expected one positive turn number")
    if run_id is not None:
        if not copy or not isinstance(run_id, str) or not re.fullmatch("[0-9a-f]{32}", run_id):
            raise ValueError("expected a 32-character lowercase hexadecimal run ID")
    old, new = source + ".jsonl", target + ".jsonl"
    with _locked(source, home=home, scope=source_scope, blocking=False) as src:
        # Check the source before creating a destination lock or directory.
        _check_file(os.stat(old, dir_fd=src, follow_symlinks=False))
        if source == target:
            raise FileExistsError
        with _locked(target, home=home, scope=target_scope, blocking=False, create=True) as dst:
            try:
                info = os.stat(new, dir_fd=dst, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                _check_file(info)
                raise FileExistsError
            if copy:
                _copy_transcript(src, old, dst, new, turn, run_id)
            else:
                _clear_enrollment(dst, new)
                _clear_enrollment(src, old)
                os.rename(old, new, src_dir_fd=src, dst_dir_fd=dst)
                os.fsync(src)
            os.fsync(dst)


def _copy_transcript(src, old, dst, new, turn, run_id):
    # Publish only complete, validated rows. Keep original IDs and timestamps.
    scratch = "." + new + ".pending"
    with _file(dst, scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL) as target:
        try:
            with os.fdopen(target, "wb", closefd=False) as out:
                for index, (row, _, raw) in enumerate(_rows(src, old, set()), 1):
                    out.write(raw)
                    if index == turn or row["run_id"] == run_id:
                        break
                else:
                    if turn is not None or run_id is not None:
                        raise TurnNotFound
                out.flush()
                os.fsync(target)
            _clear_enrollment(dst, new)
            os.replace(scratch, new, src_dir_fd=dst, dst_dir_fd=dst)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(scratch, dir_fd=dst)


def _row_bytes(row):
    return (json.dumps(row, ensure_ascii=False) + "\n").encode()


def _append(directory, path, row):
    # Copy under lock so failure before the rename leaves the original intact.
    scratch = "." + path + ".pending"
    with suppress(FileNotFoundError):
        os.unlink(scratch, dir_fd=directory)
    try:
        with _file(directory, scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL) as target:
            with os.fdopen(target, "wb", closefd=False) as out:
                try:
                    with _file(directory, path) as old, os.fdopen(old, "rb", closefd=False) as src:
                        shutil.copyfileobj(src, out)
                except FileNotFoundError:
                    _clear_enrollment(directory, path)
                out.write(_row_bytes(row))
                out.flush()
                os.fsync(target)
        os.replace(scratch, path, src_dir_fd=directory, dst_dir_fd=directory)
        os.fsync(directory)
    finally:
        with suppress(FileNotFoundError):
            os.unlink(scratch, dir_fd=directory)


def _limit(value, units, label):
    if value is None:
        return None
    match = re.fullmatch(r"([0-9]+)([a-zA-Z]*)", str(value))
    if not match or len(match[1]) > 18 or match[2].lower() not in units:
        raise ValueError(f"invalid --history-{label}")
    return int(match[1]) * units[match[2].lower()]


class Context:
    def __init__(self, original, pairs, limits, directory=None, path=None, ids=None):
        self.prompt, self.history_turns_included, self.history_bytes_included = _render(
            pairs, original, *limits)
        self.rendered_prompt_bytes = self.history_bytes_included + len(original.encode("utf-8"))
        total = len(pairs) if ids is None else len(ids)
        self.history_truncated = self.history_turns_included < total
        self._original = original
        self._directory = directory
        self._path = path
        self._ids = ids
        self._committed = False

    def commit(self, final_text, run_id):
        if self._directory is None or self._committed or run_id in self._ids:
            return
        if not _text(run_id).strip() or not _text(final_text).strip():
            raise OSError("session commit requires run_id and final response")
        row = dict(run_id=run_id, prompt=self._original, response=final_text,
                   completed_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        _append(self._directory, self._path, row)
        self._committed = True


@contextmanager
def prepare_context(prompt, *, session=None, input_format="text", history_turns=None,
                    history_bytes=None, history_age=None):
    """Hold the selected session lock through the caller's successful commit."""
    turns = _limit(history_turns, {"": 1}, "turns")
    budget = _limit(history_bytes, {"": 1, "b": 1, "k": 1024, "kb": 1024,
                                   "kib": 1024, "m": 1048576, "mb": 1048576,
                                   "mib": 1048576}, "bytes")
    age = 0 if history_age in (0, "0") else _limit(
        history_age, {"s": 1, "m": 60, "h": 3600, "d": 86400}, "age")
    limits = turns, budget, age
    if input_format == "json":
        if session is not None:
            raise ValueError("cannot combine --session and JSON input")
        try:
            original, pairs = _external(prompt, bool(age))
        except (RecursionError, UnicodeError, json.JSONDecodeError):
            raise ValueError("invalid JSON input") from None
        yield Context(original, pairs, limits)
    elif input_format != "text":
        raise ValueError("expected text or json input")
    elif session is None:
        ctx = Context(_text(prompt), [], limits)
        ctx.history_turns_included = ctx.history_truncated = None
        yield ctx
    else:
        # Only the service sets the internal namespace. Consume it before
        # invoking a vendor so nested CLI launches keep their normal store.
        with _locked(session, scope=os.environ.pop("_H_AGENT_SESSION_SCOPE", None)) as directory:
            path = session + ".jsonl"
            turns = 3 if turns is None else turns
            pairs, ids = _read(directory, path, turns, age)
            limits = turns, 30720 if budget is None else budget, 0 if age == 0 else None
            yield Context(_text(prompt), pairs, limits, directory, path, ids)
