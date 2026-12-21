# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Private, named client configurations for h-agent setup and serve."""

from contextlib import suppress
import fcntl
import json
import os
import re
import secrets
import stat

from h_agent_account import private_config_dir


def validate_name(name):
    if (not isinstance(name, str) or ".." in name
            or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", name)):
        raise ValueError("invalid client configuration name")
    return name


def validate_token(token):
    if not isinstance(token, str) or not re.fullmatch(r"[0-9]{1,20}:[A-Za-z0-9_-]{8,128}", token):
        raise ValueError("invalid Telegram bot token")
    return token


def telegram_api_base():
    """Only permit a local Bot API fixture in place of Telegram HTTPS."""
    url = os.environ.get("TELEGRAM_API_BASE")
    if url is None:
        return None
    match = re.fullmatch(r"http://(?:127\.0\.0\.1|localhost)(?::([0-9]{1,5}))?(?:/[a-zA-Z0-9_./~-]*)?", url)
    if not match or (match[1] and not 0 < int(match[1]) <= 65535):
        raise ValueError("TELEGRAM_API_BASE must be a loopback http:// address")
    return url.rstrip("/")


def _directory(client, name, action):
    if client != "telegram":
        raise ValueError("unsupported client")
    validate_name(name)
    return private_config_dir(action, "clients", client)


def client_path(client, name):
    with _directory(client, name, "path") as (folder, _):
        return folder / (name + ".json")


def _validate(data):
    if not isinstance(data, dict) or data.keys() != {"bot_token", "allowed_chat_id"}:
        raise ValueError("invalid Telegram configuration")
    chat = data["allowed_chat_id"]
    if isinstance(chat, str) and re.fullmatch(r"[1-9][0-9]{0,19}", chat):
        chat = int(chat)
    if type(chat) is not int or not 0 < chat < 10**20:
        raise ValueError("expected one positive private chat ID")
    return {"bot_token": validate_token(data["bot_token"]), "allowed_chat_id": chat}


def _unique(items):
    data = dict(items)
    if len(data) != len(items):
        raise ValueError("duplicate configuration field")
    return data


def _read(directory, filename):
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise PermissionError("client configuration requires a private, user-owned 0600 file")
        raw = os.read(fd, 4097)
    finally:
        os.close(fd)
    if len(raw) > 4096:
        raise ValueError("client configuration too large")
    try:
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("invalid client configuration JSON") from None
    return _validate(data)


def load_client(client, name):
    with _directory(client, name, "resolve") as (_, directory):
        # A newly published file briefly has two links until staging is cleaned up.
        fcntl.flock(directory, fcntl.LOCK_SH)
        return _read(directory, name + ".json")


def save_client(client, name, data, *, replace=False):
    body = json.dumps(_validate(data), indent=2) + "\n"
    with _directory(client, name, "prepare") as (folder, directory):
        fcntl.flock(directory, fcntl.LOCK_EX)
        target = name + ".json"
        try:
            _read(directory, target)
        except FileNotFoundError:
            replace = False
        else:
            if not replace:
                raise FileExistsError("client configuration already exists")

        staged = ".client." + secrets.token_hex(12)
        fd = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                     0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(body)
            if replace:
                os.replace(staged, target, src_dir_fd=directory, dst_dir_fd=directory)
            else:
                os.link(staged, target, src_dir_fd=directory, dst_dir_fd=directory, follow_symlinks=False)
        finally:
            with suppress(FileNotFoundError):
                os.unlink(staged, dir_fd=directory)
        return folder / target
