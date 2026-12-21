# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Typed run selectors, capabilities and management actions for h-agent serve.

The HTTP layer (h_agent_serve.py) calls three functions:
    selectors(data, env)  -> (provider, extra_argv, child_env) for h-agent run
    capabilities(env)     -> provider, setting and management discovery
    manage(method, path, data, env) -> (status, dict) | Launch | None
env is the service environment. H_AGENT_SERVE_MANAGE holds the management
groups the operator enabled with 'h-agent serve --manage'. Nothing here relays
request-supplied argv, environment, paths or URLs to a program.
"""

from collections import deque
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

from h_agent_account import account_dir

HERE = Path(__file__).resolve().parent
LAUNCHER = str(HERE / "h-agent")
PROVIDERS = ("claude", "codex", "grok", "agy")
GROUPS = ("read", "log", "accounts", "probe", "mcp", "host")
# What each runner adapter emits for assistant text.
STREAMING = {"claude": "delta+message", "codex": "message", "grok": "delta+message", "agy": "delta"}
MODEL_FLAG = {"claude": "--model", "agy": "--model", "codex": "-m", "grok": "-m"}
# Levels the native CLI documents; "" hands the choice to the CLI's default.
EFFORTS = {"claude": ["low", "medium", "high", "xhigh", "max"],
           "codex": ["minimal", "low", "medium", "high", "xhigh"],
           "grok": ["low", "medium", "high"], "agy": ["low", "medium", "high"]}
HISTORY_TURNS = 3
STATUS_TIMEOUT = 20
MAX_LOG_LIMIT = 200
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,199}")
ACCOUNT_RE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,254}")
PROFILE_RE = re.compile(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,199}")
MCP_NAME_RE = re.compile(r"[a-zA-Z0-9_-]{1,64}")
URL_RE = re.compile(r"https?://([a-zA-Z0-9_][a-zA-Z0-9._-]*|\[[a-fA-F0-9:]*:[a-fA-F0-9:]+\])"
                    r"(:([0-9]{1,5}))?(/[a-zA-Z0-9._~%/-]*)?")
PROFILE_BOOLS = ("skip_permissions", "memory", "subagents", "web_search", "cloud_mcp")
PROFILE_DETAIL = ("model", "effort", "auto_compact", "context_window") + PROFILE_BOOLS
SELECTORS = ("provider", "model", "effort", "account", "profile")
# Match the launcher's account_var and account_conflicts. Only the selected
# provider's nonempty overrides matter. Default logins can use hosted keys.
ACCOUNT_ENV = {
    "claude": ("CLAUDE_CONFIG_DIR", ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY",
                                    "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX",
                                    "CLAUDE_CODE_USE_FOUNDRY")),
    "codex": ("CODEX_HOME", ("CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL")),
    "grok": ("GROK_HOME", ("XAI_API_KEY", "GROK_API_KEY", "GROK_AUTH_PATH", "GROK_AUTH_PROVIDER_COMMAND",
                          "GROK_MODELS_BASE_URL", "GROK_MODELS_LIST_URL")),
}


class RequestError(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status = status
        self.code = code


class Launch:
    """A management job: core starts argv with env and writes stdin_bytes."""

    def __init__(self, argv, env, stdin_bytes):
        self.argv = argv
        self.env = env
        self.stdin_bytes = stdin_bytes


def _name(value, pattern):
    if not isinstance(value, str) or not pattern.fullmatch(value) or ".." in value:
        raise RequestError(400, "invalid_request")
    return value


def _config(env):
    return Path(env.get("XDG_CONFIG_HOME") or Path(env.get("HOME", "/nonexistent")) / ".config")


def read_regular(path, limit=4 * 1024 * 1024, private=False):
    """Bytes of a regular file, never following a final link or blocking on a
    FIFO. private also requires the owner and no group or other access."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or (private and (
                info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077)):
            raise PermissionError(path)
        return handle.read(limit + 1)[:limit]


def groups(env):
    return {g for g in env.get("H_AGENT_SERVE_MANAGE", "").split(",") if g in GROUPS}


def _require(env, group):
    if group not in groups(env):
        raise RequestError(403, "management_disabled")


def installed(cli, env):
    return shutil.which(cli, path=env.get("PATH", "")) is not None


# Launch profiles, read with the launcher's rules (h-agent-launch-profile.sh).

def _profile_dir(env):
    return _config(env) / "h-agent" / "profiles"


def _valid_profile(data):
    if not isinstance(data, dict):
        return False
    for key, value in data.items():
        if key in ("provider_url", "model", "effort"):
            ok = isinstance(value, str) and not re.search(r"[\x00-\x1f\x7f]", value)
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


def load_profile(name, env):
    """The parsed profile, or None for an absent default profile."""
    if not PROFILE_RE.fullmatch(name) or ".." in name:
        raise RequestError(422, "invalid_profile")
    path = _profile_dir(env) / f"{name}.json"
    try:
        data = json.loads(read_regular(path))
    except FileNotFoundError:
        if name == "default":
            return None
        raise RequestError(404, "profile_not_found") from None
    except (OSError, ValueError, RecursionError):
        raise RequestError(422, "invalid_profile") from None
    if not _valid_profile(data):
        raise RequestError(422, "invalid_profile")
    return data


def list_profiles(env):
    out = []
    try:
        names = sorted(p.name[:-5] for p in _profile_dir(env).iterdir() if p.name.endswith(".json"))
    except OSError:
        return out
    for name in names:
        if not PROFILE_RE.fullmatch(name) or ".." in name:
            continue
        try:
            data = load_profile(name, env)
        except RequestError:
            continue
        out.append((name, data or {}))
    return out


def _local(env, profile):
    """(url, model) of the local endpoint the launcher would use, or None."""
    if env.get("AGENT_PROVIDER_URL"):
        return env["AGENT_PROVIDER_URL"], env.get("AGENT_PROVIDER_MODEL", "")
    if profile and profile.get("provider_url"):
        return profile["provider_url"], profile.get("model", "")
    return None


def _run_env(env, local):
    """Apply the same endpoint credential scope for discovery and launch."""
    child_env = clean_env(env)
    if not local or _normal(local[0]) != env.get("H_AGENT_SERVE_TOKEN_ENDPOINT"):
        child_env.pop("AGENT_PROVIDER_TOKEN", None)
    return child_env


def _unavailable(cli, env, local, account=None):
    if not installed(cli, env):
        return "not_installed"
    if local and not local[1]:
        return "local_endpoint_incomplete"
    if local and cli == "agy":
        return "local_endpoint_unsupported"
    if local and cli == "grok" and env.get("AGENT_PROVIDER_TOKEN"):
        return "local_endpoint_token"
    if account is None:
        account = env.get("AGENT_ACCOUNT")
    if cli == "agy":
        return "account_missing" if account and account != "default" else None
    root_var, conflicts = ACCOUNT_ENV[cli]
    root = env.get(root_var)
    if not account and root:
        # With no selection the launcher honors the operator's inherited root.
        return None
    name = account or "default"
    if not _account_exists(cli, name, env):
        return "account_missing"
    if root and root != str(_config(env) / "h-agent" / "accounts" / cli / name):
        return "account_conflict"
    if name != "default" and (local or any(env.get(key) for key in conflicts)):
        return "account_conflict"
    return None


def _account_exists(cli, name, env):
    """Use the launcher's directory checks without creating a login directory."""
    if cli == "agy":
        return name == "default"
    try:
        with account_dir(cli, name, "resolve", config=_config(env)):
            return True
    except FileNotFoundError:
        # A first launch prepares the private default, never a named account.
        return name == "default"
    except (OSError, ValueError):
        return False


def list_accounts(cli, env):
    accounts = [{"name": "default", "state": "prepared"}]
    if cli == "agy":
        return accounts
    try:
        names = sorted(p.name for p in (_config(env) / "h-agent" / "accounts" / cli).iterdir())
    except OSError:
        names = []
    for name in names:
        if name != "default" and ACCOUNT_RE.fullmatch(name) and ".." not in name \
                and _account_exists(cli, name, env):
            accounts.append({"name": name, "state": "prepared"})
    return accounts


# Runs.

def selectors(data, env):
    if not isinstance(data, dict) or set(data) - set(SELECTORS):
        raise RequestError(400, "invalid_request")
    if any(not isinstance(v, str) for v in data.values()):
        raise RequestError(400, "invalid_request")
    provider = data["provider"] if "provider" in data else env.get("AGENT_CLI") or "claude"
    if provider not in PROVIDERS:
        raise RequestError(400, "invalid_request")
    name = data.get("profile")
    if name is not None:
        _name(name, PROFILE_RE)
    profile = load_profile(name or env.get("AGENT_LAUNCH_PROFILE") or "default", env)
    local = _local(env, profile)
    child_env = _run_env(env, local)
    if name is not None:
        child_env["AGENT_LAUNCH_PROFILE"] = name
    account = data.get("account")
    if account is not None:
        _name(account, ACCOUNT_RE)
    reason = _unavailable(provider, child_env, local, account)
    if reason in ("account_missing", "account_conflict"):
        raise RequestError(409, reason)
    if reason:
        raise RequestError(409, "provider_unavailable")
    argv = []
    if "effort" in data:
        if data["effort"] and data["effort"] not in EFFORTS[provider]:
            raise RequestError(400, "invalid_effort")
        argv.append("--effort=" + data["effort"])
    if account is not None:
        argv.append("--account=" + account)
    model = data.get("model")
    if model is not None:
        _name(model, MODEL_RE)
        if local and model != local[1]:
            raise RequestError(409, "model_fixed")
        if not local:
            argv += [MODEL_FLAG[provider], model]
    return provider, argv, child_env


# Discovery.

def _settings(env, profile, local):
    def flag(name, default):
        return env.get(name, default) != "0"
    tools = env.get("AGENT_CLAUDE_TOOLS", "Bash Read Write Edit Glob Grep")
    # An explicitly empty override resets the launcher to its built-in default.
    skip = (profile or {}).get("skip_permissions", True)
    if "AGENT_SKIP_PERMISSIONS" in env:
        skip = (env["AGENT_SKIP_PERMISSIONS"] or "1") == "1"
    return {"skip_permissions": skip,
            "mcp_injection": flag("AGENT_MCP", "1"), "capture": flag("AGENT_CAPTURE", "1"),
            "idle_compaction": env.get("AGENT_IDLE_COMPACTION", "0") == "1",
            "claude_tools": tools.split() if tools else None,
            "local_endpoint": bool(local),
            "startup_profile": env.get("AGENT_LAUNCH_PROFILE") or "default"}


OPERATIONS = (
    ("profiles.list", "GET", "/api/v1/profiles", None),
    ("accounts.list", "GET", "/api/v1/accounts", None),
    ("account.prepare", "POST", "/api/v1/accounts/{provider}/{name}/prepare", "accounts"),
    ("account.status", "GET", "/api/v1/accounts/{provider}/{name}/status", "accounts"),
    ("probe", "POST", "/api/v1/probe", "probe"),
    ("mcp.list", "GET", "/api/v1/mcp", "read"),
    ("mcp.templates", "GET", "/api/v1/mcp/templates", "read"),
    ("mcp.add", "POST", "/api/v1/mcp", "mcp"),
    ("mcp.remove", "DELETE", "/api/v1/mcp/{name}", "mcp"),
    ("mcp.native.list", "GET", "/api/v1/mcp/native/grok", "read"),
    ("mcp.native.remove", "DELETE", "/api/v1/mcp/native/grok/{name}", "mcp"),
    ("log", "GET", "/api/v1/log", "read"),
    ("host.request", "POST", "/api/v1/host-requests", "host"),
)
# account.login, tui, native.fork and native.resume run on the host after a
# local operator consents to a host request (--manage host).
HOST_ONLY = (
    ("native.mcp", "vendor mcp commands take arbitrary arguments", "h-agent <cli> mcp ..."),
    ("mcp.add.custom", "commands, URLs and credentials need host approval; use a template",
     "h-agent mcp add NAME ..."),
    ("native.options", "per-run native flags are not relayed", "h-agent run <cli> [native options] ..."),
    ("startup", "port, session, client, cwd, credentials, endpoint and launcher settings",
     "h-agent serve ... with the environment set on the host"),
    ("install", "installer and configuration seeding", "install.sh"),
)


def capabilities(env):
    startup = None
    profile_error = None
    try:
        startup = load_profile(env.get("AGENT_LAUNCH_PROFILE") or "default", env)
    except RequestError as exc:
        profile_error = exc.code
    local = _local(env, startup)
    child_env = _run_env(env, local)
    profiles = [{"name": n, "local": bool(p.get("provider_url")), "history": {"turns": HISTORY_TURNS}}
                for n, p in list_profiles(env)]
    providers = {}
    for cli in PROVIDERS:
        reason = profile_error or _unavailable(cli, child_env, local)
        entry = {"installed": installed(cli, env), "available": reason is None,
                 "streaming": STREAMING[cli], "efforts": [""] + EFFORTS[cli],
                 "accounts": list_accounts(cli, env),
                 "profiles": profiles if cli != "agy" else [p for p in profiles if not p["local"]]}
        if reason:
            entry["reason"] = reason
        if local:
            entry["model"] = {"fixed": local[1]}
        else:
            preferred = (startup or {}).get("model")
            entry["model"] = {"allowed": None, "preferences": [{"model": preferred}] if preferred else []}
        providers[cli] = entry
    enabled = groups(env)
    return {"mode": "standalone", "providers": providers, "settings": _settings(env, startup, local),
            "management": {
                "enabled": sorted(enabled),
                "operations": [{"id": i, "method": m, "path": p, "group": g,
                                "state": "enabled" if g is None or g in enabled else "disabled"}
                               for i, m, p, g in OPERATIONS],
                "host_only": [{"id": i, "reason": r, "host_command": c} for i, r, c in HOST_ONLY]}}


# Management.

def clean_env(env):
    """The environment for a launcher or vendor process: no service controls."""
    return {k: v for k, v in env.items() if not k.startswith(("H_AGENT_SERVE_", "_H_AGENT_"))}


def _launcher(args, env, timeout=STATUS_TIMEOUT):
    """Run the installed launcher with typed arguments; output is discarded."""
    try:
        return subprocess.run([LAUNCHER, *args], env=clean_env(env), stdin=subprocess.DEVNULL,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=timeout, start_new_session=True).returncode
    except subprocess.TimeoutExpired:
        return None


def _launcher_output(args, env, timeout=STATUS_TIMEOUT):
    try:
        result = subprocess.run([LAUNCHER, *args], env=clean_env(env), stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=timeout, start_new_session=True)
    except subprocess.TimeoutExpired:
        return None, b""
    return result.returncode, result.stdout


def _profiles_route(env):
    detail = "read" in groups(env)
    out = []
    for name, data in list_profiles(env):
        entry = {"name": name, "local": bool(data.get("provider_url")), "history": {"turns": HISTORY_TURNS}}
        if detail:
            entry.update({k: data[k] for k in PROFILE_DETAIL if k in data})
        out.append(entry)
    return 200, {"profiles": out}


def _accounts_route(env):
    return 200, {"accounts": [{"provider": cli, **a} for cli in PROVIDERS for a in list_accounts(cli, env)]}


def _account_action(cli, name, action, env):
    if cli not in PROVIDERS:
        raise RequestError(404, "not_found")
    _name(name, ACCOUNT_RE)
    _require(env, "accounts")
    if action == "prepare":
        if cli == "agy":
            if name != "default":
                raise RequestError(409, "native_only")
            return 200, {"provider": cli, "name": name, "state": "prepared"}
        code = _launcher(["account", "prepare", cli, name], env)
        if code != 0:
            raise RequestError(403, "unsafe_directory") if code == 1 else RequestError(400, "invalid_request")
        return 200, {"provider": cli, "name": name, "state": "prepared"}
    if not _account_exists(cli, name, env):
        raise RequestError(404, "account_missing")
    if not installed(cli, env):
        raise RequestError(409, "not_installed")
    if cli == "grok":
        # A sign-in file is not a verified login, and Grok has no status command.
        return 200, {"provider": cli, "name": name, "status": "unknown",
                     "reason": "no native status command"}
    code = _launcher(["account", "status", cli, name], env)
    status = {0: "signed_in", 1: "signed_out"}.get(code, "unknown")
    out = {"provider": cli, "name": name, "status": status}
    if code is None:
        out["reason"] = "timeout"
    return 200, out


def _registry(env):
    path = Path(env.get("AGENT_MCP_FILE") or Path(env.get("HOME", "/nonexistent")) / ".config/h-agent/mcp.json")
    try:
        data = json.loads(read_regular(path))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError):
        raise RequestError(503, "registry_unreadable") from None
    if not isinstance(data, dict):
        raise RequestError(503, "registry_unreadable")
    return data


def _origin(url):
    match = URL_RE.fullmatch(url) if isinstance(url, str) else None
    if not match:
        return None
    return url[:match.start(4)] if match.group(4) else url


def _summary(name, entry, template=None):
    if not isinstance(entry, dict):
        return {"name": name, "transport": "unknown"}
    if entry.get("url"):
        return {"name": name, "transport": "http", "origin": _origin(entry["url"]),
                "auth": "token" if entry.get("token_file") or entry.get("token_env") else "none",
                "template": template}
    return {"name": name, "transport": "stdio", "env_keys": len(entry.get("env") or {}), "template": template}


def _templates(env):
    folder = _config(env) / "h-agent"
    path = folder / "serve-mcp-templates.json"
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return {}
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022):
        raise RequestError(503, "templates_unsafe")
    try:
        raw = read_regular(path, private=True)
    except FileNotFoundError:
        return {}
    except OSError:
        raise RequestError(503, "templates_unsafe") from None
    try:
        data = json.loads(raw)
    except ValueError:
        raise RequestError(503, "templates_invalid") from None
    if not isinstance(data, dict):
        raise RequestError(503, "templates_invalid")
    return {k: v for k, v in data.items() if MCP_NAME_RE.fullmatch(k) and _template_argv(v) is not None}


def _template_argv(entry):
    """'h-agent mcp add NAME' arguments for one complete template, or None."""
    if not isinstance(entry, dict):
        return None
    strings = lambda v: isinstance(v, list) and all(isinstance(x, str) and "\0" not in x for x in v)  # noqa: E731
    if set(entry) <= {"url", "token_file", "token_env"} and isinstance(entry.get("url"), str):
        if not URL_RE.fullmatch(entry["url"]) or ("token_file" in entry and "token_env" in entry):
            return None
        argv = ["--url", entry["url"]]
        for key, flag in (("token_file", "--token-file"), ("token_env", "--token-env")):
            if key in entry:
                if not isinstance(entry[key], str) or not entry[key]:
                    return None
                argv += [flag, entry[key]]
        return argv
    if set(entry) <= {"command", "args", "env"} and isinstance(entry.get("command"), str) and entry["command"]:
        args = entry.get("args", [])
        envs = entry.get("env", {})
        if not strings(args) or not isinstance(envs, dict) or not strings(list(envs.values())) \
                or not all(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k) for k in envs):
            return None
        argv = []
        for key, value in envs.items():
            argv += ["--env", f"{key}={value}"]
        return argv + ["--", entry["command"], *args]
    return None


def _mcp_list(env):
    _require(env, "read")
    templates = _templates(env)
    servers = []
    for name, entry in sorted(_registry(env).items()):
        template = name if name in templates and templates[name] == entry else None
        servers.append(_summary(name, entry, template))
    return 200, {"servers": servers}


def _mcp_templates(env):
    _require(env, "read")
    return 200, {"templates": [{k: v for k, v in _summary(n, e).items() if k != "template"}
                               for n, e in sorted(_templates(env).items())]}


def _mcp_add(data, env):
    _require(env, "mcp")
    if set(data) != {"template"}:
        raise RequestError(400, "invalid_request")
    name = _name(data["template"], MCP_NAME_RE)
    templates = _templates(env)
    if name not in templates:
        raise RequestError(404, "template_not_found")
    if name in _registry(env):
        raise RequestError(409, "exists")
    if _launcher(["mcp", "add", name, *_template_argv(templates[name])], env) != 0:
        raise RequestError(500, "registry_write_failed")
    return 200, {"name": name, "registered": True}


def _mcp_remove(name, env):
    _require(env, "mcp")
    _name(name, MCP_NAME_RE)
    if name not in _registry(env):
        raise RequestError(404, "not_found")
    if _launcher(["mcp", "remove", name], env) != 0:
        raise RequestError(500, "registry_write_failed")
    return 200, {"name": name, "removed": True, "grok_native": "kept"}


def _grok_native(method, name, env):
    if not installed("grok", env):
        raise RequestError(409, "not_installed")
    if method == "GET":
        _require(env, "read")
        code, out = _launcher_output(["grok", "mcp", "list", "--json"], env)
        try:
            servers = json.loads(out) if code == 0 else None
        except ValueError:
            servers = None
        if not isinstance(servers, list):
            raise RequestError(503, "native_unavailable")
        return 200, {"servers": [{"name": s["name"], "transport": "http" if s.get("url") else "stdio",
                                  "scope": s.get("scope") if s.get("scope") in ("user", "project") else "other"}
                                 for s in servers if isinstance(s, dict) and isinstance(s.get("name"), str)]}
    _require(env, "mcp")
    _name(name, MCP_NAME_RE)
    code = _launcher(["grok", "mcp", "remove", name], env)
    if code != 0:
        raise RequestError(404, "not_found") if code == 1 else RequestError(503, "native_unavailable")
    return 200, {"name": name, "removed": True}


def _log(data, env):
    _require(env, "read")
    if set(data) - {"cli", "name", "session", "limit", "before"}:
        raise RequestError(400, "invalid_request")
    cli, name, session = data.get("cli"), data.get("name"), data.get("session")
    if (cli is not None and cli not in PROVIDERS) or (session is not None and not re.fullmatch(
            r"[A-Za-z0-9_.:-]{1,128}", session)) or (name is not None and not isinstance(name, str)):
        raise RequestError(400, "invalid_request")
    try:
        limit = int(data.get("limit", "50"))
        before = int(data["before"]) if "before" in data else None
    except ValueError:
        raise RequestError(400, "invalid_cursor") from None
    if not 1 <= limit <= MAX_LOG_LIMIT or (before is not None and before < 0):
        raise RequestError(400, "invalid_request")
    label = serve_label(env)
    path = Path(env.get("AGENT_CAPTURE_FILE") or Path(env.get("HOME", "/nonexistent")) /
                ".local/state/h-agent/commands.jsonl")
    commands = "log" in groups(env)
    matches = deque(maxlen=limit + 1)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            os.close(fd)
            raise PermissionError(path)
        with open(fd, encoding="utf-8", errors="replace") as handle:
            for index, line in enumerate(handle):
                if before is not None and index >= before:
                    break
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(entry, dict) or entry.get("name") != label:
                    continue
                sid = entry.get("session_id") if isinstance(entry.get("session_id"), str) else ""
                if (cli and entry.get("agent") != cli) or (name is not None and name != label) \
                        or (session and not sid.startswith(session)):
                    continue
                matches.append((index, entry))
    except FileNotFoundError:
        pass
    except OSError:
        raise RequestError(503, "log_unavailable") from None
    matches = list(matches)
    page = matches[-limit:]
    out = []
    for _, entry in page:
        item = {k: entry[k] for k in ("ts", "agent", "event") if isinstance(entry.get(k), str)}
        if isinstance(entry.get("tool_name"), str):
            item["tool"] = entry["tool_name"]
        if isinstance(entry.get("session_id"), str):
            item["session"] = entry["session_id"][:8]
        if commands and isinstance(entry.get("command"), str):
            item["command"] = entry["command"]
        out.append(item)
    more = len(matches) > len(page)
    return 200, {"entries": out, "has_more": more, "next_cursor": str(page[0][0]) if more else None}


def serve_label(env):
    """The AGENT_NAME serve gives its runs; the log shows only these."""
    return env.get("AGENT_NAME") or "serve-" + env.get("H_AGENT_SERVE_SESSION", "")


def _probe(data, env):
    _require(env, "probe")
    if not isinstance(data, dict) or set(data) - {"url", "model", "cli", "profile", "save_profile"}:
        raise RequestError(400, "invalid_request")
    if ("url" in data) == ("profile" in data):
        raise RequestError(400, "invalid_request")
    request = {}
    if "cli" in data:
        if data["cli"] not in ("claude", "codex", "grok"):
            raise RequestError(400, "invalid_request")
        request["cli"] = data["cli"]
    if "model" in data:
        request["model"] = _name(data["model"], MODEL_RE)
    if "profile" in data:
        name = _name(data["profile"], PROFILE_RE)
        profile = load_profile(name, env)
        if not profile or not profile.get("provider_url"):
            raise RequestError(409, "profile_has_no_endpoint")
        if "save_profile" in data or "model" in data:
            raise RequestError(400, "invalid_request")
        # The validated endpoint and model as read now, not the file later.
        url = profile["provider_url"]
        request["url"] = url
        if profile.get("model"):
            request["model"] = profile["model"]
    else:
        url = data["url"]
        if not isinstance(url, str) or not URL_RE.fullmatch(url):
            raise RequestError(400, "invalid_request")
        allowed = {_normal(env.get("AGENT_PROVIDER_URL", ""))}
        allowed |= {_normal(p["provider_url"]) for _, p in list_profiles(env) if p.get("provider_url")}
        origins = {o for o in (_origin(u) for u in env.get("H_AGENT_SERVE_PROBE_ORIGINS", "").split())
                   if o}
        if _normal(url) not in allowed - {""} and _origin(url) not in origins:
            raise RequestError(403, "url_not_allowed")
        request["url"] = url
    if "save_profile" in data:
        save = data["save_profile"]
        if (not isinstance(save, dict) or "name" not in save
                or set(save) - {"name", "replace", "accept_window"}
                or any(type(save.get(k, False)) is not bool for k in ("replace", "accept_window"))
                or "model" not in data):
            raise RequestError(400, "invalid_request")
        request["save_profile"] = {"name": _name(save["name"], PROFILE_RE),
                                   "replace": save.get("replace", False),
                                   "accept_window": save.get("accept_window", False)}
    child = {k: v for k, v in env.items() if k != "AGENT_PROVIDER_TOKEN"}
    # The endpoint token goes only to the endpoint it was configured for.
    if env.get("AGENT_PROVIDER_TOKEN") and _normal(url) == env.get("H_AGENT_SERVE_TOKEN_ENDPOINT"):
        child["AGENT_PROVIDER_TOKEN"] = env["AGENT_PROVIDER_TOKEN"]
    argv = [sys.executable, "-I", "-B", str(HERE / "h_agent_manage.py"), "probe"]
    return Launch(argv, child, json.dumps(request).encode())


HOST_ACTIONS = {
    "account.login": ({"provider", "account"}, set(), ("claude", "codex", "grok", "agy")),
    "tui": ({"provider"}, {"profile", "account"}, PROVIDERS),
    "native.fork": ({"provider"}, {"session_id"}, ("claude", "codex", "grok")),
    "native.resume": ({"provider", "session_id"}, set(), ("claude", "codex", "grok")),
}
SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")


def host_request(data):
    """The sealed, validated form of a host request (also checked again at consent)."""
    if not isinstance(data, dict) or not isinstance(data.get("action"), str) \
            or data["action"] not in HOST_ACTIONS:
        raise RequestError(400, "invalid_request")
    required, optional, clis = HOST_ACTIONS[data["action"]]
    keys = set(data) - {"action"}
    if not required <= keys or keys - required - optional or data["provider"] not in clis:
        raise RequestError(400, "invalid_request")
    sealed = {"action": data["action"], "provider": data["provider"]}
    for key, pattern in (("account", ACCOUNT_RE), ("profile", PROFILE_RE), ("session_id", SESSION_ID_RE)):
        if key in data:
            sealed[key] = _name(data[key], pattern)
    return sealed


def _host_request(data, env):
    _require(env, "host")
    sealed = host_request(data)
    if not env.get("H_AGENT_SERVE_HOST_DIR"):
        raise RequestError(503, "host_requests_unavailable")
    argv = [sys.executable, "-I", "-B", str(HERE / "h_agent_manage.py"), "host"]
    return Launch(argv, dict(env), json.dumps(sealed).encode())


def token_endpoint(env):
    """The endpoint AGENT_PROVIDER_TOKEN is meant for, fixed when serve starts:
    AGENT_PROVIDER_URL, else the startup profile's provider_url."""
    if not env.get("AGENT_PROVIDER_TOKEN"):
        return ""
    try:
        local = _local(env, load_profile(env.get("AGENT_LAUNCH_PROFILE") or "default", env))
    except RequestError:
        local = None if not env.get("AGENT_PROVIDER_URL") else (env["AGENT_PROVIDER_URL"], "")
    return _normal(local[0]) if local else ""


def _normal(url):
    """The launcher's base: trailing slashes and one /v1 removed."""
    url = url.rstrip("/")
    if url.endswith("/v1"):
        url = url[:-3].rstrip("/")
    return url


def manage(method, path, data, env):
    if not path.startswith("/api/v1/"):
        return None
    parts = path[len("/api/v1/"):].split("/")
    data = data if isinstance(data, dict) else {}
    route = (method, *parts)
    if route == ("GET", "profiles"):
        return _profiles_route(env)
    if route == ("GET", "accounts"):
        return _accounts_route(env)
    if data and route[:2] in (("POST", "accounts"), ("DELETE", "mcp")):
        # Actions without parameters take an empty body only.
        raise RequestError(400, "invalid_request")
    if len(parts) == 4 and parts[0] == "accounts":
        if (method, parts[3]) == ("POST", "prepare"):
            return _account_action(parts[1], parts[2], "prepare", env)
        if (method, parts[3]) == ("GET", "status"):
            return _account_action(parts[1], parts[2], "status", env)
        return None
    if route == ("POST", "probe"):
        return _probe(data, env)
    if route == ("GET", "mcp"):
        return _mcp_list(env)
    if route == ("GET", "mcp", "templates"):
        return _mcp_templates(env)
    if route == ("POST", "mcp"):
        return _mcp_add(data, env)
    if method == "DELETE" and len(parts) == 2 and parts[0] == "mcp":
        return _mcp_remove(parts[1], env)
    if parts[:3] == ["mcp", "native", "grok"]:
        if method == "GET" and len(parts) == 3:
            return _grok_native("GET", None, env)
        if method == "DELETE" and len(parts) == 4:
            return _grok_native("DELETE", parts[3], env)
        return None
    if route == ("GET", "log"):
        return _log(data, env)
    if route == ("POST", "host-requests"):
        return _host_request(data, env)
    return None
