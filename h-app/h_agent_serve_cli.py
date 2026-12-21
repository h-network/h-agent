# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""h-agent serve: start the loopback API for one session, optionally with a
Telegram client, and stop both together.

The launcher execs this file as
    python3 -I h_agent_serve_cli.py serve [--port N] [--client telegram] SESSION
"""

import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import threading

# -I leaves the script's directory off sys.path. The modules are installed
# beside the launcher.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

USAGE = "usage: h-agent serve [--port N] [--client telegram] SESSION\n"
CLIENT_MODULE = "h_ui.surfaces.telegram_fixed"
# The client runs isolated (-I): it is found only in the interpreter's own
# site-packages or in an h-ui checkout the operator names in H_AGENT_UI_PATH,
# never through the caller's cwd or PYTHONPATH.
CLIENT_BOOT = (
    "import importlib.util, runpy, sys\n"
    "root, check = sys.argv[1], sys.argv[2] == 'check'\n"
    "del sys.argv[1:]\n"
    "if root: sys.path.insert(0, root)\n"
    "if check: sys.exit(0 if importlib.util.find_spec(%r) else 1)\n"
    "runpy.run_module(%r, run_name='__main__', alter_sys=True)\n" % (CLIENT_MODULE, CLIENT_MODULE))
# Secrets for the API and the client never reach the CLI the service runs.
WITHHELD = ("H_AGENT_SERVE_TOKEN", "BACKEND_URL", "BACKEND_TOKEN", "TELEGRAM_BOT_TOKEN",
            "TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_API_BASE")
GRACE = 5


class Usage(Exception):
    pass


def parse(argv):
    port, client, names = 0, None, []
    args = list(argv)
    while args:
        arg = args.pop(0)
        if arg in ("-h", "--help"):
            raise SystemExit(sys.stdout.write(USAGE) and 0)
        name, eq, value = arg.partition("=")
        if name in ("--port", "--client"):
            if not eq:
                if not args:
                    raise Usage(f"{name} needs a value")
                value = args.pop(0)
            if name == "--port":
                if not re.fullmatch(r"[0-9]{1,5}", value) or int(value) > 65535:
                    raise Usage("--port must be 0 to 65535")
                port = int(value)
            elif value != "telegram":
                raise Usage("--client supports only telegram")
            else:
                client = value
        elif arg.startswith("-"):
            raise Usage(f"unknown option {arg}")
        else:
            names.append(arg)
    if len(names) != 1:
        raise Usage("give exactly one SESSION")
    return port, client, names[0]


def client_env(token):
    """The Telegram client's minimal environment, checked before binding."""
    chats = os.environ.get("TELEGRAM_ALLOWED_CHAT_IDS", "")
    if not re.fullmatch(r"[1-9][0-9]{0,19}", chats):
        raise Usage("--client telegram needs TELEGRAM_ALLOWED_CHAT_IDS set to exactly one positive chat id")
    if not os.environ.get("TELEGRAM_BOT_TOKEN"):
        raise Usage("--client telegram needs TELEGRAM_BOT_TOKEN")
    env = {k: os.environ[k] for k in ("PATH", "HOME", "LANG", "XDG_STATE_HOME") if k in os.environ}
    env.update(BACKEND_TOKEN=token, TELEGRAM_BOT_TOKEN=os.environ["TELEGRAM_BOT_TOKEN"],
               TELEGRAM_ALLOWED_CHAT_IDS=chats)
    # An offline demo may point the client at a loopback Telegram stub only.
    api = os.environ.get("TELEGRAM_API_BASE")
    if api is not None:
        if not re.fullmatch(r"http://(127\.0\.0\.1|localhost)(:[0-9]{1,5})?(/[^\s]*)?", api):
            raise Usage("TELEGRAM_API_BASE must be a loopback http:// address")
        env["TELEGRAM_API_BASE"] = api
    return env


def client_command(mode):
    root = os.environ.get("H_AGENT_UI_PATH", "")
    if root and not (os.path.isabs(root) and os.path.isdir(root)):
        raise Usage("H_AGENT_UI_PATH must be an absolute path to an h-ui checkout")
    return [sys.executable, "-I", "-c", CLIENT_BOOT, root, mode]


def client_installed():
    result = subprocess.run(client_command("check"), env={"PATH": os.environ.get("PATH", "")},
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


def serve(argv):
    try:
        port, client, session = parse(argv)
        token = os.environ.get("H_AGENT_SERVE_TOKEN", "")
        if token and (len(token) < 16 or re.search(r"[\s\x00-\x1f\x7f]", token)):
            raise Usage("H_AGENT_SERVE_TOKEN must be at least 16 visible characters")
        if client and not client_installed():
            raise Usage(f"--client telegram needs the h-ui Telegram client ({CLIENT_MODULE}): install it"
                        " or set H_AGENT_UI_PATH to an h-ui checkout")
        cenv = client_env(token) if client else None
    except Usage as exc:
        print(f"h-agent serve: {exc}", file=sys.stderr)
        return 2
    from h_agent_serve import create_server

    path = None
    if not token:
        token, path = token_file()
        print(f"h-agent serve: bearer token in {path} (removed on stop)", file=sys.stderr)
    child_env = {k: v for k, v in os.environ.items() if k not in WITHHELD}
    stopping = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, lambda *_: stopping.set())
    server = process = None
    status = 0
    try:
        try:
            server = create_server(session, port, token, child_env)
        except ValueError as exc:
            print(f"h-agent serve: {exc}", file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"h-agent serve: cannot listen on 127.0.0.1:{port} ({exc.strerror or exc})", file=sys.stderr)
            return 1
        threading.Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}"
        print(f"h-agent serve: session {session} on {url}", file=sys.stderr)
        if client:
            cenv.update(BACKEND_URL=url, BACKEND_TOKEN=token)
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
        if server is not None:
            server.shutdown()
            server.server_close()
        if path:
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


if __name__ == "__main__":
    if sys.argv[1:2] != ["serve"]:
        sys.stderr.write(USAGE)
        sys.exit(2)
    sys.exit(serve(sys.argv[2:]))
