# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Private, single-host JSON Lines transcripts. Each line is a committed pair."""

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
