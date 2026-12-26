# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Private provider directories and per-account credentials."""

from contextlib import contextmanager, suppress
import fcntl
import os
import secrets
from pathlib import Path
import re
import shlex
import stat
import sys

PROVIDERS = ("claude", "codex", "grok", "agy")
TOKEN_FILE = ".h-agent-token"
TOKEN_ENV = {"claude": "CLAUDE_CODE_OAUTH_TOKEN", "grok": "XAI_API_KEY"}


def check_directory(path, config, info, kind="account"):
    label = shlex.quote(str(path))
    if stat.S_ISLNK(info.st_mode):
        raise PermissionError(f"refusing symlink {label}")
    if not stat.S_ISDIR(info.st_mode):
        raise PermissionError(f"{label} is not a directory")
    if path in config.parents:
        return
    if info.st_uid != os.geteuid():
        raise PermissionError(f"{label} must be owned by the current user")
    if path in (config, config / "h-agent"):
        if info.st_mode & 0o022:
            raise PermissionError(f"{label} allows group or other writes. Review before running chmod go-w {label}")
    elif stat.S_IMODE(info.st_mode) != 0o700:
        raise PermissionError(f"{kind} directory {label} requires mode 0700")


def account_dir(cli, name, action, *, config=None):
    """Keep the checked directory open for installer writes."""
    if (cli not in ("claude", "codex", "grok") or ".." in name
            or not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,254}", name)):
        raise ValueError("invalid CLI or account name")
    return private_config_dir(action, "accounts", cli, name, config=config)


@contextmanager
def private_config_dir(action, *parts, config=None):
    """Open a private directory below h-agent, keeping each lookup relative to its checked parent."""
    if not parts or any(part in ("", ".", "..") or "/" in part for part in parts):
        raise ValueError("invalid configuration directory")
    kind = "account" if parts[0] == "accounts" else "client"
    if config is None:
        config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    if not config.is_absolute() or ".." in config.parts or re.search(r"[\x00-\x1f\x7f]", str(config)):
        raise ValueError(f"invalid {kind} configuration path")

    target = config.joinpath("h-agent", *parts)
    if action == "path":
        yield target, None
        return
    flags = os.O_DIRECTORY | os.O_NOFOLLOW
    # A sandbox may allow traversal of / and /home without directory reads.
    # Keep a readable descriptor for the config tree (listdir, flock).
    traverse = flags | getattr(os, "O_PATH", os.O_RDONLY)
    fd = os.open(target.anchor, traverse)
    try:
        # Open each component relative to its checked parent, even after mkdir.
        current = Path(target.anchor)
        for part in target.parts[1:]:
            current /= part
            if action == "prepare":
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            mode = traverse if current in config.parents else flags | os.O_RDONLY
            try:
                child = os.open(part, mode, dir_fd=fd)
            except FileNotFoundError:
                raise
            except OSError:
                # Diagnose a refused component without following it.
                check_directory(current, config, os.stat(part, dir_fd=fd, follow_symlinks=False), kind)
                raise PermissionError(f"cannot open directory {current}") from None
            os.close(fd)
            fd = child
            check_directory(current, config, os.fstat(fd), kind)
        yield target, fd
    finally:
        os.close(fd)


def read_private(directory, filename, limit):
    fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
            raise PermissionError("configuration requires a private, user-owned 0600 file")
        raw = os.read(fd, limit + 1)
    finally:
        os.close(fd)
    if len(raw) > limit:
        raise ValueError("configuration too large")
    return raw


def write_private(directory, target, body, *, replace):
    staged = ".tmp." + secrets.token_hex(12)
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


def account_names(cli, *, config=None):
    """Include the implicit default, then only usable, private named directories."""
    if cli not in PROVIDERS:
        raise ValueError("invalid CLI")
    yield "default"
    if cli == "agy":
        return
    try:
        with private_config_dir("resolve", "accounts", cli, config=config) as (_, directory):
            names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return
    for name in names:
        if name != "default":
            with suppress(ValueError, OSError):
                with account_dir(cli, name, "resolve", config=config):
                    yield name


def validate_token(token):
    if not re.fullmatch(r"[!-~]{1,16384}", token):
        raise ValueError("invalid provider token")
    return token


def saved_token(directory):
    try:
        raw = read_private(directory, TOKEN_FILE, 16384)
    except FileNotFoundError:
        return None
    if not raw.isascii():
        raise ValueError("invalid provider token")
    return validate_token(raw.decode("ascii"))


def update_token(cli, name, token, previous):
    """Compare under lock so two overlapping prompts cannot overwrite each other."""
    with account_dir(cli, name, "prepare") as (_, directory):
        fcntl.flock(directory, fcntl.LOCK_EX)
        if saved_token(directory) != previous:
            raise ValueError("account changed during setup, please try again")
        if token is None:
            os.unlink(TOKEN_FILE, dir_fd=directory)
        else:
            write_private(directory, TOKEN_FILE, validate_token(token), replace=previous is not None)


def load_token(cli, name):
    with account_dir(cli, name, "resolve") as (_, directory):
        fcntl.flock(directory, fcntl.LOCK_SH)
        token = saved_token(directory)
    if token is None:
        raise ValueError("account token changed, please try again")
    return token


def main(args):
    try:
        if args == ["list"]:
            rows = [f"{cli:<10}{', '.join(account_names(cli))}" for cli in PROVIDERS]
            print("CLI       ACCOUNTS", *rows, sep="\n")
            return 0
        if len(args) == 2 and args[0] == "list":
            print("\n".join(account_names(args[1])))
            return 0
        if len(args) == 3 and args[:2] == ["key-status", "grok"]:
            load_token("grok", args[2])
            print("grok: a saved API key is configured; Grok checks it at launch")
            return 0
        if len(args) >= 3 and args[0] == "launch" and args[1] in TOKEN_ENV:
            # Only the vendor receives the token. Never print it or pass it in argv.
            cli, name = args[1:3]
            os.environ[TOKEN_ENV[cli]] = load_token(cli, name)
            os.execvp(cli, [cli, *args[3:]])
        if len(args) != 3 or args[0] not in ("path", "prepare", "resolve"):
            print("usage: h_agent_account.py path|prepare|resolve CLI NAME or list [CLI]", file=sys.stderr)
            return 2
        action, cli, name = args
        if action == "prepare":
            os.umask(0o077)
        with account_dir(cli, name, action) as (path, _):
            print(path)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError:
        print(f"error: unknown account, run h-agent account prepare {args[1]} {args[2]}", file=sys.stderr)
        return 3
    except PermissionError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except OSError:
        print("error: unsafe or inaccessible account directory", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
