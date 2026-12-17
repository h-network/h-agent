# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Live smoke check for a local vLLM or Ollama endpoint.

Each selected vendor runs `h-agent run VENDOR --stream` in a sterile temporary HOME and git
directory. The only provider settings are AGENT_PROVIDER_URL, AGENT_PROVIDER_MODEL and the
optional AGENT_PROVIDER_TOKEN. A vendor passes only if the run completed, made no tool call and
returned a fresh random marker exactly. One JSON line per vendor goes to stdout. It holds
vendor, outcome, a sanitized failure code, timing and the vendor's native usage, and never the
endpoint, model, token, prompt, response or marker. Exit 0 means every selected vendor passed.
"""
import argparse
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
LAUNCHER = HERE.parent / "h-app/h-agent"
VENDORS = ("claude", "codex", "grok")
TERMINAL = ("run.completed", "run.failed", "run.cancelled")


class Usage(Exception):
    pass


def root(endpoint):
    """Return a server root and the host to exempt from the disabled proxy."""
    try:
        url = urlsplit(endpoint or "")
        url.port
    except ValueError:
        raise Usage("invalid endpoint") from None
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.path.rstrip("/") not in ("", "/v1") or url.query or url.fragment):
        raise Usage("use an HTTP(S) server root or /v1 URL without credentials, path or query")
    return f"{url.scheme}://{url.netloc}", url.hostname


def discover(server, timeout=15, *, token=None):
    """Return the one model id the server lists; refuse zero or several."""
    url = urlsplit(server)
    protocol = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = protocol(url.hostname, url.port, timeout=timeout)
    try:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        conn.request("GET", "/v1/models", headers=headers)
        response = conn.getresponse()
        if response.status != 200:
            raise Usage(f"model discovery returned HTTP {response.status}")
        body = json.load(response)
        models = body.get("data") if isinstance(body, dict) else None
    except (OSError, ValueError, http.client.HTTPException):
        raise Usage("model discovery failed") from None
    finally:
        conn.close()
    ids = [m.get("id") for m in models if isinstance(m, dict)] if isinstance(models, list) else []
    if len(ids) != 1 or not isinstance(ids[0], str) or not ids[0]:
        raise Usage("model discovery needs exactly one served model; pass --model")
    return ids[0]


def environment(vendor, binary, home, server, host, model, token):
    env = dict(HOME=str(home), LANG="C.UTF-8", LC_ALL="C", TZ="UTC", SHELL="/bin/bash",
               PATH=f"{Path(binary).absolute().parent}:/usr/local/bin:/usr/bin:/bin",
               TERM="dumb", NO_COLOR="1", XDG_CONFIG_HOME=str(home / ".config"),
               XDG_CACHE_HOME=str(home / ".cache"), AGENT_SKIP_PERMISSIONS="0",
               AGENT_MCP="0", AGENT_CAPTURE="0", DISABLE_AUTOUPDATER="1",
               # Anything not exempted below fails fast instead of leaving the host.
               HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
               NO_PROXY=f"localhost,127.0.0.1,{host}",
               AGENT_PROVIDER_URL=server, AGENT_PROVIDER_MODEL=model)
    if token:
        env["AGENT_PROVIDER_TOKEN"] = token
    if vendor == "claude":
        env.update(AGENT_CLAUDE_TOOLS="none", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
                   CLAUDE_CODE_MAX_OUTPUT_TOKENS="1024")
    return env


def check(vendor, launcher, server, host, model, token, timeout):
    result = dict(vendor=vendor, passed=False, code=None, tools=None, ms=None, usage=None)
    binary = shutil.which(vendor)
    if not binary:
        return dict(result, code="cli_missing")
    marker = "mk-" + secrets.token_hex(8)
    prompt = f"Use no tools. Reply with only this token and nothing else: {marker}"
    with tempfile.TemporaryDirectory() as tmp:
        home, work = Path(tmp) / "home", Path(tmp) / "work"
        home.mkdir()
        work.mkdir()
        try:
            subprocess.run(["git", "init", "-q", str(work)], check=True, capture_output=True,
                           env=dict(PATH="/usr/bin:/bin:/usr/local/bin", HOME=str(home)))
        except (OSError, subprocess.CalledProcessError):
            return dict(result, code="git_unavailable")
        env = environment(vendor, binary, home, server, host, model, token)
        start = time.monotonic()
        try:
            proc = subprocess.Popen([str(launcher), "run", vendor, "--stream", "-"], cwd=work, env=env,
                                    text=True, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError:
            return dict(result, code="launcher_unavailable")
        try:
            out, _ = proc.communicate(prompt, timeout=timeout)
        except subprocess.TimeoutExpired:
            # Let h-agent terminate the vendor's separate process group.
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
                proc.communicate()
            return dict(result, code="timeout", ms=round(1000 * (time.monotonic() - start)))
        result["ms"] = round(1000 * (time.monotonic() - start))
    events = []
    for line in out.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            return dict(result, code="invalid_output")
        if isinstance(event, dict):
            events.append(event)
    terminal = [e for e in events if e.get("type") in TERMINAL]
    result["tools"] = sum(e.get("type") == "tool.started" for e in events)
    if len(terminal) != 1:
        return dict(result, code="no_single_terminal")
    done = terminal[0]
    usage = done.get("usage")
    result["usage"] = usage if isinstance(usage, dict) else None
    error = done.get("error")
    code = error.get("code") if isinstance(error, dict) else None
    if done.get("type") != "run.completed" or done.get("status") != "completed":
        return dict(result, code=code if isinstance(code, str) and code.isidentifier() else "not_completed")
    if proc.returncode:
        return dict(result, code="exit_mismatch")
    if result["tools"]:
        return dict(result, code="tool_used")
    response = done.get("response")
    if not isinstance(response, str) or response.strip() != marker:
        return dict(result, code="marker_mismatch")
    return dict(result, passed=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--endpoint", default=os.environ.get("AGENT_PROVIDER_URL"),
                        help="server root or /v1 URL (default: AGENT_PROVIDER_URL)")
    parser.add_argument("--model", default=os.environ.get("AGENT_PROVIDER_MODEL"),
                        help="served model id (default: AGENT_PROVIDER_MODEL)")
    parser.add_argument("--discover", action="store_true", help="read the model id from /v1/models")
    parser.add_argument("--vendors", nargs="+", choices=VENDORS, default=list(VENDORS))
    parser.add_argument("--launcher", type=Path, default=LAUNCHER)
    parser.add_argument("--timeout", type=int, default=90, help="seconds per vendor")
    args = parser.parse_args(argv)
    token = os.environ.get("AGENT_PROVIDER_TOKEN") or None
    try:
        server, host = root(args.endpoint)
        if args.discover and args.model:
            raise Usage("use either --model or --discover")
        model = discover(server, token=token) if args.discover else args.model
        if not model:
            raise Usage("set --model or AGENT_PROVIDER_MODEL, or pass --discover")
        if not args.launcher.is_file():
            raise Usage("launcher not found")
        if not 1 <= args.timeout <= 600:
            raise Usage("--timeout must be 1-600")
    except Usage as exc:
        print(f"local_smoke: {exc}", file=sys.stderr)
        return 2
    ok = True
    for vendor in dict.fromkeys(args.vendors):
        row = check(vendor, args.launcher.resolve(), args.endpoint, host, model, token, args.timeout)
        ok &= row["passed"]
        print(json.dumps(row, separators=(",", ":")), flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
