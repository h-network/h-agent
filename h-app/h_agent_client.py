# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Private, named client configurations for h-agent setup and serve."""

import fcntl
import json
import os
import re
import secrets

from h_agent_account import private_config_dir, read_private, write_private
from h_agent_context import _validate_name as validate_session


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
    raw = read_private(directory, filename, 4096)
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

        write_private(directory, target, body, replace=replace)
        return folder / target


# A service token per serve session: one urlsafe token and a newline in an
# owner-only file. Lookups never create or change anything.
SERVE_TOKEN = re.compile(rb"[A-Za-z0-9_-]{32,256}\n")


def _serve_file(session):
    validate_session(session)
    return session + ".token"


def serve_token_path(session):
    target = _serve_file(session)
    with private_config_dir("path", "serve") as (folder, _):
        return folder / target


def _read_serve_token(directory, target):
    raw = read_private(directory, target, 512)
    if not SERVE_TOKEN.fullmatch(raw):
        raise ValueError("malformed serve token file")
    return raw[:-1].decode("ascii")


def load_serve_token(session):
    """The saved token, or None when there is none."""
    target = _serve_file(session)
    try:
        with private_config_dir("resolve", "serve") as (_, directory):
            fcntl.flock(directory, fcntl.LOCK_SH)
            return _read_serve_token(directory, target)
    except FileNotFoundError:
        return None


def save_serve_token(session, *, rotate=False):
    """Create the token, keep an existing valid one, or replace it on rotate.
    Returns (path, "created" | "kept" | "rotated")."""
    target = _serve_file(session)
    with private_config_dir("prepare", "serve") as (folder, directory):
        fcntl.flock(directory, fcntl.LOCK_EX)
        try:
            _read_serve_token(directory, target)
        except FileNotFoundError:
            exists = False
        except ValueError:
            if not rotate:
                raise ValueError("the saved serve token is malformed; use --rotate to replace it") from None
            exists = True
        else:
            if not rotate:
                return folder / target, "kept"
            exists = True
        write_private(directory, target, secrets.token_urlsafe(32) + "\n", replace=exists)
        return folder / target, "rotated" if exists else "created"
