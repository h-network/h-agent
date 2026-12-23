# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""h-agent serve: start the API for one session, optionally with a
Telegram or web client, and stop both together.

The launcher execs this file as
    python3 -I h_agent_serve_cli.py serve [options] SESSION
    python3 -I h_agent_serve_cli.py serve --requests | --consent ID | --deny ID
"""

from contextlib import ExitStack
import errno
import hashlib
import ipaddress
import os
import re
import secrets
import selectors
import shlex
import shutil
import signal
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

# -I leaves the script's directory off sys.path. The modules are installed
# beside the launcher.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from h_agent_client import load_client, telegram_api_base, validate_name, validate_session

DEFAULT_PORTS = range(8765, 8800)
LOOPBACK = "127.0.0.1"
USAGE = ("usage: h-agent serve [--bind IPv4] [--port N] [--tls-cert FILE --tls-key FILE]\n"
         "                     [--client telegram[:NAME] [--voice|--voice=edge] | web [--web-bind HOST:PORT]]\n"
         "                     [--manage GROUPS] SESSION\n"
         "       h-agent serve --requests | --consent ID | --deny ID\n\n"
         "Pair native clients with h-agent pair SESSION on a running TLS listener.\n"
         "Default: first free port in 8765-8799 on 127.0.0.1. --port N is fixed,\n"
         "or use --port 0 for an OS-assigned port. --bind 0.0.0.0 listens on all\n"
         "IPv4 interfaces. Outside loopback supply both TLS files and a bearer from\n"
         "'h-agent setup serve SESSION' or H_AGENT_SERVE_TOKEN. Use PEM files.\n"
         "Managed clients get a separate temporary credential on loopback.\n\n"
         "Use --client web for a local browser (127.0.0.1:8787 by default).\n"
         "--web-bind takes 127.0.0.1:PORT or [::1]:PORT. Open the private link\n"
         "from the announced file within two minutes.\n\n"
         "Use 'h-agent setup telegram [NAME]' to pair a bot. An explicit name always\n"
         "uses that saved bot. Plain telegram uses the environment pair or the saved default.\n"
         "Use 'h-agent setup voice' for offline Bryce (--voice).\n"
         "Use 'h-agent setup voice edge' for Ryan (--voice=edge or --voice edge SESSION).\n"
         "Microsoft receives spoken text with Ryan. '--voice edge' alone uses Bryce for session edge.\n")
CLIENT_MODULE = "h_ui.surfaces.telegram"
WEB_MODULE = "h_ui.surfaces.web"
UI_REVISION = "07563db20fd78baef672858fb25f1e47b26e7f97"
# The client runs isolated (-I) from an explicit checkout, the pinned
# installation or site-packages, never through cwd or PYTHONPATH.
CLIENT_BOOT = (
    "import importlib.util, runpy, sys\n"
    "root, mode, helpers, name = sys.argv[1:5]\n"
    "del sys.argv[1:]\n"
    "if root: sys.path.insert(0, root)\n"
    "if mode == 'check-voice': name += '.voice'\n"
    "if mode != 'run':\n"
    "    sys.exit(0 if importlib.util.find_spec(name) else 1)\n"
    # An operator-supplied standalone client may expose only its own entry point.
    "if name == 'h_ui.surfaces.telegram' and importlib.util.find_spec(name + '.surface') and importlib.util.find_spec('h_ui.core'):\n"
    "    sys.path.insert(0, helpers)\n"
    "    from h_agent_telegram import main\n"
    "    sys.exit(main())\n"
    "runpy.run_module(name, run_name='__main__', alter_sys=True)\n")
# Secrets for the API and the client never reach the CLI the service runs.
WITHHELD = ("H_AGENT_SERVE_TOKEN", "BACKEND_URL", "BACKEND_TOKEN", "H_UI_WEB_BIND",
            "H_UI_WEB_LAUNCH_TOKEN", "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_API_BASE", "TELEGRAM_VOICE_HELPER", "TELEGRAM_VOICE_DIR")
GROUPS = ("read", "log", "accounts", "probe", "mcp", "host")
# Host settings serve reads from the caller; all other H_AGENT_SERVE_* are its own.
OPERATOR = ("H_AGENT_SERVE_PROBE_ORIGINS",)
GRACE = 5


class Usage(Exception):
    pass


def parse(argv):
    bind = port = client = web_bind = None
    manage, names = [], []
    voice = None
    tls = {}
    edge_index = None
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg in ("-h", "--help"):
            raise SystemExit(sys.stdout.write(USAGE) and 0)
        name, eq, value = arg.partition("=")
        if name in ("--bind", "--port", "--client", "--web-bind", "--manage", "--tls-cert", "--tls-key"):
            if not eq:
                if not args:
                    raise Usage(f"{name} needs a value")
                value = args.pop(0)
            if name in ("--tls-cert", "--tls-key"):
                if not value or name in tls:
                    raise Usage(f"give one file for {name}")
                tls[name] = value
            elif name == "--web-bind":
                match = re.fullmatch(r"(?:127\.0\.0\.1|\[::1\]):([1-9][0-9]{0,4})", value)
                if web_bind is not None or not match or int(match[1]) > 65535:
                    raise Usage("give one --web-bind 127.0.0.1:PORT or [::1]:PORT (1-65535)")
                web_bind = value
            elif name == "--bind":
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
                if value in ("web", "webui"):
                    client = "web"
                    continue
                if kind != "telegram":
                    raise Usage("--client supports telegram[:NAME] or web")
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
    if voice and (not client or client == "web"):
        raise Usage("--voice requires --client telegram[:NAME]")
    if web_bind and client != "web":
        raise Usage("--web-bind requires --client web")
    if client == "web":
        web_bind = web_bind or "127.0.0.1:8787"
    return bind or LOOPBACK, port, client, sorted(set(manage)), names[0], voice, tls, web_bind


def load_tls(options, external):
    """Load both PEM files before binding. Never prompt for an encrypted key."""
    if not options and not external:
        return None, None
    if len(options) != 2:
        raise Usage("TLS requires both --tls-cert FILE and --tls-key FILE")
    cert, key = Path(options["--tls-cert"]), Path(options["--tls-key"])
    try:
        if not cert.is_file() or not key.is_file():
            raise ValueError
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        # Snapshot the chain so the fingerprint always describes the loaded leaf,
        # even if a certificate renewal replaces the original during startup.
        with cert.open("rb") as source:
            pem = source.read(1024 * 1024 + 1)
        if len(pem) > 1024 * 1024:
            raise ValueError
        leaf = re.search(rb"-----BEGIN CERTIFICATE-----.*?-----END CERTIFICATE-----", pem, re.S)
        if not leaf:
            raise ValueError
        der = ssl.PEM_cert_to_DER_cert(leaf.group().decode("ascii"))
        with tempfile.NamedTemporaryFile() as chain:
            chain.write(pem)
            chain.flush()
            context.load_cert_chain(chain.name, str(key), password=lambda: b"")
    except (OSError, ValueError):
        raise Usage("cannot load TLS certificate chain and matching unencrypted PEM key") from None
    return context, hashlib.sha256(der).hexdigest()


def configured_token(session, external):
    from h_agent_client import load_serve_token
    token = os.environ.get("H_AGENT_SERVE_TOKEN")
    if token:
        if not re.fullmatch(r"[!-~]{16,}", token):
            raise Usage("H_AGENT_SERVE_TOKEN must be at least 16 visible ASCII characters")
        return token
    try:
        token = load_serve_token(session)
    except (OSError, ValueError):
        raise Usage("cannot read saved serve token. Check the session name and private file permissions") from None
    if external and not token:
        raise Usage("external access requires a token. Run 'h-agent setup serve SESSION' "
                    "or set H_AGENT_SERVE_TOKEN")
    return token


def listen(session, bind, port, token, env, tls_context, web_bind=None):
    """Keep the sockets we bind. Never probe a port and reopen it later."""
    from h_agent_serve import create_server

    candidates = DEFAULT_PORTS if port is None else (port,)
    for candidate in candidates:
        if port is None and bind in (LOOPBACK, "0.0.0.0") and web_bind == f"{LOOPBACK}:{candidate}":
            continue
        try:
            return create_server(session, candidate, token, env, bind, tls_context)
        except OSError as exc:
            if port is None and exc.errno == errno.EADDRINUSE:
                continue
            raise OSError(f"cannot listen on {bind}:{candidate} ({exc.strerror or exc})") from exc
    raise OSError(f"no free port on {bind} in 8765-8799. Use --port N or --port 0")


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


def web_env(session, bind, token):
    """Keep the browser login, the local backend and the public API independent."""
    from h_agent_account import private_config_dir
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    try:
        validate_session(session)
        with private_config_dir("prepare", "web", session, config=state) as (folder, _):
            env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG") if k in os.environ}
            env.update(XDG_STATE_HOME=str(folder), H_UI_WEB_BIND=bind,
                       H_UI_WEB_LAUNCH_TOKEN=secrets.token_urlsafe(32), BACKEND_TOKEN=token)
            return env
    except (ValueError, OSError):
        raise Usage("check the session name and private web state directory under XDG_STATE_HOME") from None


def bundled_client(client):
    directory = Path(__file__).resolve().parents[1] / "lib" / "h-agent" / "h-ui"
    try:
        fd = os.open(directory / (client + ".ref"), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise Usage("invalid installed h-ui revision file")
            data = os.read(fd, 46)
        finally:
            os.close(fd)
    except FileNotFoundError:
        # Upgrades that skip h-ui may still have the previous fixed package.
        legacy_web = "9eb5e64df854764c34691558f9c925373de3bfee"
        legacy = "3761eaac6b4bff3ec52c41fb58a79c1b558d1a6a"
        revisions = ((UI_REVISION + "-web", legacy_web) if client == "web"
                     else (UI_REVISION, legacy, legacy_web))
        for revision in revisions:
            target = directory / revision
            if target.is_dir() and not target.is_symlink():
                return str(target)
        return ""
    except OSError:
        raise Usage("cannot read the installed h-ui revision") from None
    if not re.fullmatch(rb"[a-f0-9]{40}(?:-web)?\n", data):
        raise Usage("invalid installed h-ui revision")
    target = directory / data[:-1].decode("ascii")
    if target.is_symlink() or not target.is_dir():
        raise Usage("invalid installed h-ui directory")
    return str(target)


def client_command(mode, module=CLIENT_MODULE):
    root = os.environ.get("H_AGENT_UI_PATH", "")
    if root and not (os.path.isabs(root) and os.path.isdir(root)):
        raise Usage("H_AGENT_UI_PATH must be an absolute path to an h-ui checkout")
    if not root:
        root = bundled_client("web" if module == WEB_MODULE else "telegram")
    return [sys.executable, "-I", "-B", "-c", CLIENT_BOOT, root, mode,
            str(Path(__file__).resolve().parent), module]


def client_installed(mode="check", module=CLIENT_MODULE):
    result = subprocess.run(client_command(mode, module), env={"PATH": os.environ.get("PATH", "")},
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return result.returncode == 0


def private_file(value, suffix):
    """Publish only the path and clean up even on a short write."""
    fd, path = tempfile.mkstemp(prefix="h-agent-serve-", suffix=suffix)
    try:
        with os.fdopen(fd, "w") as out:
            out.write(value + "\n")
    except BaseException:
        os.unlink(path)
        raise
    return Path(path)


def web_ready(process, stopping):
    """Read only the expected readiness line, with a deadline even on partial output."""
    remaining = b"READY\n"
    deadline = time.monotonic() + 15
    with process.stdout as stream, selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while remaining and not stopping.is_set() and time.monotonic() < deadline:
            if selector.select(.1):
                part = os.read(stream.fileno(), len(remaining))
                if not part or not remaining.startswith(part):
                    return False
                remaining = remaining[len(part):]
    return not remaining and process.poll() is None and not stopping.is_set()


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
        bind, port, client, manage, session, voice, tls, web_bind = parse(argv)
        external = not ipaddress.IPv4Address(bind).is_loopback
        context, fingerprint = load_tls(tls, external)
        client_token = secrets.token_urlsafe(32) if client else None
        # Plain managed launches need no saved credentials or second socket.
        private_only = client and bind == LOOPBACK and not tls and not os.getenv("H_AGENT_SERVE_TOKEN")
        token = client_token if private_only else configured_token(session, external)
        module = WEB_MODULE if web_bind else CLIENT_MODULE
        label = "Web UI" if web_bind else "Telegram"
        if client and sys.version_info < (3, 10):
            raise Usage("managed clients require Python 3.10 or later")
        if client and not web_bind:
            cenv = client_env(client, client_token)
        if client and not client_installed(module=module):
            install = "install with H_AGENT_INSTALL_UI=web" if web_bind else "install it"
            raise Usage(f"--client {client} needs the h-ui {label} client ({module}): {install}"
                        " or set H_AGENT_UI_PATH to an h-ui checkout")
        if web_bind:
            cenv = web_env(session, web_bind, client_token)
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
    path = link = None
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: stopping.set())
    controls = ExitStack()
    listeners, running = [], []
    process = None
    status = 0
    try:
        try:
            if not token:
                token = secrets.token_urlsafe(32)
                path = private_file(token, ".token")
                print(f"h-agent serve: bearer token in {path} (removed on stop)", file=sys.stderr)
            server = listen(session, bind, port, token, child_env, context, web_bind)
            listeners.append(server)
            if client and not private_only:
                listeners.append(server.loopback_listener(client_token))
        except ValueError as exc:
            print(f"h-agent serve: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"h-agent serve: {exc}", file=sys.stderr)
            return 1
        if fingerprint:
            from h_agent_pair import control_server
            try:
                controls.enter_context(control_server(server, fingerprint))
            except (OSError, ValueError, RecursionError):
                print("h-agent serve: device access unavailable. Check the private pairing "
                      "directory and other TLS listeners for this session.", file=sys.stderr)
        for listener in listeners:
            threading.Thread(target=listener.serve_forever, daemon=True).start()
            running.append(listener)
        port = listeners[0].server_port
        scheme = "https" if context else "http"
        print(f"h-agent serve: session {session} on {scheme}://{bind}:{port}", file=sys.stderr)
        if fingerprint:
            print(f"h-agent serve: TLS leaf certificate SHA-256 {fingerprint}", file=sys.stderr)
        if client:
            cenv["BACKEND_URL"] = f"http://{LOOPBACK}:{listeners[-1].server_port}"
            try:
                process = subprocess.Popen(client_command("run", module), env=cenv, stdin=subprocess.DEVNULL,
                                           stdout=subprocess.PIPE if web_bind else None)
                if web_bind:
                    if not web_ready(process, stopping):
                        if stopping.is_set():
                            return 0
                        print("h-agent serve: web client did not become ready", file=sys.stderr)
                        return 2 if process.poll() == 2 else 1
                    expires = time.monotonic() + 120
                    link = private_file(f"http://{web_bind}/#launch={cenv['H_UI_WEB_LAUNCH_TOKEN']}", ".url")
                    print(f"h-agent serve: single-use web link in {link} (expires in 120 seconds)", file=sys.stderr)
            except OSError:
                print(f"h-agent serve: cannot start the {label} client", file=sys.stderr)
                return 1
        # Until a signal, or the client ends on its own.
        while not stopping.wait(0.2):
            if link and time.monotonic() >= expires:
                link.unlink(missing_ok=True)
                link = None
            if process is not None and process.poll() is not None:
                print(f"h-agent serve: the {label} client exited ({process.returncode}); stopping",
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
        controls.close()
        for secret in (path, link):
            if secret:
                secret.unlink(missing_ok=True)
        if hosts:
            # Pending approvals end with the service.
            shutil.rmtree(hosts, ignore_errors=True)


if __name__ == "__main__":
    if sys.argv[1:2] == ["pair"]:
        from h_agent_pair import main
        sys.exit(main(sys.argv[2:]))
    if sys.argv[1:2] != ["serve"]:
        sys.stderr.write(USAGE)
        sys.exit(2)
    sys.exit(serve(sys.argv[2:]))
