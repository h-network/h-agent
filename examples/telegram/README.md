# One h-agent in Telegram

Message one agent from your phone. The bot edits its reply as the agent
works, shows tool names, and puts **Stop** under the live message. Each
approved private chat gets its own persistent h-agent conversation.

## Quick start

Install h-agent, your chosen vendor CLI and Python 3.10+. The Telegram
client uses only the Python standard library. It requires no Node.js, npm,
pip packages, Redis or public webhook.
Use a dedicated account with a restricted workspace. Anyone you approve can
ask the agent to run commands. The working directory alone provides no
filesystem isolation. Telegram receives your messages even with local inference.

1. Create a dedicated bot with [BotFather](https://t.me/BotFather) using
   `/newbot`. Keep the token private. Use your numeric private chat ID,
   which is your Telegram user ID.
2. Run the setup command. Enter the token at the hidden prompt and your ID.
   For multiple trusted users, separate their IDs with commas.
3. Start the bot and send it `/start` in Telegram. Press Ctrl+C in the
   terminal to stop the bot and its local service together.

```sh
h-agent telegram setup
h-agent telegram
```

Setup defaults to the first installed CLI, its usual login and a dedicated
`~/telegram-workspace` directory. Press Enter to accept a default.
At **Use local inference? [y/N]**, press Enter to use your CLI login.
Choose **y** to enter a local vLLM or Ollama URL.
Setup uses `curl` and `jq` to discover models without sending a prompt.
It selects a single model automatically or asks you to pick from a list.
This requires a compatible backend for Claude, Codex or Grok. Set
`AGENT_PROVIDER_TOKEN` during both setup and launch if the endpoint needs
a key. On a rerun, **[Y/n]** keeps local inference enabled by default.
Press Enter again to keep the saved URL or answer **n** at the inference
question to switch back to your CLI login.

After upgrading from the earlier Node-based client, keep your existing
settings, bot state and service home. Start with `h-agent telegram` if setup
already completed. Otherwise run `h-agent telegram setup` first. The client
reads the existing conversation identifiers directly and skips any SDK build.
In a source checkout, use `./h-app/h-agent` in place of `h-agent`.

## Keyboard

The persistent keyboard shows the current selections. Tapping **Model** or
**Effort** opens an inline picker. A dot marks the current choice. The
buttons act locally and don't consume an inference turn.

| Model · Default | Effort · Default |
| --- | --- |
| 🧠 Recall · ✓ | 📊 Usage |
| 📍 Status | ✨ New chat |

| Command | What it does |
| --- | --- |
| `/start` | Show the keyboard and short help. |
| `/model` | Pick a model from the service's allowlist or configured preferences. A fixed local model is shown without a picker. |
| `/effort` | Choose an advertised effort or return to the service default. |
| `/recall` | Toggle between the service's history settings and zero prior turns. Both modes save successful exchanges. Turning recall back on can include turns sent while it was off. |
| `/usage` | Show the last run's reported numeric usage counters, including partial usage when flagged. Resets on restart or new chat. |
| `/status` | Show provider, activity, model, effort and recall settings. Default means the service or CLI chooses. |
| `/new` | Confirm a fresh conversation. The old session stays on the server. Model, effort and recall settings carry over. |
| `/cancel` | Request cancellation, just like **Stop**. This cannot undo commands already executed. |

This version accepts text in private chats. A second prompt during a run gets
a busy reply. Other chats can still run. Streaming varies by provider. Some
return a whole message at once. The final result replaces the draft and long
answers split into plain-text messages. Tool activity omits raw arguments and
tool output. The assistant's answer can still include sensitive information.

## Configuration and recovery

- Rerun `h-agent telegram setup` to change settings. Enter keeps each
  saved value, including the hidden token. Settings are written atomically
  to `$XDG_CONFIG_HOME/h-agent/telegram.env` (default
  `~/.config/h-agent/telegram.env`, mode 0600). The file contains the bot
  token in plaintext. Keep it private. h-agent reads it as data.
- The bot uses [long polling](https://core.telegram.org/bots/api#getupdates)
  over outbound HTTPS. Use one poller per bot and remove any existing webhook.
  The bot checks both user and chat IDs on every message and button press.
- The managed service uses an automatically allocated loopback port and a
  fresh API token on each start. The agent receives neither token in its
  environment. It runs under your OS account, so it may still be able to
  read your files. For stronger separation, use the separate client below.
- All approved users share the same service workspace, files and vendor
  credentials. Use separate deployments for mutually untrusted users.
- The service owns session text. The bot stores chat IDs, session handles,
  selections and up to 100 recent prompt/recall update IDs per chat under
  `$XDG_STATE_HOME/h-agent/telegram/` (default `~/.local/state/h-agent/telegram/`).
  Preserve this directory and the service's home and scope across restarts.
- Updates are checkpointed before submission to prevent duplicate execution.
  A crash can lose a pending prompt or reply. The bot does not automatically
  resume or repeat in-flight work. Check the workspace before resending.
  Open a new menu if buttons have expired.

## Advanced setup with a separate service

For an [existing service](../../docs/middleware.md#start-the-service),
run the client under a separate account with `--external`. This mode reads
environment variables directly and ignores the setup file. Supply
`TELEGRAM_BOT_TOKEN` and the service bearer `H_AGENT_TOKEN` through a
secret manager. Keep both out of the service's launch environment.

```sh
export TELEGRAM_ALLOWED_CHAT_IDS=123456789
export H_AGENT_PROVIDER=claude
export H_AGENT_URL=http://127.0.0.1:8765
h-agent telegram --external
```

Use a trusted HTTPS reverse proxy for remote access. Optional
`H_AGENT_PROFILE` and `H_AGENT_ACCOUNT` must be
[granted by the service](../../docs/service-policy.md). Restart after
changing grants or service capabilities.

## Verify from the repository root

The offline tests use Python, GNU Make, the actual HTTP service, disposable
vendor CLIs and a simulated Telegram transport. No bot token is required.

```sh
PYTHONPATH=h-app python3 -B -m unittest discover -s h-app/test -p 'test_telegram*.py'
python3 -B examples/telegram/test/installed.py
python3 -B examples/telegram/test/managed.py
```
