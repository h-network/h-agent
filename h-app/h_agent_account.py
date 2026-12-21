# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Prepare or resolve a private vendor configuration directory."""

from contextlib import contextmanager, suppress
import os
from pathlib import Path
import re
import shlex
import stat
import sys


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
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = os.open(target.anchor, flags)
    try:
        # Open each component relative to its checked parent, even after mkdir.
        current = Path(target.anchor)
        for part in target.parts[1:]:
            current /= part
            if action == "prepare":
                with suppress(FileExistsError):
                    os.mkdir(part, 0o700, dir_fd=fd)
            try:
                child = os.open(part, flags, dir_fd=fd)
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


def main(args):
    if len(args) != 3 or args[0] not in ("path", "prepare", "resolve"):
        print("usage: h_agent_account.py path|prepare|resolve CLI NAME", file=sys.stderr)
        return 2
    action, cli, name = args
    if action == "prepare":
        os.umask(0o077)
    try:
        with account_dir(cli, name, action) as (path, _):
            print(path)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError:
        print(f"error: unknown account, run h-agent account prepare {cli} {name}", file=sys.stderr)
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
