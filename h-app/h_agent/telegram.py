# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Set up a private Telegram client and supervise it with a loopback service."""

import argparse
import getpass
from contextlib import contextmanager
from http.client import HTTPException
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

from . import history, profiles, telegram_voice
from .runner import LAUNCHER, PROVIDERS
from .policy import Policy
from .server import Server, credentials
from .jobs import Problem
from .telegram_api import Telegram, TelegramError, poll
from .telegram_bot import Bot
from .telegram_client import Client

KEYS = ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_IDS", "H_AGENT_PROVIDER",
        "AGENT_PROVIDER_URL", "AGENT_PROVIDER_MODEL", "WORKSPACE",
        "AGENT_SKIP_PERMISSIONS", "H_AGENT_TELEGRAM_CLIS", "H_AGENT_TELEGRAM_VOICE")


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
    # Older installs approved one CLI and always kept vendor permission checks.
    if result:
        result.setdefault("AGENT_SKIP_PERMISSIONS", "0")
        result.setdefault("H_AGENT_TELEGRAM_VOICE", "0")
        result.setdefault("H_AGENT_TELEGRAM_CLIS", result.get("H_AGENT_PROVIDER", ""))
    return result


def save_config(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / path.name
        staged.write_text("".join(f"{key}={data[key]}\n" for key in KEYS), encoding="utf-8")
        staged.chmod(0o600)
        staged.replace(path)


def allowed_chats(data):
    if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", data["TELEGRAM_BOT_TOKEN"]):
        raise ValueError("Enter the bot token from @BotFather.")
    ids = data["TELEGRAM_ALLOWED_CHAT_IDS"].split(",")
    if not all(re.fullmatch(r"[1-9][0-9]{0,15}", x) and int(x) < 2**53 for x in ids):
        raise ValueError("Enter positive numeric private chat IDs separated by commas.")
    return {int(x) for x in ids}


def validate(data):
    if data.keys() != set(KEYS) or any(not v.isprintable() for v in data.values()):
        raise ValueError("Incomplete or invalid settings. Run h-agent telegram setup.")
    allowed_chats(data)
    provider = data["H_AGENT_PROVIDER"]
    if provider not in PROVIDERS or not shutil.which(provider):
        raise ValueError("Choose an installed CLI (claude, codex, agy or grok).")
    if data["AGENT_SKIP_PERMISSIONS"] not in ("0", "1"):
        raise ValueError("Invalid unattended execution setting. Run h-agent telegram setup.")
    if data["H_AGENT_TELEGRAM_VOICE"] not in ("0", "1"):
        raise ValueError("Invalid voice setting. Run h-agent telegram setup.")
    enabled_clis(data, provider)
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


def yes_no(question, previous):
    default = "Y/n" if previous else "y/N"
    while True:
        answer = input(f"{question} [{default}]: ").strip().lower()
        if not answer:
            return bool(previous)
        if answer in ("y", "yes", "n", "no"):
            return answer.startswith("y")
        print("Please enter y or n.")


def inference_url(previous):
    if not yes_no("Use local inference?", previous):
        return ""
    url = ask("Local inference URL", previous)
    if not url:
        raise ValueError("A local inference URL is required when you choose yes.")
    return url


def enabled_clis(data, default):
    names = data.get("H_AGENT_TELEGRAM_CLIS", default).split(",")
    if default not in names or not set(names) <= set(PROVIDERS):
        raise ValueError("Telegram CLIs must include the default CLI and only known CLI names.")
    return list(dict.fromkeys(names))


def prepare_workspace(path, providers):
    # Codex exec needs a trusted directory. Never initialize an existing
    # workspace or override the CLI's trust settings.
    try:
        path.mkdir(mode=0o700, parents=True)
        created = True
    except FileExistsError:
        if not path.is_dir():
            raise ValueError("Workspace must be a directory.") from None
        created = False
    if "codex" not in providers or any((parent / ".git").exists() for parent in (path, *path.parents)):
        return
    if created and shutil.which("git"):
        result = subprocess.run(["git", "init", "-q", "--template=", str(path)],
                                env={"PATH": os.environ.get("PATH", os.defpath), "GIT_CONFIG_NOSYSTEM": "1",
                                     "GIT_CONFIG_GLOBAL": os.devnull}, stderr=subprocess.DEVNULL)
        if not result.returncode:
            print("Initialized an empty Git repository for Codex in the new workspace.")
            return
    print("Codex may refuse this workspace. Choose a trusted Git checkout or initialize Git there.")


def setup(old):
    print("Private Telegram bot · Enter keeps the displayed or saved setting.")
    print("Approved users can ask the agent to run commands. Use an isolated account.")
    label = "Bot token from @BotFather" + (" [saved]" if old else "") + ": "
    secret = getpass.getpass(label) if sys.stdin.isatty() else input(label)
    token = secret.strip() or old.get("TELEGRAM_BOT_TOKEN", "")
    ids = ask("Private Telegram chat IDs (comma-separated)", old.get("TELEGRAM_ALLOWED_CHAT_IDS", ""))
    default = next((name for name in PROVIDERS if shutil.which(name)), "claude")
    provider = ask("Default CLI (claude, codex, agy, grok)", old.get("H_AGENT_PROVIDER", default))
    url = "" if provider == "agy" else inference_url(old.get("AGENT_PROVIDER_URL", ""))
    model = choose_model(url, old.get("AGENT_PROVIDER_MODEL")) if url else ""
    if shutil.which("codex") and shutil.which("git"):
        print("With Codex enabled, setup initializes Git only in newly created workspaces.")
    workspace = ask("Workspace", old.get("WORKSPACE") or str(Path.home() / "telegram-workspace"))
    choices = [name for name in PROVIDERS if shutil.which(name) and not (url and name == "agy")]
    if provider not in choices:
        raise ValueError("Choose an installed CLI compatible with this inference mode.")
    enabled = provider
    if len(choices) > 1:
        previous = old.get("H_AGENT_TELEGRAM_CLIS", ",".join(choices)).split(",")
        default_names = [name for name in choices if name in previous or name == provider]
        print("Each enabled CLI can receive conversation history and use its configured login.")
        enabled = ask(f"Telegram CLIs ({', '.join(choices)}, comma-separated)", ",".join(default_names))
        enabled = ",".join(dict.fromkeys(name.strip() for name in enabled.split(",")))
        if not set(enabled.split(",")) <= set(choices):
            raise ValueError("Choose only the listed CLIs.")
    print("Unattended mode lets all approved chats run commands as your OS user without approval.")
    print("This can change files outside the workspace. Telegram cannot answer CLI prompts.")
    unattended = yes_no("Allow unattended command execution?", old.get("AGENT_SKIP_PERMISSIONS") == "1")
    print("Optional local speech uses Piper and FFmpeg. First setup needs pip and about 425 MiB of disk space.")
    voice = yes_no("Enable local voice replies with Bryce at 1.2×?", old.get("H_AGENT_TELEGRAM_VOICE") == "1")
    data = {
        "TELEGRAM_BOT_TOKEN": token,
        "H_AGENT_TELEGRAM_VOICE": "1" if voice else "0",
        "AGENT_SKIP_PERMISSIONS": "1" if unattended else "0",
        "H_AGENT_TELEGRAM_CLIS": enabled,
        "TELEGRAM_ALLOWED_CHAT_IDS": ",".join(x.strip() for x in ids.split(",")),
        "H_AGENT_PROVIDER": provider,
        "AGENT_PROVIDER_URL": url,
        "AGENT_PROVIDER_MODEL": model,
        "WORKSPACE": str(Path(workspace).expanduser().resolve()),
    }
    validate(data)
    prepare_workspace(Path(data["WORKSPACE"]), enabled_clis(data, provider))
    if voice:
        try:
            telegram_voice.install()
        except (OSError, ValueError):
            print("Local speech installation failed. Check pip, network access and free disk space.", file=sys.stderr)
            if not yes_no("Save these settings with text replies only?", True):
                raise ValueError("Setup cancelled. No settings saved.") from None
            data["H_AGENT_TELEGRAM_VOICE"] = "0"
    return data


@contextmanager
def managed(data):
    workspace = data["WORKSPACE"]
    if not Path(workspace).is_dir():
        raise ValueError("Workspace missing. Run h-agent telegram setup.")
    for key in ("AGENT_PROVIDER_URL", "AGENT_PROVIDER_MODEL"):
        if data[key]:
            os.environ[key] = data[key]
        else:
            os.environ.pop(key, None)
    os.environ["AGENT_SKIP_PERMISSIONS"] = data["AGENT_SKIP_PERMISSIONS"]
    history.Limits.resolve(os.environ, {}, service=True, profile=profiles.selected(os.environ))
    token = secrets.token_hex(32)
    callers = credentials(json.dumps({token: "telegram"}))
    with Server(0, callers, workspace, Policy.load()) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield Client(f"http://127.0.0.1:{server.server_port}", token)
        finally:
            server.shutdown()
            thread.join()


def run(client, data, agent):
    allowed = allowed_chats(data)
    capabilities = client.capabilities()
    providers = {}
    for name in enabled_clis(data, agent["provider"]):
        info = capabilities["providers"].get(name)
        if not info or not info["available"]:
            continue
        if "profile" in agent and not any(p["name"] == agent["profile"] for p in info["profiles"]):
            continue
        if "account" in agent and not any(a["name"] == agent["account"] and a["state"] == "prepared"
                                          for a in info["accounts"]):
            continue
        providers[name] = dict(info, turns=capabilities["limits"]["history"]["turns"])
    if agent["provider"] not in providers:
        raise ValueError("Default CLI unavailable. Check your CLI and service grants.")
    token = data["TELEGRAM_BOT_TOKEN"]
    stop = threading.Event()
    api = Telegram(token, stop)
    voice = data.get("H_AGENT_TELEGRAM_VOICE") == "1"
    if voice and not telegram_voice.directory().is_dir():
        print("Voice files missing. Using text only. Rerun h-agent telegram setup to reinstall.", file=sys.stderr)
        voice = False
    bot = Bot(api, client, providers, agent, allowed, token.split(":")[0],
              permissions=data.get("AGENT_SKIP_PERMISSIONS"), voice=voice)
    print(f"Telegram · {agent['provider']} · {data.get('WORKSPACE', 'external service')} · Ctrl+C to stop",
          flush=True)
    try:
        poll(api, bot.handle, stop)
    finally:
        stop.set()
        bot.close()


def main(argv):
    parser = argparse.ArgumentParser(prog="h-agent telegram", allow_abbrev=False,
                                     description="Run one Telegram bot with its own local h-agent service.")
    parser.add_argument("action", choices=["setup"], nargs="?", help="configure bot token, chat IDs and agent")
    parser.add_argument("--external", action="store_true", help="use environment settings and an existing service")
    args = parser.parse_args(argv)
    if args.external and args.action:
        parser.error("--external uses environment settings and cannot be combined with setup")
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        if args.external:
            data = {key: os.environ.get(key, "") for key in KEYS[:2]}
            data["TELEGRAM_ALLOWED_CHAT_IDS"] = ",".join(x.strip() for x in data["TELEGRAM_ALLOWED_CHAT_IDS"].split(","))
            agent = {"provider": os.environ.get("H_AGENT_PROVIDER") or "claude"}
            data["H_AGENT_TELEGRAM_CLIS"] = os.environ.get("H_AGENT_TELEGRAM_CLIS", agent["provider"])
            for key in ("profile", "account"):
                if value := os.environ.get("H_AGENT_" + key.upper()):
                    agent[key] = value
            client = Client(os.environ.get("H_AGENT_URL") or "http://127.0.0.1:8765", os.environ.get("H_AGENT_TOKEN"))
            run(client, data, agent)
            return 0
        for name in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_CHAT_IDS", "H_AGENT_TOKEN", "H_AGENT_SERVE_TOKENS"):
            os.environ.pop(name, None)
        path = config_path()
        data = read_config(path)
        if args.action == "setup":
            if not any(map(shutil.which, PROVIDERS)):
                raise ValueError("Install a vendor CLI first (claude, codex, agy or grok).")
            data = setup(data)
            save_config(path, data)
            print(f"Saved {path}. Start with h-agent telegram")
            return 0
        if not data:
            raise ValueError("Run h-agent telegram setup first.")
        validate(data)
        with managed(data) as client:
            run(client, data, {"provider": data["H_AGENT_PROVIDER"]})
        return 0
    except KeyboardInterrupt:
        return 130 if args.action else 0
    except EOFError:
        return 130
    except TelegramError:
        print("telegram: check the bot token, webhook and competing pollers.", file=sys.stderr)
    except (HTTPException, Problem):
        print("telegram: check service access and grants.", file=sys.stderr)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        print(f"telegram: {error}", file=sys.stderr)
    return 1
