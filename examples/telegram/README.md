# One h-agent in Telegram

Message one agent from your phone. The bot edits its reply as the agent
works, shows tool names, and puts **Stop** under the live message. Each
approved private chat gets its own persistent h-agent conversation.

The bot uses the [TypeScript SDK](../../sdk/README.md) and
[Telegram Bot API](https://core.telegram.org/bots/api#getupdates) long polling.
It needs outbound HTTPS, Node.js 22 and a running h-agent v1 service.
There is no public webhook, Redis, h-mesh, or additional runtime package.

## Start a private bot

**An approved user can ask the agent to execute shell commands.** Run the
service under restricted permissions in a dedicated sandbox. A workspace is
a starting directory, not a security boundary. All allowed users share the
same filesystem, tools and vendor credentials. Use separate deployments for
users who don't trust each other. Telegram receives your prompts and replies,
even with local inference.

1. Create a dedicated bot with [BotFather](https://t.me/BotFather). Keep its
   token separate from the service. Only one poller can use this bot. If it
   was previously used with a webhook, remove that webhook before starting.
2. Install h-agent and configure the vendor CLI or
   [local inference](../../README.md#local-inference-with-vllm-or-ollama)
   on the service side. Follow the [service setup](../../docs/middleware.md#start-the-service)
   for a dedicated workspace and token scope. For a local trial in an
   isolated Bash shell, start with the following commands in the repository
   root. Replace the workspace path.

   ```bash
   npm --prefix sdk ci
   npm --prefix sdk run build
   export H_AGENT_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
   H_AGENT_SERVE_TOKENS="{\"$H_AGENT_TOKEN\":\"telegram\"}" \
     env -u H_AGENT_TOKEN -u TELEGRAM_BOT_TOKEN h-agent serve \
       --workspace /path/to/agent-workspace --allow-launch --port 8765 &
   ```

3. In the same shell, supply your **numeric private chat ID** and bot token.
   Start the client, then open the bot in Telegram and send `/start`.

   ```bash
   export TELEGRAM_ALLOWED_CHAT_IDS=123456789
   export H_AGENT_PROVIDER=claude
   read -rs -p 'Telegram bot token: ' TELEGRAM_BOT_TOKEN; echo
   export TELEGRAM_BOT_TOKEN
   ./examples/telegram/h-agent-telegram.mjs
   ```

For a permanent setup, provision separate service and bot environments
through your secret manager. Keep the bot state and credentials out of the
agent's reach. To use the shorter command from this checkout, put a symlink
on your PATH after building the SDK.

```sh
mkdir -p "$HOME/.local/bin"
ln -s "$PWD/examples/telegram/h-agent-telegram.mjs" "$HOME/.local/bin/h-agent-telegram"
```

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

- `TELEGRAM_ALLOWED_CHAT_IDS` is required. Separate positive IDs with commas.
  Every message and button checks both the private chat ID and the sender.
- `H_AGENT_URL` defaults to `http://127.0.0.1:8765`. For remote access use a
  trusted HTTPS reverse proxy. `H_AGENT_TOKEN` is the service bearer token.
- `H_AGENT_PROVIDER` selects `claude` (default), `codex`, `grok` or `agy`.
  Optional `H_AGENT_PROFILE` and `H_AGENT_ACCOUNT` must be
  [granted by the service](../../docs/service-policy.md). Restart the bot
  after changing grants or service capabilities.
- The service owns session text. The bot stores chat IDs, session handles,
  selections and up to 100 recent prompt/recall update IDs per chat under
  `$XDG_STATE_HOME/h-agent/telegram/` (default `~/.local/state/h-agent/telegram/`).
  Preserve this directory and the service's home and scope across restarts.
- Updates are checkpointed before submission to prevent duplicate execution.
  A crash can lose a pending prompt or reply. The bot does not automatically
  resume or repeat in-flight work. Check the workspace before resending.
  Open a new menu if buttons have expired.

## Verify from the repository root

After building the SDK, run the offline suite. The installed test uses GNU
Make, the actual HTTP service and SDK, disposable vendor CLIs and a simulated
Telegram transport. No bot token is required.

```sh
node --test examples/telegram/test/*.test.mjs
python3 -B examples/telegram/test/installed.py
```
