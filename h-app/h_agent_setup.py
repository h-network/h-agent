# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Set up named provider accounts or pair a private Telegram chat."""

import getpass
import http.client
import json
import os
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import urlsplit
import warnings

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from h_agent_client import load_client, save_client, telegram_api_base, validate_name, validate_token
from h_agent_account import account_dir, saved_token, update_token, validate_token as provider_token

PROVIDERS = ("claude", "codex", "grok", "agy")
USAGE = """usage: h-agent setup <claude|codex|grok|agy>
       h-agent setup telegram [NAME]
       h-agent setup voice [edge]
       h-agent setup serve [--rotate] [--] SESSION

Enter an account name (default, work, etc.) and an optional hidden
Claude OAuth token, OpenAI API key or xAI API key. Enter keeps an existing
login. You can also use native sign-in now or later. agy has one login.
Repeat for another account, then select it with 'run --account NAME'.

Save a bot for one private chat. NAME defaults to default. Stop any other
poller for this bot first. Enter the token at the hidden prompt, then
pair with a one-time /start link or enter a known private chat ID.
Run 'h-agent serve --client telegram:NAME SESSION' to use the saved bot.
Use 'h-agent setup voice' for offline Bryce (--voice).
Use 'h-agent setup voice edge' for online Ryan (--voice=edge). Microsoft
receives a fixed test phrase during setup and spoken text when enabled.

Save a private bearer token for 'h-agent serve SESSION'. An existing token
is kept; --rotate replaces it, and a running service keeps the old token
until it restarts. The token itself is never printed."""
PAIR_SECONDS = 120


class SetupError(Exception):
    """Only locally generated messages may reach the terminal."""


def request(base, token, method, **params):
    # Connect directly. Never follow redirects or print the request path,
    # response description or network exception (any may contain the token).
    url = urlsplit(base)
    transport = http.client.HTTPSConnection if url.scheme == "https" else http.client.HTTPConnection
    conn = transport(url.hostname, url.port, timeout=params.get("timeout", 0) + 10)
    try:
        conn.request("POST", f"{url.path}/bot{token}/{method}", json.dumps(params),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        if response.status == 409:
            raise SetupError("Telegram polling conflict. Stop other pollers and check for a webhook.")
        if response.status in (401, 404):
            raise SetupError("Telegram rejected the bot token. Check it with @BotFather.")
        if method == "getChat" and response.status in (400, 403):
            raise SetupError("Could not verify the chat. Start a private chat with the bot and check the ID.")
        if response.status != 200:
            raise SetupError(f"Telegram {method} failed (HTTP {response.status}).")
        body = json.loads(response.read(2 * 1024 * 1024))
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        raise SetupError(f"Could not verify Telegram {method}. Check the connection and try again.") from None
    finally:
        conn.close()
    if not isinstance(body, dict) or body.get("ok") is not True:
        raise SetupError(f"Telegram {method} failed.")
    return body.get("result")


def private_chat(chat):
    if isinstance(chat, dict) and chat.get("type") == "private":
        ident = chat.get("id")
        if type(ident) is int and 0 < ident < 10**20:
            return ident
    return None


def pair(base, token, username):
    code = secrets.token_urlsafe(16)
    print(f"Open https://t.me/{username}?start={code} and press Start,")
    print(f"or send /start {code} to @{username} in a private chat.")
    print(f"Waiting up to {PAIR_SECONDS} seconds. Press Ctrl-C to cancel.", flush=True)
    deadline = time.monotonic() + PAIR_SECONDS
    offset = 0
    while time.monotonic() < deadline:
        updates = request(base, token, "getUpdates", offset=offset,
                          timeout=max(1, min(15, int(deadline - time.monotonic()))))
        if not isinstance(updates, list):
            raise SetupError("Invalid Telegram updates.")
        for item in updates:
            if not isinstance(item, dict) or type(item.get("update_id")) is not int:
                raise SetupError("Invalid Telegram update.")
            offset = item["update_id"] + 1
            message = item.get("message")
            if not isinstance(message, dict) or message.get("text") != f"/start {code}":
                continue
            chat = private_chat(message.get("chat"))
            sender = message.get("from")
            if (chat and isinstance(sender, dict) and sender.get("is_bot") is False
                    and type(sender.get("id")) is int and sender["id"] == chat):
                # Confirm through this update only. Later messages belong to h-ui.
                request(base, token, "getUpdates", offset=offset, timeout=0, limit=1)
                return chat
        if not updates:
            time.sleep(0.2)
    raise SetupError("Pairing timed out. Run setup again to get a new link.")


def confirm(prompt):
    if input(prompt).strip().lower() not in ("y", "yes"):
        raise SetupError("Cancelled.")


def login(cli, name, key=None):
    command = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "h-agent"),
               "account", "login", cli, name]
    if key is not None:
        # Codex owns the credential store. Never pass the key as an argument
        # or relay diagnostics from a failed key import.
        result = subprocess.run(command + ["--with-api-key"], input=(key + "\n").encode(),
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        result = subprocess.run(command)
    if result.returncode:
        raise SetupError(f"Sign-in failed for {cli} account '{name}'.")


def setup_account(cli, name):
    previous = None
    try:
        with account_dir(cli, name, "resolve") as (_, directory):
            if cli != "codex":
                previous = saved_token(directory)
    except FileNotFoundError:
        pass
    label = {"claude": "Claude OAuth token", "codex": "OpenAI API key", "grok": "xAI API key"}[cli]
    hint = "Enter to keep, - to clear" if previous else "Enter to skip"
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = getpass.getpass(f"{label} (hidden, {hint}): ").strip()
    if previous and token == "-":
        confirm(f"Clear the saved token for '{name}'? [y/N] ")
        update_token(cli, name, None, previous)
    elif token:
        provider_token(token)
        if cli == "codex":
            confirm(f"Replace any existing Codex login for '{name}' with this key? [y/N] ")
            login(cli, name, token)
        else:
            if previous:
                confirm(f"Replace the saved token for '{name}'? [y/N] ")
            update_token(cli, name, token, previous)
            print("Token saved. The CLI will check it at launch.")
            if cli == "grok":
                print("Grok uses an active native session before the saved API key.")
        return
    elif previous:
        print("Kept the saved token.")
        return
    method = "device code" if cli == "codex" else "native login"
    if input(f"Sign in now using {method}? [y/N] ").strip().lower() in ("y", "yes"):
        login(cli, name)
    else:
        with account_dir(cli, name, "prepare"):
            pass
        print(f"To sign in later, run 'h-agent account login {cli} {name}'.")


def setup_accounts(cli):
    if cli == "agy":
        print("agy uses its single native default account.")
        login(cli, "default")
        return
    name = input("Profile name [default]: ").strip() or "default"
    while True:
        setup_account(cli, name)
        print(f"Use 'AGENT_ACCOUNT={name} h-agent {cli}' or 'h-agent run {cli} --account {name} PROMPT'.")
        if input("Add another profile? [y/N] ").strip().lower() not in ("y", "yes"):
            return
        name = input("Profile name: ").strip()


def setup(name):
    override = telegram_api_base()
    base = override or "https://api.telegram.org"
    try:
        load_client("telegram", name)
    except FileNotFoundError:
        replace = False
    else:
        print(f"Telegram configuration '{name}' already exists.")
        confirm("Replace this configuration? [y/N] ")
        replace = True

    print(f"Telegram setup · {name}")
    print("Use a dedicated bot. Stop other pollers before pairing.")
    print("The approved chat can run agent tools as your OS user.")
    if override:
        print("Using a local test Bot API. Enter a fake token only.")
    with warnings.catch_warnings():
        # getpass normally falls back to echoing input on an unsuitable terminal.
        warnings.simplefilter("error", getpass.GetPassWarning)
        token = validate_token(getpass.getpass("Bot token from @BotFather (hidden): ").strip())
    bot = request(base, token, "getMe")
    if (not isinstance(bot, dict) or bot.get("is_bot") is not True
            or str(bot.get("id")) != token.partition(":")[0]
            or not isinstance(bot.get("username"), str)
            or not re.fullmatch(r"[a-zA-Z0-9_]{1,64}", bot["username"])):
        raise SetupError("Telegram did not return a matching bot identity.")
    username = bot["username"]
    print(f"Connected to @{username}. Automatic pairing consumes pending bot updates.")
    chat = input("Private chat ID [Enter to pair automatically]: ").strip()
    if chat:
        if not re.fullmatch(r"[1-9][0-9]{0,19}", chat):
            raise SetupError("Enter one positive private chat ID.")
        chat_id = int(chat)
        if private_chat(request(base, token, "getChat", chat_id=chat_id)) != chat_id:
            raise SetupError("Could not verify that private chat. Start a private chat with the bot first.")
    else:
        chat_id = pair(base, token, username)
    print(f"Bot @{username} · private chat {chat_id}")
    confirm("Allow this chat and save? [y/N] ")
    path = save_client("telegram", name, {"bot_token": token, "allowed_chat_id": chat_id}, replace=replace)
    print(f"Saved {path}")
    print(f"Run 'h-agent serve --client telegram:{name} SESSION' with your session name.")


def setup_serve(argv):
    """h-agent setup serve SESSION [--rotate]"""
    from h_agent_client import save_serve_token, serve_token_path
    options, names = argv, []
    if "--" in argv:
        split = argv.index("--")
        options, names = argv[:split], argv[split + 1:]
    rotate = "--rotate" in options
    names += [a for a in options if a != "--rotate"]
    # A name that looks like an option needs --, as with 'h-agent session forget'.
    if (len(names) != 1 or options.count("--rotate") > 1
            or any(a.startswith("-") and a != "--rotate" for a in options)):
        print(USAGE, file=sys.stderr)
        return 2
    session = names[0]
    try:
        serve_token_path(session)
    except ValueError as exc:
        print(f"h-agent setup: {exc}", file=sys.stderr)
        return 2
    try:
        path, action = save_serve_token(session, rotate=rotate)
    except ValueError as exc:
        print(f"h-agent setup: {exc}", file=sys.stderr)
        return 1
    except OSError:
        print("Cannot access the serve token. Check ownership and permissions "
              "(0600 regular file, 0700 directories, no links).", file=sys.stderr)
        return 1
    if action == "kept":
        print(f"Kept existing token at {path}")
    elif action == "created":
        print(f"Saved token for {session} at {path}")
    else:
        print(f"Rotated token at {path}. Restart 'h-agent serve {session}'; "
              "a running service keeps the old token until it restarts.")
    return 0


def main(argv):
    if argv in (["-h"], ["--help"], ["help"]) or (len(argv) == 2 and
            argv[0] in (*PROVIDERS, "telegram", "voice", "serve") and argv[1] in ("-h", "--help")):
        print(USAGE)
        return 0
    if argv[:1] == ["serve"]:
        return setup_serve(argv[1:])
    if argv in (["voice"], ["voice", "edge"]):
        from h_agent_voice import install
        try:
            install(edge=len(argv) == 2)
        except (ValueError, OSError) as exc:
            print(f"h-agent setup: {exc}", file=sys.stderr)
            return 1
        flag = "--voice=edge" if len(argv) == 2 else "--voice"
        print(f"Voice ready. Run 'h-agent serve --client telegram {flag} SESSION'.")
        return 0
    if len(argv) == 1 and argv[0] in PROVIDERS:
        if not sys.stdin.isatty():
            print("h-agent setup requires an interactive terminal", file=sys.stderr)
            return 2
        try:
            setup_accounts(argv[0])
        except (KeyboardInterrupt, EOFError):
            print("\nSetup cancelled.", file=sys.stderr)
        except getpass.GetPassWarning:
            print("Cannot hide the token on this terminal.", file=sys.stderr)
        except (SetupError, ValueError) as exc:
            print(f"h-agent setup: {exc}", file=sys.stderr)
        except OSError:
            print("Cannot access the account. Check ownership and private permissions.", file=sys.stderr)
        else:
            return 0
        return 1
    if len(argv) not in (1, 2) or argv[0] != "telegram":
        print(USAGE, file=sys.stderr)
        return 2
    try:
        name = validate_name(argv[1] if len(argv) == 2 else "default")
    except ValueError as exc:
        print(f"h-agent setup: {exc}", file=sys.stderr)
        return 2
    if not sys.stdin.isatty():
        print("h-agent setup requires an interactive terminal", file=sys.stderr)
        return 2
    try:
        setup(name)
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled. Nothing saved.", file=sys.stderr)
        return 1
    except getpass.GetPassWarning:
        print("Cannot hide the token on this terminal. Nothing saved.", file=sys.stderr)
        return 1
    except (SetupError, ValueError) as exc:
        print(f"h-agent setup: {exc} Nothing saved.", file=sys.stderr)
        return 1
    except FileExistsError:
        print("Client configuration appeared during setup. Run setup again.", file=sys.stderr)
        return 1
    except OSError:
        print("Cannot access the client configuration. Check ownership and permissions "
              "(0600 file, 0700 client directories).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
