# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""h-agent serve: start the API for one session, optionally with a
Telegram client, and stop both together.

The launcher execs this file as
    python3 -I h_agent_serve_cli.py serve [--bind IPv4] [--port N] [--client telegram[:NAME] [--voice|--voice=edge]] [--manage GROUPS] SESSION
    python3 -I h_agent_serve_cli.py serve --requests | --consent ID | --deny ID
"""

import errno
import ipaddress
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

# -I leaves the script's directory off sys.path. The modules are installed
# beside the launcher.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from h_agent_client import load_client, telegram_api_base, validate_name

DEFAULT_PORTS = range(8765, 8800)
LOOPBACK = "127.0.0.1"
USAGE = ("usage: h-agent serve [--bind IPv4] [--port N] [--client telegram[:NAME] [--voice|--voice=edge]] [--manage GROUPS] SESSION\n"
         "       h-agent serve --requests | --consent ID | --deny ID\n\n"
         "Default: first free port in 8765-8799 on 127.0.0.1. --port N is fixed,\n"
         "or use --port 0 for an OS-assigned port. --bind 0.0.0.0 listens on all\n"
         "IPv4 interfaces. HTTP has no TLS. Protect access to the agent.\n\n"
         "With Telegram the selected port must also be free on 127.0.0.1.\n"
         "Use 'h-agent setup telegram [NAME]' to pair a bot. An explicit name always\n"
         "uses that saved bot. Plain telegram uses the environment pair or the saved default.\n"
         "Use 'h-agent setup voice' for offline Bryce (--voice).\n"
         "Use 'h-agent setup voice edge' for Ryan (--voice=edge or --voice edge SESSION).\n"
         "Microsoft receives spoken text with Ryan. '--voice edge' alone uses Bryce for session edge.\n")
CLIENT_MODULE = "h_ui.surfaces.telegram"
UI_REVISION = "3761eaac6b4bff3ec52c41fb58a79c1b558d1a6a"
# The client runs isolated (-I) from an explicit checkout, the pinned
# installation or site-packages, never through cwd or PYTHONPATH.
CLIENT_BOOT = (
    "import importlib.util, runpy, sys\n"
    "root, mode, helpers = sys.argv[1:4]\n"
    "del sys.argv[1:]\n"
    "if root: sys.path.insert(0, root)\n"
    "name = %r + ('.voice' if mode == 'check-voice' else '')\n"
    "if mode != 'run':\n"
    "    sys.exit(0 if importlib.util.find_spec(name) else 1)\n"
    # An operator-supplied standalone client may expose only its own entry point.
    "if importlib.util.find_spec(name + '.surface') and importlib.util.find_spec('h_ui.core'):\n"
    "    sys.path.insert(0, helpers)\n"
    "    from h_agent_telegram import main\n"
    "    sys.exit(main())\n"
    "runpy.run_module(%r, run_name='__main__', alter_sys=True)\n" % (CLIENT_MODULE, CLIENT_MODULE))
# Secrets for the API and the client never reach the CLI the service runs.
WITHHELD = ("H_AGENT_SERVE_TOKEN", "BACKEND_URL", "BACKEND_TOKEN", "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_API_BASE", "TELEGRAM_VOICE_HELPER", "TELEGRAM_VOICE_DIR")
GROUPS = ("read", "log", "accounts", "probe", "mcp", "host")
# Host settings serve reads from the caller; all other H_AGENT_SERVE_* are its own.
OPERATOR = ("H_AGENT_SERVE_PROBE_ORIGINS",)
GRACE = 5


class Usage(Exception):
    pass


def parse(argv):
    bind = port = client = None
    manage, names = [], []
    voice = None
    edge_index = None
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg in ("-h", "--help"):
            raise SystemExit(sys.stdout.write(USAGE) and 0)
        name, eq, value = arg.partition("=")
        if name in ("--bind", "--port", "--client", "--manage"):
            if not eq:
                if not args:
                    raise Usage(f"{name} needs a value")
                value = args.pop(0)
            if name == "--bind":
                if bind is not None:
                    raise Usage("give only one --bind")
                try:
                    address = ipaddress.IPv4Address(value)
                except ValueError:
                    raise Usage("--bind needs an IPv4 address") from None
                # Some systems treat the limited broadcast address as a wildcard.
                if str(address) != value or address.is_multicast or address.is_reserved:
                    raise Usage("--bind needs a unicast IPv4 address or 0.0.0.0")
                bind = value
            elif name == "--port":
                if not re.fullmatch(r"[0-9]{1,5}", value) or int(value) > 65535:
                    raise Usage("--port must be 0 to 65535")
                port = int(value)
            elif name == "--manage":
                manage = value.split(",") if value else []
                if not manage or any(g not in GROUPS for g in manage):
                    raise Usage("--manage takes a comma-separated list of " + ",".join(GROUPS))
            else:
                if client is not None:
                    raise Usage("give only one --client")
                kind, separator, label = value.partition(":")
                if kind != "telegram":
                    raise Usage("--client supports only telegram[:NAME]")
                if separator:
                    try:
                        validate_name(label)
                    except ValueError as exc:
                        raise Usage(str(exc)) from None
                client = value
        elif arg in ("--voice", "--voice=edge"):
            if voice is not None:
                raise Usage("choose only one of --voice or --voice=edge")
            voice = arg
            if arg == "--voice" and args[:1] == ["edge"]:
                edge_index = len(names)
        elif arg.startswith("-"):
            raise Usage(f"unknown option {arg}")
        else:
            names.append(arg)
    # A lone "edge" is an existing offline session name. Count positionals
    # after parsing so an option value cannot accidentally enable online voice.
    if edge_index is not None and len(names) == 2:
        names.pop(edge_index)
        voice = "--voice=edge"
    if len(names) != 1:
        raise Usage("give exactly one SESSION")
    if voice and not client:
        raise Usage("--voice requires --client telegram[:NAME]")
    return bind or LOOPBACK, port, client, sorted(set(manage)), names[0], voice


def listen(session, bind, port, token, env, client):
    """Keep the sockets we bind. Never probe a port and reopen it later."""
    from h_agent_serve import create_server

    candidates = DEFAULT_PORTS if port is None else (port,)
    needs_loopback = client and bind not in (LOOPBACK, "0.0.0.0")
    for candidate in candidates:
        listeners = []
        endpoint = f"{bind}:{candidate}"
        try:
            server = create_server(session, candidate, token, env, bind)
            listeners.append(server)
            # h-ui requires 127.0.0.1. Reserve both addresses before startup.
            if needs_loopback:
                endpoint = f"{LOOPBACK}:{server.server_port} for Telegram"
                listeners.append(server.loopback_listener())
            return listeners
        except OSError as exc:
            for listener in listeners:
                listener.server_close()
            if port is None and exc.errno == errno.EADDRINUSE:
                continue
            raise OSError(f"cannot listen on {endpoint} ({exc.strerror or exc})") from exc
    addresses = f"{bind} and {LOOPBACK}" if needs_loopback else bind
    raise OSError(f"no free port on {addresses} in 8765-8799. Use --port N or --port 0")


def client_env(client, token):
    """The Telegram client's minimal environment, checked before binding."""
    kind, separator, label = client.partition(":")
    label = label or "default"
    try:
        api = telegram_api_base()
        # Never combine a saved token with a chat ID inherited from another bot.
        if not separator and any(k in os.environ for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_IDS")):
            bot = os.environ.get("TELEGRAM_BOT_TOKEN")
            chats = os.environ.get("TELEGRAM_ALLOWED_CHAT_IDS", "")
            if not bot or not re.fullmatch(r"[1-9][0-9]{0,19}", chats):
                raise Usage("set both TELEGRAM_BOT_TOKEN and one positive TELEGRAM_ALLOWED_CHAT_IDS value, "
                            "or unset both to use the saved default")
        else:
            data = load_client(kind, label)
            bot, chats = data["bot_token"], str(data["allowed_chat_id"])
    except FileNotFoundError:
        raise Usage(f"no saved {kind} client '{label}'. Run 'h-agent setup {kind} {label}'") from None
    except ValueError as exc:
        raise Usage(str(exc)) from None
    except OSError:
        raise Usage(f"cannot read {kind} client '{label}'. Check file ownership and permissions "
                    "(0600 file, 0700 client directories)") from None
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "XDG_STATE_HOME") if k in os.environ}
    env.update(BACKEND_TOKEN=token, TELEGRAM_BOT_TOKEN=bot, TELEGRAM_ALLOWED_CHAT_IDS=chats)
    if api is not None:
        env["TELEGRAM_API_BASE"] = api
    return env


def client_command(mode):
    root = os.environ.get("H_AGENT_UI_PATH", "")
    if root and not (os.path.isabs(root) and os.path.isdir(root)):
        raise Usage("H_AGENT_UI_PATH must be an absolute path to an h-ui checkout")
    if not root:
        bundled = Path(__file__).resolve().parents[1] / "lib" / "h-agent" / "h-ui" / UI_REVISION
        if bundled.is_dir():
            root = str(bundled)
    return [sys.executable, "-I", "-B", "-c", CLIENT_BOOT, root, mode, str(Path(__file__).resolve().parent)]


def client_installed(mode="check"):
    result = subprocess.run(client_command(mode), env={"PATH": os.environ.get("PATH", "")},
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


def token_file():
    """A temporary bearer in an owner-only file; only its path is printed."""
    token = secrets.token_urlsafe(32)
    fd, path = tempfile.mkstemp(prefix="h-agent-serve-", suffix=".token")
    with os.fdopen(fd, "w") as out:
        out.write(token + "\n")
    return token, path


def stop(process):
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(GRACE)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def service_env(session, manage):
    """The service's environment: the caller's, without its secrets or any
    H_AGENT_SERVE_* value it supplied, plus the controls set here."""
    from h_agent_serve_options import token_endpoint
    env = {k: v for k, v in os.environ.items()
           if k not in WITHHELD and (k in OPERATOR or not k.startswith(("H_AGENT_SERVE_", "_H_AGENT_")))}
    # Runs carry a label so the log route can show only this agent's entries.
    env.setdefault("AGENT_NAME", "serve-" + session)
    env["H_AGENT_SERVE_SESSION"] = session
    env["H_AGENT_SERVE_MANAGE"] = ",".join(manage)
    endpoint = token_endpoint(os.environ)
    if endpoint:
        env["H_AGENT_SERVE_TOKEN_ENDPOINT"] = endpoint
    return env


def host_dir():
    """A private directory for this service's host requests."""
    from h_agent_manage import host_base
    base = host_base()
    old = os.umask(0o077)
    try:
        base.mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix=f"{os.getpid()}.", dir=base)
    finally:
        os.umask(old)


def requests_command(argv):
    """--requests, --consent ID and --deny ID for the local operator."""
    from h_agent_manage import ID_RE, host_argv, pending_requests, summary
    action = argv[0].partition("=")[0]
    ident = argv[0].partition("=")[2] or (argv[1] if len(argv) > 1 else "")
    if action == "--requests":
        if len(argv) != 1:
            raise Usage("--requests takes no arguments")
        found = pending_requests()
        for path, record in found:
            left = int(record["expires"] - time.time())
            print(f"{record['id']}  {summary(record['request'])}  (expires in {left}s)")
        if not found:
            print("no pending host requests")
        return 0
    if len(argv) != (1 if "=" in argv[0] else 2) or not ID_RE.fullmatch(ident):
        raise Usage(f"{action} needs one request ID from --requests")
    match = [(p, r) for p, r in pending_requests() if r["id"] == ident]
    if not match:
        print(f"h-agent serve: no pending request {ident}", file=sys.stderr)
        return 1
    path, record = match[0]
    base = str(path)[:-len(".pending")]
    if action == "--deny":
        try:
            os.rename(path, base + ".denied")
        except FileNotFoundError:
            print("h-agent serve: the request is no longer pending", file=sys.stderr)
            return 1
        print(f"denied {ident}")
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise Usage("--consent needs an interactive terminal")
    sealed = record["request"]
    argv_run, extra = host_argv(sealed)
    shown = " ".join(f"{k}={shlex.quote(v)}" for k, v in extra.items())
    print(f"Request {ident}: {summary(sealed)}")
    print(f"  runs here, in {os.getcwd()}, as {shown + ' ' if shown else ''}"
          f"{shlex.join(['h-agent', *argv_run[1:]])}")
    print("  with this shell's environment (account roots, launch profile and endpoint settings)")
    try:
        answer = input("Hand it to this terminal now? [y/N] ").strip().lower()
    except EOFError:
        answer = ""
    if answer not in ("y", "yes"):
        print("Not run; the request stays pending until it expires or is denied.")
        return 1
    # Expiry and cancellation are checked again after the answer: the rename
    # fails once the service has withdrawn the request.
    if record["expires"] <= time.time():
        print("h-agent serve: the request expired", file=sys.stderr)
        return 1
    try:
        os.rename(path, base + ".claimed")
    except FileNotFoundError:
        print("h-agent serve: the request was withdrawn", file=sys.stderr)
        return 1
    env = {k: v for k, v in os.environ.items()
           if k not in WITHHELD and not k.startswith(("H_AGENT_SERVE_", "_H_AGENT_"))}
    env.update(extra)
    os.execve(argv_run[0], argv_run, env)


def serve(argv):
    if argv and argv[0].partition("=")[0] in ("--requests", "--consent", "--deny"):
        try:
            return requests_command(argv)
        except Usage as exc:
            print(f"h-agent serve: {exc}", file=sys.stderr)
            return 2
    try:
        bind, port, client, manage, session, voice = parse(argv)
        token = os.environ.get("H_AGENT_SERVE_TOKEN", "")
        if token and (len(token) < 16 or re.search(r"[\s\x00-\x1f\x7f]", token)):
            raise Usage("H_AGENT_SERVE_TOKEN must be at least 16 visible characters")
        cenv = client_env(client, token) if client else None
        if client and sys.version_info < (3, 10):
            raise Usage("--client telegram requires Python 3.10 or later")
        if client and not client_installed():
            raise Usage(f"--client telegram needs the h-ui Telegram client ({CLIENT_MODULE}): install it"
                        " or set H_AGENT_UI_PATH to an h-ui checkout")
        if voice:
            import h_agent_voice
            edge = voice == "--voice=edge"
            bundle = h_agent_voice.directory(edge=edge)
            if not h_agent_voice.ready(bundle):
                setup = "voice edge" if edge else "voice"
                raise Usage(f"run 'h-agent setup {setup}' before using {voice}")
            if not client_installed("check-voice"):
                raise Usage(f"{voice} needs an h-ui client with voice support. Check H_AGENT_UI_PATH.")
            if edge:
                print("h-agent serve: Edge sends spoken reply text to Microsoft.", file=sys.stderr)
            cenv["TELEGRAM_VOICE_HELPER"] = str(Path(h_agent_voice.__file__).resolve())
            cenv["TELEGRAM_VOICE_DIR"] = str(bundle)
    except Usage as exc:
        print(f"h-agent serve: {exc}", file=sys.stderr)
        return 2
    child_env = service_env(session, manage)
    hosts = None
    if "host" in manage:
        try:
            hosts = child_env["H_AGENT_SERVE_HOST_DIR"] = host_dir()
        except OSError:
            print("h-agent serve: cannot create the host request directory", file=sys.stderr)
            return 1
    path = None
    if not token:
        token, path = token_file()
        print(f"h-agent serve: bearer token in {path} (removed on stop)", file=sys.stderr)
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: stopping.set())
    listeners, running = [], []
    process = None
    status = 0
    try:
        try:
            listeners = listen(session, bind, port, token, child_env, client)
        except ValueError as exc:
            print(f"h-agent serve: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"h-agent serve: {exc}", file=sys.stderr)
            return 1
        for listener in listeners:
            threading.Thread(target=listener.serve_forever, daemon=True).start()
            running.append(listener)
        port = listeners[0].server_port
        print(f"h-agent serve: session {session} on http://{bind}:{port}", file=sys.stderr)
        if not ipaddress.IPv4Address(bind).is_loopback:
            print("h-agent serve: non-loopback HTTP has no TLS. Protect the bearer and restrict network access.",
                  file=sys.stderr)
        if client:
            backend = f"http://{LOOPBACK}:{port}"
            if len(listeners) > 1:
                print(f"h-agent serve: also listening on {backend} for Telegram", file=sys.stderr)
            cenv.update(BACKEND_URL=backend, BACKEND_TOKEN=token)
            try:
                process = subprocess.Popen(client_command("run"), env=cenv, stdin=subprocess.DEVNULL)
            except OSError:
                print("h-agent serve: cannot start the Telegram client", file=sys.stderr)
                return 1
        # Until a signal, or the client ends on its own.
        while not stopping.wait(0.2):
            if process is not None and process.poll() is not None:
                print(f"h-agent serve: the Telegram client exited ({process.returncode}); stopping",
                      file=sys.stderr)
                status = 1
                break
        return status
    finally:
        stop(process)
        for listener in reversed(running):
            listener.shutdown()
        for listener in reversed(listeners):
            listener.server_close()
        if path:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
        if hosts:
            # Pending approvals end with the service.
            shutil.rmtree(hosts, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1:2] != ["serve"]:
        sys.stderr.write(USAGE)
        sys.exit(2)
    sys.exit(serve(sys.argv[2:]))
