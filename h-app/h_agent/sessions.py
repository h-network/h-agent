# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Private, single-host JSON Lines transcripts. Each line is a committed pair."""

import base64
from collections import deque
from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
from urllib.parse import quote, unquote

from .history import Exchange, text, timestamp, unique

DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
DEFAULT_PAGE_BYTES = 262_144
MAX_PAGE_BYTES = 1_048_576
MAX_EXCHANGE_BYTES = 4_194_304
MAX_STORED_ROW_BYTES = 9_437_184
MAX_CURSOR_CHARS = 512


class InvalidCursorError(ValueError):
    """Raised when a history pagination cursor is malformed or stale."""

    def __init__(self, message="invalid cursor", *, stale=False):
        super().__init__(message)
        self.stale = stale


class ExchangeTooLargeError(Exception):
    """Raised when a single committed exchange exceeds the 4 MiB page row limit."""


class HistoryUnavailableError(OSError):
    """Raised when stored history is unreadable, corrupt, or exceeds storage limits."""


def filename(name):
    if (not isinstance(name, str) or not name.strip() or name in (".", "..")
            or any(ord(char) < 32 or ord(char) == 127 for char in name)):
        raise ValueError("expected a nonempty session name")
    encoded = quote(name, safe="")
    if len(encoded) > 225:
        raise ValueError("session name exceeds 225 encoded bytes")
    return encoded + ".jsonl"


@contextmanager
def directory(scope):
    """Anchor all operations to directory handles, including replace/unlink."""
    parts = [".h-agent", "sessions"]
    if scope is not None:
        parts += ["http", hashlib.sha256(scope.encode()).hexdigest()]
    fd = os.open(Path.home(), os.O_DIRECTORY | os.O_RDONLY)
    try:
        for part in parts:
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


def _check_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise PermissionError("unsafe session file")


@contextmanager
def _file(directory_fd, name, flags=os.O_RDONLY):
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600, dir_fd=directory_fd)
    try:
        _check_file(os.fstat(fd))
        yield fd
    finally:
        os.close(fd)


def names(scope=None):
    found = []
    with directory(scope) as fd:
        for entry in os.listdir(fd):
            if not entry.endswith(".jsonl"):
                continue
            name = unquote(entry[:-6])
            try:
                if filename(name) == entry:
                    # Listing needs only metadata. Opening first can leave us
                    # checking an unlinked inode after a concurrent commit.
                    _check_file(os.stat(entry, dir_fd=fd, follow_symlinks=False))
                    found.append(name)
            except (FileNotFoundError, ValueError):
                continue
    return sorted(found)


@contextmanager
def locked(name, scope=None, cancel=None):
    """Keep the lock inode stable across transcript replacement and deletion."""
    path = filename(name)
    lock = ".lock-" + hashlib.sha256(path.encode()).hexdigest()
    with directory(scope) as fd, _file(fd, lock, os.O_RDWR | os.O_CREAT) as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if cancel is None:
                    raise
                if cancel.wait(0.05):
                    yield None
                    return
        chat = Conversation(fd, path)
        # A writer killed before rename may have left a private copy. Once
        # locked, no live writer can own it. Forget must remove it too.
        with suppress(FileNotFoundError):
            os.unlink(chat.scratch, dir_fd=fd)
        yield chat


def forget(name, scope=None):
    with locked(name, scope) as conversation:
        fd, path = conversation.fd, conversation.path
        with _file(fd, path):
            os.unlink(path, dir_fd=fd)
            os.fsync(fd)


def _anchor_digest(run_id, completed_at):
    return hashlib.sha256(f"{run_id}\0{completed_at}".encode("utf-8")).hexdigest()[:16]


def _encode_cursor(generation, index, run_id, completed_at):
    payload = json.dumps(
        {
            "v": 1,
            "g": generation,
            "i": index,
            "k": _anchor_digest(run_id, completed_at),
        },
        separators=(",", ":"),
    ).encode("ascii")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def _decode_cursor(cursor):
    if (not isinstance(cursor, str) or not cursor
            or len(cursor) > MAX_CURSOR_CHARS or not cursor.isascii()):
        raise InvalidCursorError("invalid cursor")
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
        if base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=") != cursor:
            raise InvalidCursorError("invalid cursor")
        data = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
    except InvalidCursorError:
        raise
    except Exception as exc:
        raise InvalidCursorError("invalid cursor") from exc
    if (not isinstance(data, dict) or data.keys() != {"v", "g", "i", "k"}
            or type(data["v"]) is not int or data["v"] != 1
            or not isinstance(data["g"], str) or len(data["g"]) != 16
            or type(data["i"]) is not int or data["i"] < 0
            or not isinstance(data["k"], str) or len(data["k"]) != 16):
        raise InvalidCursorError("invalid cursor")
    return data["g"], data["i"], data["k"]


@contextmanager
def _snapshot(directory_fd, path):
    """Open an immutable snapshot without locking, retrying atomic-replace races."""
    fd = None
    for _ in range(4):
        opened = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory_fd)
        try:
            info = os.fstat(opened)
            if (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                    and not (info.st_mode & 0o077) and info.st_nlink == 0):
                os.close(opened)
                continue
            _check_file(info)
            fd = opened
            break
        except BaseException:
            os.close(opened)
            raise
    if fd is None:
        raise HistoryUnavailableError("session transcript changed concurrently")
    try:
        yield fd
    finally:
        os.close(fd)


def _scan_history_page(fd, scope, name, *, limit, cursor, max_bytes):
    """Stream-validate the transcript while retaining only the target page window."""
    window = deque()
    window_bytes = 0
    generation = None
    anchor_matched = False
    cur_gen, cur_index, cur_key = cursor if cursor is not None else (None, None, None)

    with os.fdopen(fd, "rb", closefd=False) as src:
        idx = 0
        while True:
            line = src.readline(MAX_STORED_ROW_BYTES + 1)
            if not line:
                break
            if len(line) > MAX_STORED_ROW_BYTES:
                raise HistoryUnavailableError("exchange exceeds maximum stored row size")
            if not line.endswith(b"\n"):
                raise HistoryUnavailableError("incomplete exchange")
            if idx == 0:
                prefix = f"{'' if scope is None else scope}\0{name}\0".encode("utf-8")
                generation = hashlib.sha256(prefix + line).hexdigest()[:16]
                if cursor is not None and cur_gen != generation:
                    raise InvalidCursorError("stale cursor", stale=True)
            try:
                row = json.loads(line.decode("utf-8"), object_pairs_hook=unique)
            except (UnicodeDecodeError, json.JSONDecodeError, ValueError, RecursionError) as exc:
                raise HistoryUnavailableError("corrupt exchange") from exc
            if not isinstance(row, dict) or row.keys() != {
                    "run_id", "prompt", "response", "completed_at"}:
                raise HistoryUnavailableError("invalid exchange")
            try:
                run_id = text(row["run_id"])
                prompt = text(row["prompt"])
                response = text(row["response"])
                completed_at = row["completed_at"]
                timestamp(completed_at)
            except ValueError as exc:
                raise HistoryUnavailableError("invalid exchange") from exc

            if cursor is not None and idx == cur_index:
                if _anchor_digest(run_id, completed_at) != cur_key:
                    raise InvalidCursorError("stale cursor", stale=True)
                anchor_matched = True
            elif cursor is None or idx < cur_index:
                entry = {
                    "run_id": run_id,
                    "prompt": prompt,
                    "response": response,
                    "completed_at": completed_at,
                }
                row_bytes = len(
                    json.dumps(entry, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                )
                window.append((idx, entry, row_bytes))
                window_bytes += row_bytes
                while len(window) > 1 and (len(window) > limit or window_bytes > max_bytes):
                    _, _, dropped_bytes = window.popleft()
                    window_bytes -= dropped_bytes
            idx += 1

    if cursor is not None and not anchor_matched:
        raise InvalidCursorError("stale cursor", stale=True)
    if len(window) == 1 and window[0][2] > MAX_EXCHANGE_BYTES:
        raise ExchangeTooLargeError("exchange exceeds maximum page row size")

    selected = [entry for _, entry, _ in window]
    first_index = window[0][0] if window else 0
    has_more = bool(selected) and first_index > 0
    next_cursor = (
        _encode_cursor(
            generation,
            first_index,
            selected[0]["run_id"],
            selected[0]["completed_at"],
        )
        if has_more
        else None
    )
    return {
        "conversation_id": name,
        "exchanges": selected,
        "has_more": has_more,
        "next_cursor": next_cursor,
    }


def history_page(
    name,
    scope=None,
    *,
    limit=DEFAULT_PAGE_LIMIT,
    before=None,
    max_bytes=DEFAULT_PAGE_BYTES,
):
    """Read one bounded chronological page of committed exchanges for a session."""
    path = filename(name)
    if type(limit) is not int or not (1 <= limit <= MAX_PAGE_LIMIT):
        raise ValueError(f"limit must be an integer between 1 and {MAX_PAGE_LIMIT}")
    if type(max_bytes) is not int or not (1 <= max_bytes <= MAX_PAGE_BYTES):
        raise ValueError(f"max_bytes must be an integer between 1 and {MAX_PAGE_BYTES}")
    cursor = _decode_cursor(before) if before is not None else None

    with directory(scope) as dir_fd, _snapshot(dir_fd, path) as file_fd:
        return _scan_history_page(
            file_fd,
            scope,
            name,
            limit=limit,
            cursor=cursor,
            max_bytes=max_bytes,
        )


class Conversation:
    """Only valid while the caller holds the session lock."""

    def __init__(self, fd, path):
        self.fd = fd
        self.path = path
        self.scratch = ".pending-" + hashlib.sha256(path.encode()).hexdigest()

    def read(self, run_id, turns):
        # Keep one extra exchange so a count limit is visible in metadata.
        recent = deque(maxlen=turns + 1)
        try:
            with _file(self.fd, self.path) as fd, os.fdopen(fd, "rb", closefd=False) as src:
                for line in src:
                    if not line.endswith(b"\n"):
                        raise ValueError("incomplete exchange")
                    row = json.loads(line.decode(), object_pairs_hook=unique)
                    if not isinstance(row, dict) or row.keys() != {
                            "run_id", "prompt", "response", "completed_at"}:
                        raise ValueError("invalid exchange")
                    if text(row["run_id"]) == run_id:
                        return None
                    recent.append(Exchange(text(row["prompt"]), text(row["response"]),
                                           timestamp(row["completed_at"])))
        except FileNotFoundError:
            pass
        return recent

    def _replace(self, record):
        # A crash can leave a private scratch file, never a partial transcript.
        scratch = self.scratch
        try:
            with _file(self.fd, scratch, os.O_WRONLY | os.O_CREAT | os.O_EXCL) as target:
                with os.fdopen(target, "wb", closefd=False) as out:
                    try:
                        with _file(self.fd, self.path) as old, os.fdopen(old, "rb", closefd=False) as src:
                            shutil.copyfileobj(src, out)
                    except FileNotFoundError:
                        pass
                    out.write(record)
                    out.flush()
                    os.fsync(target)
            os.replace(scratch, self.path, src_dir_fd=self.fd, dst_dir_fd=self.fd)
            os.fsync(self.fd)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(scratch, dir_fd=self.fd)

    def commit(self, run_id, prompt, response):
        row = dict(run_id=text(run_id), prompt=text(prompt), response=text(response),
                   completed_at=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
        record = (json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode()
        try:
            self._replace(record)
        except OSError:
            # A rename may have succeeded before an uncertain acknowledgement.
            # Recheck under the same lock. Only retry storage, never inference.
            if self.read(run_id, 0) is None:
                os.fsync(self.fd)
            else:
                self._replace(record)
