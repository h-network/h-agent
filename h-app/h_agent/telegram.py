# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Set up a private Telegram client and supervise it with a loopback service."""

import argparse
import getpass
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading

from . import history, profiles
from .runner import LAUNCHER, PROVIDERS
from .policy import Policy
from .server import Server, credentials

KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_IDS", "H_AGENT_PROVIDER",
        "AGENT_PROVIDER_URL", "AGENT_PROVIDER_MODEL", "WORKSPACE")
ENTRY = Path("examples/telegram/h-agent-telegram.mjs")


def config_path():
    root = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(root) / "h-agent/telegram.env"


def read_config(path):
    # This file is data only. Never source it or expand shell expressions.
    try:
        meta = path.lstat()
    except FileNotFoundError:
        return {}
    if not stat.S_ISREG(meta.st_mode) or meta.st_uid != os.getuid() or meta.st_mode & 0o077:
        raise ValueError(f"Expected a private, user-owned file at {path} (chmod 600).")
    result = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if not sep or key not in KEYS or key in result:
            raise ValueError(f"Invalid settings in {path}.")
        result[key] = value
    return result


def save_config(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_text("".join(f"{key}={data[key]}\n" for key in KEYS), encoding="utf-8")
        staged.chmod(0o600)
        staged.replace(path)


def validate(data):
    if data.keys() != set(KEYS) or any(not v.isprintable() for v in data.values()):
        raise ValueError("Incomplete or invalid settings. Run h-agent telegram setup.")
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", data["TELEGRAM_BOT_TOKEN"]):
        raise ValueError("Enter the bot token from @BotFather.")
    ids = data["TELEGRAM_ALLOWED_CHAT_IDS"].split(",")
    if not all(re.fullmatch(r"[1-9][0-9]{0,15}", x) and int(x) < 2**53 for x in ids):
        raise ValueError("Enter positive numeric private chat IDs separated by commas.")
    provider = data["H_AGENT_PROVIDER"]
    if provider not in PROVIDERS or not shutil.which(provider):
        raise ValueError("Choose an installed CLI (claude, codex, agy or grok).")
    if not Path(data["WORKSPACE"]).is_absolute():
        raise ValueError("Expected an absolute workspace path.")
    url, model = data["AGENT_PROVIDER_URL"], data["AGENT_PROVIDER_MODEL"]
    if bool(url) != bool(model) or (url and (provider == "agy" or model.startswith("-") or
                                           len(model) > 256 or any(c.isspace() for c in model))):
        raise ValueError("Invalid local provider settings. Run h-agent telegram setup.")


def ask(label, default=""):
    return input(label + (f" [{default}]" if default else "") + ": ").strip() or default


def choose_model(url, previous):
    result = subprocess.run([LAUNCHER, "probeProvider", "--list-models", url],
                            stdout=subprocess.PIPE, text=True)
    models = [value for value in result.stdout.split("\n") if value and value.isprintable()]
    if result.returncode or not models:
        raise ValueError("Cannot discover models. Check the endpoint, curl and jq.")
    if len(models) == 1:
        print("Using model", models[0])
        return models[0]
    for index, name in enumerate(models, 1):
        print(f"  {index}. {name}")
    default = models.index(previous) + 1 if previous in models else 1
    choice = ask("Model number", str(default))
    if not choice.isdecimal() or not 1 <= int(choice) <= len(models):
        raise ValueError("Choose a model number from the list.")
    return models[int(choice) - 1]


def inference_url(previous):
    default = "Y/n" if previous else "y/N"
    while True:
        answer = input(f"Use local inference? [{default}]: ").strip().lower()
        if answer in ("n", "no") or (not answer and not previous):
            return ""
        if answer in ("y", "yes", ""):
            url = ask("Local inference URL", previous)
            if not url:
                raise ValueError("A local inference URL is required when you choose yes.")
            return url
        print("Please enter y or n.")


def setup(old):
    print("Private Telegram bot · Enter keeps the displayed or saved setting.")
    print("Approved users can ask the agent to run commands. Use an isolated account.")
    label = "Bot token from @BotFather" + (" [saved]" if old else "") + ": "
    secret = getpass.getpass(label) if sys.stdin.isatty() else input(label)
    token = secret.strip() or old.get("TELEGRAM_BOT_TOKEN", "")
    ids = ask("Private Telegram chat IDs (comma-separated)", old.get("TELEGRAM_ALLOWED_CHAT_IDS", ""))
    default = next((name for name in PROVIDERS if shutil.which(name)), "claude")
    provider = ask("Agent CLI (claude, codex, agy, grok)", old.get("H_AGENT_PROVIDER", default))
    url = "" if provider == "agy" else inference_url(old.get("AGENT_PROVIDER_URL", ""))
    model = choose_model(url, old.get("AGENT_PROVIDER_MODEL")) if url else ""
    workspace = ask("Workspace", old.get("WORKSPACE") or str(Path.home() / "telegram-workspace"))
    data = {
        "TELEGRAM_BOT_TOKEN": token,
        "TELEGRAM_ALLOWED_CHAT_IDS": ",".join(x.strip() for x in ids.split(",")),
        "H_AGENT_PROVIDER": provider,
        "AGENT_PROVIDER_URL": url,
        "AGENT_PROVIDER_MODEL": model,
        "WORKSPACE": str(Path(workspace).expanduser().resolve()),
    }
    validate(data)
    Path(data["WORKSPACE"]).mkdir(mode=0o700, parents=True, exist_ok=True)
    return data


def prepare_client():
    # Build from the installed, locked SDK sources in a private staging tree.
    # This also works for read-only system installs. Ordinary CLI users need
    # neither Node nor npm, and repeat starts need no package download.
    version_check = "process.exit(Number(process.versions.node.split('.')[0]) >= 22 ? 0 : 1)"
    if not shutil.which("node") or subprocess.run(["node", "-e", version_check]).returncode:
        raise ValueError("Install Node.js 22 or newer and npm to use Telegram.")
    root = Path(__file__).parent / "telegram"
    if not root.is_dir():
        root = LAUNCHER.parents[1]  # source checkout
    files = [*root.glob("examples/telegram/*.mjs"), *root.glob("sdk/src/*.ts"),
             *(root / "sdk" / name for name in ("package.json", "package-lock.json", "tsconfig.json"))]
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(str(path.relative_to(root)).encode())
        digest.update(path.read_bytes())
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "h-agent/telegram"
    dest = cache / digest.hexdigest()
    if (dest / ENTRY).is_file() and (dest / "sdk/dist/index.js").is_file():
        return dest / ENTRY
    if not shutil.which("npm"):
        raise ValueError("Install npm to build the Telegram client.")
    print("Preparing the Telegram client…", flush=True)
    cache.mkdir(parents=True, mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        stage = Path(tmp) / "build"
        for path in files:
            target = stage / path.relative_to(root)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        sdk = stage / "sdk"
        for cmd in (["npm", "ci", "--include=dev", "--no-audit", "--no-fund", "--ignore-scripts"],
                    ["node", "node_modules/typescript/bin/tsc", "-p", "tsconfig.json"]):
            subprocess.run(cmd, check=True, cwd=sdk)
        shutil.rmtree(sdk / "node_modules")
        stage.rename(dest)
    return dest / ENTRY


def run(data, entry):
    workspace = data["WORKSPACE"]
    if not Path(workspace).is_dir():
        raise ValueError("Workspace missing. Run h-agent telegram setup.")
    for key in ("AGENT_PROVIDER_URL", "AGENT_PROVIDER_MODEL"):
        if data[key]:
            os.environ[key] = data[key]
        else:
            os.environ.pop(key, None)
    os.environ["AGENT_SKIP_PERMISSIONS"] = "0"
    history.Limits.resolve(os.environ, {}, service=True, profile=profiles.selected(os.environ))
    token = secrets.token_hex(32)
    callers = credentials(json.dumps({token: "telegram"}))
    # Bind before starting Node. Only the bot gets either token, and the OS
    # selects an unused loopback port without a check-then-bind race.
    with Server(0, callers, workspace, Policy.load()) as server:
        env = {k: v for k, v in os.environ.items() if k in (
            "PATH", "HOME", "LANG", "XDG_STATE_HOME", "NODE_OPTIONS", "NODE_EXTRA_CA_CERTS")}
        env.update({k: data[k] for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_IDS", "H_AGENT_PROVIDER")})
        env.update(H_AGENT_URL=f"http://127.0.0.1:{server.server_port}", H_AGENT_TOKEN=token)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with subprocess.Popen(["node", entry], env=env, start_new_session=True) as child:
                print(f"Telegram · {data['H_AGENT_PROVIDER']} · {workspace} · Ctrl+C to stop", flush=True)
                try:
                    return child.wait()
                except KeyboardInterrupt:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                    return 0
        finally:
            server.shutdown()
            thread.join()


def main(argv):
    parser = argparse.ArgumentParser(prog="h-agent telegram", allow_abbrev=False,
                                     description="Run one Telegram bot with its own local h-agent service.")
    parser.add_argument("action", choices=["setup"], nargs="?", help="configure bot token, chat IDs and agent")
    args = parser.parse_args(argv)
    for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_IDS", "H_AGENT_TOKEN", "H_AGENT_SERVE_TOKENS"):
        os.environ.pop(name, None)
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        path = config_path()
        data = read_config(path)
        if args.action == "setup":
            prepare_client()
            data = setup(data)
            save_config(path, data)
            print(f"Saved {path}. Start with h-agent telegram")
            return 0
        if not data:
            raise ValueError("Run h-agent telegram setup first.")
        validate(data)
        return run(data, prepare_client())
    except (KeyboardInterrupt, EOFError):
        return 130
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"telegram: {error}", file=sys.stderr)
        return 1
