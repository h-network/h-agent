# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Bounded file exchange for serve. File bytes never enter the run protocol."""

import json
import mimetypes
import os
from pathlib import Path
import re
import secrets
import shutil
import stat
import tempfile
import time

from h_agent_serve_options import RequestError

MAX_BYTES = 10 * 1024 * 1024
MAX_FILES = 4
MAX_PENDING = 16
TTL = 900
LIMITS = {"attachment_bytes": MAX_BYTES, "attachments": MAX_FILES,
          "attachment_ttl_s": TTL, "attachment_pending": MAX_PENDING}
MIME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,62}/[a-zA-Z0-9][a-zA-Z0-9.+_-]{0,126}")
BINARY = "application/octet-stream"


def valid_name(name):
    return (name and name == name.strip() and name.isprintable()
            and not name.startswith((".", "-")) and "/" not in name and "\\" not in name
            and len(name.encode()) <= 200)


class Attachment:
    """An anonymous, immutable snapshot. Never reopen a workspace file to download."""

    def __init__(self, source, name, mime, size, direction):
        self.id = secrets.token_hex(16)
        self.metadata = dict(attachment_id=self.id, filename=name, mime_type=mime,
                             size_bytes=size, direction=direction)
        self.file = tempfile.TemporaryFile()
        try:
            remaining = size
            while remaining:
                chunk = source.read(min(remaining, 65536))
                if not chunk:
                    raise ValueError("short body")
                self.file.write(chunk)
                remaining -= len(chunk)
            self.file.flush()
        except BaseException:
            self.file.close()
            raise

    def close(self):
        self.file.close()


class Uploads:
    """Pending uploads. The service condition protects admission and expiry."""

    def __init__(self):
        self.pending = {}
        self.receiving = 0

    def expire(self):
        now = time.monotonic()
        for key, item in list(self.pending.items()):
            if not item.reserved and item.expires <= now:
                self.pending.pop(key).close()

    def upload(self, server, owner, source, size, name, mime):
        if not valid_name(name) or not size:
            raise RequestError(400, "invalid_attachment")
        if not MIME.fullmatch(mime):
            raise RequestError(415, "invalid_media_type")
        with server.changed:
            self.expire()
            if len(self.pending) + self.receiving >= MAX_PENDING:
                raise RequestError(429, "attachment_quota")
            self.receiving += 1
        try:
            item = Attachment(source, name, mime.lower(), size, "in")
            with server.changed:
                if server.closing:
                    item.close()
                    raise RequestError(503, "stopping")
                item.owner = owner
                item.reserved = False
                item.expires = time.monotonic() + TTL
                self.pending[item.id] = item
                return 201, item.metadata
        finally:
            with server.changed:
                self.receiving -= 1

    def lookup(self, owner, ident):
        item = self.pending.get(ident)
        if not item or item.owner != owner:
            raise RequestError(404, "attachment_not_found")
        return item

    def plan(self, data, owner):
        ids = data.get("attachment_ids", [])
        reply = data.get("return_attachments", False)
        if (type(reply) is not bool or not isinstance(ids, list)
                or ("attachment_ids" in data and not 1 <= len(ids) <= MAX_FILES)
                or not all(isinstance(i, str) and re.fullmatch("[0-9a-f]{32}", i) for i in ids)
                or len(set(ids)) != len(ids)):
            raise RequestError(400, "invalid_attachment")
        if ids or reply:
            self.expire()
            return TurnFiles([self.lookup(owner, i) for i in ids], reply)
        return None

    def close(self):
        for item in self.pending.values():
            item.close()
        self.pending.clear()


class TurnFiles:
    """Only materialize inputs after the busy and replay checks, before launch."""

    def __init__(self, inputs, reply):
        self.inputs = inputs
        self.outputs = []
        self.root = Path(".h-agent-files-" + secrets.token_hex(16))
        self.paths = [self.root / str(n) / f.metadata["filename"] for n, f in enumerate(inputs)]
        self.reply = reply
        self.outbox = None
        self.directory = None

    def prompt(self, caption):
        lines = []
        for path, item in zip(self.paths, self.inputs):
            meta = item.metadata
            lines.append(f'[attachment] {json.dumps(str(path), ensure_ascii=False)} '
                         f'({meta["mime_type"]}, {meta["size_bytes"]} bytes)')
        if self.reply:
            lines.append(f'[reply files] To return files, place up to {MAX_FILES} regular files '
                         f'of at most 10 MiB each in {self.root}/outbox/.')
        if caption:
            lines.append(caption)
        return "\n".join(lines)

    def prepare(self, uploads, env):
        if any(uploads.pending.get(f.id) is not f or f.reserved for f in self.inputs):
            raise RequestError(404, "attachment_not_found")
        for item in self.inputs:
            item.reserved = True
        self.root.mkdir(mode=0o700)
        self.directory = os.open(self.root, os.O_DIRECTORY | os.O_NOFOLLOW)
        for path, item in zip(self.paths, self.inputs):
            path.parent.mkdir(mode=0o700)
            with path.open("xb") as target:
                os.fchmod(target.fileno(), 0o600)
                item.file.seek(0)
                shutil.copyfileobj(item.file, target)
        if self.reply:
            box = self.root / "outbox"
            box.mkdir(mode=0o700)
            self.outbox = os.open(box, os.O_DIRECTORY | os.O_NOFOLLOW)
            env["H_AGENT_OUTBOX"] = str(box.absolute())

    def claim(self, uploads):
        for item in self.inputs:
            del uploads.pending[item.id]

    def collect(self, event):
        # The original directory descriptor stays valid even if the agent
        # renames the outbox or replaces its path with a symlink.
        if self.outbox is not None and event["type"] == "run.completed":
            try:
                with os.scandir(self.outbox) as entries:
                    for index, entry in enumerate(entries):
                        if index >= MAX_FILES:
                            event["attachment_error"] = "too_many_files"
                            break
                        try:
                            self.outputs.append(self.snapshot(entry.name))
                        except (ValueError, OSError):
                            event["attachment_error"] = "invalid_reply_file"
            except OSError:
                event["attachment_error"] = "outbox_unavailable"
        if self.inputs or self.outputs:
            event["attachments"] = [f.metadata for f in self.inputs + self.outputs]

    def snapshot(self, name):
        if not valid_name(name):
            raise ValueError
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=self.outbox)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                    or info.st_uid != os.geteuid() or not 1 <= info.st_size <= MAX_BYTES):
                raise ValueError
            mime = mimetypes.guess_type(name)[0] or BINARY
            return Attachment(stream, name, mime if MIME.fullmatch(mime) else BINARY,
                              info.st_size, "out")

    def close(self, *, abort=False):
        if self.outbox is not None:
            os.close(self.outbox)
            self.outbox = None
        if self.directory is not None:
            try:
                # A vendor may have moved the folder and reused its name.
                if os.path.samestat(os.fstat(self.directory), self.root.lstat()):
                    shutil.rmtree(self.root, ignore_errors=True)
            except (OSError, RecursionError):
                pass
            finally:
                os.close(self.directory)
                self.directory = None
        for item in self.inputs:
            if abort:
                item.reserved = False
            else:
                item.close()
        for item in self.outputs:
            item.close()
