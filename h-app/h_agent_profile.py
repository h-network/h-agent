# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Launch profiles shared by the shell launcher, profile commands and HTTP."""

import json
import os
from pathlib import Path
import re
import stat
import sys

# Levels the native CLI documents; "" hands the choice to the CLI's default.
EFFORTS = {"claude": ["low", "medium", "high", "xhigh", "max"],
           "codex": ["minimal", "low", "medium", "high", "xhigh"],
           "grok": ["low", "medium", "high"], "agy": ["low", "medium", "high"]}
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")
PROFILE_RE = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,199}")
URL_RE = re.compile(r"https?://([a-zA-Z0-9_][a-zA-Z0-9._-]*|\[[a-fA-F0-9:]*:[a-fA-F0-9:]+\])"
                    r"(:([0-9]{1,5}))?(/[a-zA-Z0-9._~%/-]*)?")
PROFILE_BOOLS = ("skip_permissions", "memory", "subagents", "web_search", "cloud_mcp")
PROFILE_DETAIL = ("model", "effort", "auto_compact", "context_window", "providers") + PROFILE_BOOLS


def _directory(env):
    config = env.get("XDG_CONFIG_HOME") or Path(env.get("HOME", "/nonexistent")) / ".config"
    return Path(config) / "h-agent" / "profiles"


def profile_names(env):
    try:
        return sorted(p.name[:-5] for p in _directory(env).iterdir()
                      if p.name.endswith(".json") and PROFILE_RE.fullmatch(p.name[:-5]) and ".." not in p.name)
    except FileNotFoundError:
        return []


def _count(value):
    return type(value) in (int, float) and 0 < value <= 999999999 and value == int(value)


def _valid_overrides(cli, options, local):
    if cli not in EFFORTS or not isinstance(options, dict):
        return False
    for key, value in options.items():
        if key == "model":
            if local or not isinstance(value, str) or not MODEL_RE.fullmatch(value) or ".." in value:
                return False
        elif key == "effort":
            if value != "" and value not in EFFORTS[cli]:
                return False
        elif key == "auto_compact" and cli == "claude":
            if value is not False and not _count(value):
                return False
        elif key == "tools" and cli in ("claude", "grok"):
            if not isinstance(value, list) or not value or not all(
                    isinstance(t, str) and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_-]{0,99}", t) for t in value):
                return False
            if len(set(value)) != len(value):
                return False
        elif cli != "agy" and key in ("memory", "subagents", "web_search", "cloud_mcp"):
            if type(value) is not bool:
                return False
        else:
            return False
    return True


def preferences(profile, cli):
    """Resolve shared fields and then only the selected CLI's preferences."""
    fields = dict(profile or {})
    overrides = fields.pop("providers", {})
    fields.update(overrides.get(cli, {}))
    return fields


def _valid_profile(data):
    if not isinstance(data, dict):
        return False
    for key, value in data.items():
        if key in ("provider_url", "model", "effort"):
            ok = isinstance(value, str) and not re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value)
            ok = ok and (key != "provider_url" or bool(value))
        elif key in ("auto_compact", "context_window"):
            ok = _count(value) or (key == "auto_compact" and value is False)
        elif key == "providers":
            ok = isinstance(value, dict) and all(
                _valid_overrides(cli, options, "provider_url" in data) for cli, options in value.items())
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
    usage = """usage: h-agent profile COMMAND

  list [--json]           Show saved launch profiles
  check [NAME] [--json]   Validate one profile or all profiles

Examples
  h-agent profile check
  h-agent --profile local run codex "Hello"
"""
    if len(args) == 3 and args[0] == "--resolve":
        # Only known, validated keys and single-line values reach the shell.
        for key, value in preferences(read_profile(args[1], os.environ), args[2]).items():
            if key == "tools":
                value = " ".join(value)
            print(key + "=" + (value if isinstance(value, str) else str(int(value))))
        return 0
    args = args[1:]
    if args in (["--help"], ["-h"]) or (
            len(args) == 2 and args[0] in ("list", "check") and args[1] in ("-h", "--help")):
        print(usage, end="")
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
    print(usage, end="", file=sys.stderr)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (OSError, ValueError):
        print("error: invalid or unreadable launch profile", file=sys.stderr)
        sys.exit(2)
