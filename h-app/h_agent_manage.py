# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Long h-agent serve management jobs, and the local side of host requests.

h-agent serve starts the jobs as
    python3 -I -B h_agent_manage.py probe|host   (one JSON request on stdin)
and each prints JSON Lines in the run framing: run.started, action.progress
events, then one of run.completed, run.failed or run.cancelled. SIGTERM
cancels.

A host request waits for a local operator: 'h-agent serve --requests',
'--consent ID' or '--deny ID' act on the sealed request files, never on text
sent over HTTP. The worker holds a lock on its request while it waits, so a
request whose job has gone cannot be approved.
"""

import fcntl
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import h_agent_serve_options as options  # noqa: E402

LAUNCHER = options.LAUNCHER
CONSENT_SECONDS = 120
POLL = 0.5
ID_RE = re.compile(r"[0-9a-f]{16}")
ROUTE_RE = re.compile(r"^\s+(claude|codex|grok|agy)\s+(OK|FAILED|SKIPPED)\s+(.*)$")


class Cancel(Exception):
    pass


class Job:
    def __init__(self, action):
        self.action = action
        self.run_id = secrets.token_hex(16)
        self.sequence = 0
        self.cancelled = self.finished = False
        signal.signal(signal.SIGTERM, self._cancel)
        signal.signal(signal.SIGINT, self._cancel)

    def _cancel(self, *_):
        if not self.finished and not self.cancelled:
            self.cancelled = True
            raise Cancel

    def emit(self, kind, **fields):
        if self.finished:
            return
        self.finished = kind in ("run.completed", "run.failed", "run.cancelled")
        self.sequence += 1
        event = {"run_id": self.run_id, "provider": "h-agent", "action": self.action,
                 "sequence": self.sequence, "type": kind, **fields}
        sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
        sys.stdout.flush()

    def done(self, result):
        self.emit("run.completed", status="completed", result=result)

    def fail(self, code, message, result=None):
        extra = {"result": result} if result is not None else {}
        self.emit("run.failed", status="failed", error={"code": code, "message": message}, **extra)


def _clean_env():
    return options.clean_env(os.environ)


# Probe.

def _window(url, model, token):
    """max_model_len the endpoint advertises for model, read without redirects."""
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None
    request = urllib.request.Request(url + "/v1/models")
    if token:
        request.add_header("Authorization", "Bearer " + token)
    opener = urllib.request.build_opener(NoRedirect, urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=10) as response:
            data = json.loads(response.read(4 * 1024 * 1024))
    except (OSError, ValueError, urllib.error.URLError):
        return None
    for entry in data.get("data") or [] if isinstance(data, dict) else []:
        if isinstance(entry, dict) and entry.get("id") == model:
            value = entry.get("max_model_len")
            if type(value) is int and 0 < value <= 999999999:
                return value
    return None


def save_profile(name, url, model, window, replace):
    """The launcher's save rules without a terminal: new names are linked into
    place, an existing profile is replaced only on request, never a link."""
    config = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    folder = config / "h-agent" / "profiles"
    old = os.umask(0o077)
    try:
        folder.mkdir(parents=True, exist_ok=True)
        fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    finally:
        os.umask(old)
    target = name + ".json"
    try:
        try:
            info = os.stat(target, dir_fd=fd, follow_symlinks=False)
        except FileNotFoundError:
            info = None
        if info is not None and not stat.S_ISREG(info.st_mode):
            return "save_failed"
        if info is not None and not replace:
            return "profile_exists"
        body = {"provider_url": url, "model": model}
        if window:
            body["context_window"] = window
        staged = ".profile." + secrets.token_hex(6)
        out = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(out, "w") as handle:
                json.dump(body, handle, indent=2)
                handle.write("\n")
            if info is not None:
                os.replace(staged, target, src_dir_fd=fd, dst_dir_fd=fd)
            else:
                try:
                    os.link(staged, target, src_dir_fd=fd, dst_dir_fd=fd, follow_symlinks=False)
                except FileExistsError:
                    return "profile_exists"
        finally:
            try:
                os.unlink(staged, dir_fd=fd)
            except FileNotFoundError:
                pass
    finally:
        os.close(fd)
    return None


def probe(job, request):
    env = _clean_env()
    argv = [LAUNCHER, "probeProvider"]
    if "cli" in request:
        argv += ["--cli", request["cli"]]
    argv.append(request["url"])
    if "model" in request:
        argv.append(request["model"])
    process = subprocess.Popen(argv, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True, start_new_session=True)
    models, routes, model, listing, error = [], {}, None, False, None

    def listed():
        # The served models, also when the requested one is not among them.
        nonlocal listing
        if listing:
            listing = False
            job.emit("action.progress", step="models", models=models, source=source)
    try:
        for line in process.stdout:
            line = line.rstrip("\n")
            if line.startswith("serves (from "):
                listing, source = True, line[len("serves (from "):].rstrip("):")
                continue
            elif listing and line.startswith("  "):
                models.append(line.strip())
                continue
            listed()
            if line.startswith("checks for "):
                model = line[len("checks for "):].rstrip(":")
            elif ROUTE_RE.match(line):
                cli, outcome, detail = ROUTE_RE.match(line).groups()
                routes[cli] = outcome
                job.emit("action.progress", step="route", cli=cli, outcome=outcome, detail=detail)
            elif "is not served by this endpoint" in line:
                error = "model_not_served"
            elif line.startswith("NOT USABLE"):
                error = "not_usable"
        code = process.wait()
        listed()
    except Cancel:
        # The whole group, curl included.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        process.wait()
        raise
    if code != 0:
        code_name = error or ("invalid_request" if code == 2 else "not_usable")
        return job.fail(code_name, "The endpoint check did not pass.")
    result = {"model": model, "routes": routes, "saved": None}
    save = request.get("save_profile")
    if save:
        url = options._normal(request["url"])
        window = _window(url, model, env.get("AGENT_PROVIDER_TOKEN")) if save["accept_window"] else None
        failure = save_profile(save["name"], url, model, window, save["replace"])
        if failure:
            return job.fail(failure, "The profile was not saved.", result=result)
        result["saved"] = {"profile": save["name"], "context_window": window}
    job.done(result)


# Host requests.

def host_base(env=None):
    env = os.environ if env is None else env
    state = env.get("XDG_STATE_HOME") or str(Path(env.get("HOME", "/nonexistent")) / ".local/state")
    return Path(state) / "h-agent" / "serve-host"


def private_dir(path):
    """True for a directory owned by this user with mode 0700, not a link."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and stat.S_IMODE(info.st_mode) == 0o700)


def summary(sealed):
    who = f"account '{sealed.get('account', 'default')}'"
    text = {"account.login": f"{sealed['provider']} sign-in for {who}",
            "tui": f"interactive {sealed['provider']} session with {who}",
            "native.fork": f"{sealed['provider']} fork of " + (sealed.get("session_id") or "its latest session"),
            "native.resume": f"{sealed['provider']} resume of session {sealed.get('session_id')}"}
    out = text[sealed["action"]]
    if "profile" in sealed:
        out += f", launch profile '{sealed['profile']}'"
    return out


def host_argv(sealed):
    """The typed command for a sealed request; never parsed from text."""
    cli = sealed["provider"]
    env = {}
    if sealed["action"] == "account.login":
        return [LAUNCHER, "account", "login", cli, sealed["account"]], env
    if sealed["action"] == "tui":
        if "profile" in sealed:
            env["AGENT_LAUNCH_PROFILE"] = sealed["profile"]
        if "account" in sealed:
            env["AGENT_ACCOUNT"] = sealed["account"]
        return [LAUNCHER, cli], env
    if sealed["action"] == "native.fork":
        return [LAUNCHER, "fork", cli] + ([sealed["session_id"]] if "session_id" in sealed else []), env
    resume = {"claude": ["--resume"], "grok": ["--resume"], "codex": ["resume"]}[cli]
    return [LAUNCHER, cli, *resume, sealed["session_id"]], env


def host(job, data):
    sealed = options.host_request(data)
    folder = Path(os.environ.get("H_AGENT_SERVE_HOST_DIR", ""))
    if not folder.is_absolute() or not private_dir(folder):
        return job.fail("host_requests_unavailable", "The host request directory is missing or unsafe.")
    request_id = secrets.token_hex(8)
    expires = time.time() + CONSENT_SECONDS
    base = folder / request_id
    pending = Path(f"{base}.pending")
    lock = os.open(f"{base}.lock", os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        fd = os.open(pending, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w") as handle:
            json.dump({"id": request_id, "request": sealed, "expires": expires}, handle)
        job.emit("action.progress", state="pending_consent", request_id=request_id,
                 expires_in=CONSENT_SECONDS, summary=summary(sealed))
        try:
            # Keep polling in a separate frame. On CPython 3.14 a signal at
            # a loop back edge can bypass the same frame's finally block.
            state = _wait_for_decision(pending, base, expires)
            if state == "claimed":
                return job.done({"request_id": request_id, "handed_off": True})
            if state == "denied":
                return job.fail("consent_denied", "The local operator declined.")
            return job.fail("consent_expired", "No local decision within the time limit.")
        except Cancel:
            if _withdraw(pending, base) or not Path(f"{base}.claimed").exists():
                raise
            # Already handed off: the service does not stop the local command.
            job.emit("run.cancelled", status="cancelled",
                     detail="handed to the local terminal before the cancel; the local command was not stopped")
            raise SystemExit(0) from None
    finally:
        for suffix in ("pending", "claimed", "denied", "withdrawn"):
            try:
                os.unlink(f"{base}.{suffix}")
            except FileNotFoundError:
                pass
        os.unlink(f"{base}.lock")
        os.close(lock)


def _wait_for_decision(pending, base, expires):
    while True:
        for state in ("claimed", "denied"):
            if Path(f"{base}.{state}").exists():
                return state
        if time.time() >= expires:
            # Withdraw first, so a late consent finds nothing to claim.
            if _withdraw(pending, base):
                return "expired"
            continue
        time.sleep(POLL)


def _withdraw(pending, base):
    try:
        os.rename(pending, f"{base}.withdrawn")
        return True
    except FileNotFoundError:
        return False


def pending_requests(base=None):
    """(path, record) for requests whose job still waits."""
    out = []
    base = base or host_base()
    if not private_dir(base):
        return out
    for folder in sorted(base.iterdir()):
        if not private_dir(folder):
            continue
        for path in sorted(folder.glob("*.pending")):
            record = _read_pending(path)
            if record and record["expires"] > time.time() and _waiting(path):
                out.append((path, record))
    return out


def _read_pending(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd) as handle:
            info = os.fstat(handle.fileno())
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                return None
            record = json.load(handle)
        record["request"] = options.host_request(record["request"])
        if record["id"] != path.name[:-len(".pending")] or not ID_RE.fullmatch(record["id"]):
            return None
        float(record["expires"])
        return record
    except (OSError, ValueError, KeyError, TypeError, options.RequestError):
        return None


def _waiting(path):
    """True while the job that wrote path holds its lock."""
    try:
        fd = os.open(str(path)[:-len(".pending")] + ".lock", os.O_RDONLY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except OSError:
        return True
    finally:
        os.close(fd)


def main(argv):
    if len(argv) != 1 or argv[0] not in ("probe", "host"):
        sys.stderr.write("usage: h_agent_manage.py probe|host < request.json\n")
        return 2
    job = Job(argv[0])
    try:
        data = json.loads(sys.stdin.buffer.read(65536))
        job.emit("run.started")
        if argv[0] == "probe":
            probe(job, data)
        else:
            host(job, data)
    except Cancel:
        job.emit("run.cancelled", status="cancelled")
    except (ValueError, options.RequestError):
        if job.sequence == 0:
            job.emit("run.started")
        job.fail("invalid_request", "The request is not valid.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
