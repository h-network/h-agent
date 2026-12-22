# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Launch profiles shared by the shell launcher, profile commands and HTTP."""

import json
import os
from pathlib import Path
import re
import stat
import sys

PROFILE_RE = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,199}")
URL_RE = re.compile(r"https?://([a-zA-Z0-9_][a-zA-Z0-9._-]*|\[[a-fA-F0-9:]*:[a-fA-F0-9:]+\])"
                    r"(:([0-9]{1,5}))?(/[a-zA-Z0-9._~%/-]*)?")
PROFILE_BOOLS = ("skip_permissions", "memory", "subagents", "web_search", "cloud_mcp")
PROFILE_DETAIL = ("model", "effort", "auto_compact", "context_window") + PROFILE_BOOLS


def _directory(env):
    config = env.get("XDG_CONFIG_HOME") or Path(env.get("HOME", "/nonexistent")) / ".config"
    return Path(config) / "h-agent" / "profiles"


def profile_names(env):
    try:
        return sorted(p.name[:-5] for p in _directory(env).iterdir()
                      if p.name.endswith(".json") and PROFILE_RE.fullmatch(p.name[:-5]) and ".." not in p.name)
    except FileNotFoundError:
        return []


def _valid_profile(data):
    if not isinstance(data, dict):
        return False
    for key, value in data.items():
        if key in ("provider_url", "model", "effort"):
            ok = isinstance(value, str) and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value)
            ok = ok and (key != "provider_url" or bool(value))
        elif key in ("auto_compact", "context_window"):
            ok = (type(value) in (int, float) and 0 < value <= 999999999 and value == int(value))
        elif key in PROFILE_BOOLS:
            ok = type(value) is bool
        else:
            ok = False
        if not ok:
            return False
    url = data.get("provider_url")
    if url is not None:
        model = data.get("model", "")
        match = URL_RE.fullmatch(url)
        if (not match or not model or model.startswith("-")
                or re.search(r'[\s\x00-\x1f\x7f"\\]', model)
                or (match.group(3) and not 0 < int(match.group(3)) <= 65535)):
            return False
    return True


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate key")
    return result


def read_profile(name, env):
    if not PROFILE_RE.fullmatch(name) or ".." in name:
        raise ValueError("invalid name")
    path = _directory(env) / (name + ".json")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if name == "default":
            return None
        raise
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4 * 1024 * 1024:
            raise ValueError("invalid file")
        try:
            data = json.loads(f.read().decode(), object_pairs_hook=_unique)
        except RecursionError:
            raise ValueError("excessive nesting") from None
    if not _valid_profile(data):
        raise ValueError("invalid fields")
    return data


def check_profiles(env, name=None):
    rows = []
    for item in [name] if name is not None else profile_names(env):
        try:
            read_profile(item, env)
            valid = True
        except (ValueError, OSError):
            valid = False
        rows.append({"name": item, "valid": valid})
    return rows


def main(args):
    usage = "usage: h-agent profile list [--json] | check [NAME] [--json]"
    if len(args) == 2 and args[0] == "--resolve":
        # Only known, validated keys and single-line values reach the shell.
        for key, value in (read_profile(args[1], os.environ) or {}).items():
            print(key + "=" + (value if isinstance(value, str) else str(int(value))))
        return 0
    args = args[1:]
    if args in (["--help"], ["-h"]):
        print(usage)
        return 0
    as_json = args[-1:] == ["--json"]
    if as_json:
        args = args[:-1]
    if args == ["list"]:
        names = profile_names(os.environ)
        if as_json:
            print(json.dumps(names))
        else:
            sys.stdout.writelines(n + "\n" for n in names)
        return 0
    if args[:1] == ["check"] and len(args) <= 2:
        name = args[1] if len(args) == 2 else None
        if name is not None and (not PROFILE_RE.fullmatch(name) or ".." in name):
            raise ValueError("invalid name")
        rows = check_profiles(os.environ, name)
        if as_json:
            print(json.dumps(rows))
        else:
            for row in rows:
                print(row["name"], "OK" if row["valid"] else "INVALID")
        return 0 if all(row["valid"] for row in rows) else 2
    print(usage, file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError):
        print("error: invalid or unreadable launch profile", file=sys.stderr)
        sys.exit(2)
