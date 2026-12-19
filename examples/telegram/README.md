# One h-agent in Telegram

Message one agent from your phone. The bot edits its reply as the agent
works, shows tool names, and puts **Stop** under the live message. Each
approved private chat gets its own list of saved conversations.

## Quick start

Install h-agent, your chosen vendor CLI and Python 3.10+. The Telegram
text client uses only the Python standard library. You can skip the optional
voice download. No Node.js, npm, Redis or public webhook is required.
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

When several compatible CLIs are installed, **Telegram CLIs** lets you
choose which ones to expose, including the default. Review the list before
accepting it. Each CLI may use its own login, incur charges and receive
prior exchanges. The bot checks availability at startup. Sign into each
hosted CLI as the user running the bot. Local inference excludes agy.

Codex may reject a directory outside a trusted Git checkout. When setup
creates a new workspace with Codex enabled and Git available, it initializes
an empty repository there unless the directory is already inside a repository.
Existing directories are left alone. If Codex rejects an existing workspace,
choose a trusted checkout in setup or initialize Git there yourself.

### Command permissions

**Allow unattended command execution? [y/N]** defaults to **no**. The vendor
can still run commands its own policy permits. Requests that require approval
may fail because the bot cannot relay an interactive CLI prompt. Sending
“yes” to the assistant cannot approve a blocked command.

**Yes** sets `AGENT_SKIP_PERMISSIONS=1` for the managed service. This skips
vendor approvals and can disable sandboxing. Every approved chat can then
request commands with your OS account's privileges, including changes outside
the workspace. Only enable it for trusted users in an isolated environment.
The saved choice overrides the launching shell. Telegram shows the setting
in **Settings** and `/status`. Only the operator can change it from setup.

After upgrading, stop the bot, rerun `h-agent telegram setup`, then start
`h-agent telegram` again. Press Enter to retain the saved token and IDs.
Old configs keep their single CLI and vendor permission checks until you
change them. The current conversation survives the upgrade. Earlier sessions
discarded from the old client's state cannot be recovered through this menu.
No SDK build is needed. From a checkout, use `./h-app/h-agent` instead.

### Local voice replies

Run `h-agent telegram setup` and answer **y** at the last question.

```text
Enable local voice replies with Bryce at 1.2×? [y/N]
```

On first setup, **Enter** keeps text only and skips all speech downloads.
On subsequent runs, Enter keeps the saved choice. Restart the bot with
`h-agent telegram` after changing it. This option applies to the managed bot.

Choosing **yes** uses Python's pip to install Piper and FFmpeg in a private
directory and downloads the [Bryce Medium English voice](https://huggingface.co/rhasspy/piper-voices/tree/main/en/en_US/bryce/medium).
Allow about 425 MiB of disk space. Setup checks the model files and tests
synthesis before saving your choice. The files live under
`~/.local/share/h-agent/telegram-voice/` (or `$XDG_DATA_HOME/h-agent/telegram-voice/`).
Disabling voice keeps them for reuse. If pip or compatible wheels are
unavailable, setup offers to save the other settings with text replies only.

Each private chat starts with voice on when enabled. Tap **🔊 Voice** or use
`/voice off` to mute your chat. The choice survives restarts and CLI changes.
The bot sends the complete text first. For successful replies it then reads
up to 600 characters as a voice note, with a short notice for longer answers.
The bot accepts text input only. It never reads out drafts or tool activity.

Speech runs locally on CPU, one clip at a time. The speech process exits
after each clip. No cloud speech service receives the reply. Telegram
receives both the text and the audio. If synthesis fails, the text stays
available.

## Keyboard

For example, a hosted setup with all four CLIs enabled might show the
following persistent keyboard. A dot marks the active CLI. Taps and inline
pickers do not spend an inference turn.

```text
[ 🤖 Claude ● ] [ ⚙️ Codex ] [ 💫 Agy ] [ 🚀 Grok ]
[      🎛 Model · Default     ] [ ⚡ Effort · High ]
[      🧠 Memory · 3 turns    ] [ 📊 Usage         ]
[      📂 Sessions            ] [ ✨ New chat      ]
[ 🛠 Activity · On ] [ ⚙️ Settings ] [ ❓ Help     ]
```

Try asking Claude to summarize an incident. Tap **Memory** and choose
**1 turn**, then tap **Codex** and ask for a second opinion. Only the
last question and answer are included, subject to the service's age and
byte limits. Switching keeps the same conversation and workspace. It
clears CLI-specific model, effort and optional profile choices.

| Command | What it does |
|---|---|
| `/start`, `/help` | Show the keyboard and short help. |
| `/cli`, `/cli codex` | Show enabled CLIs or switch directly. The selection persists for this private chat. |
| `/model`, `/effort` | Pick an advertised option or the service default. Local models are fixed by the service. |
| `/memory` | Choose the service default, Off, or a previous-exchange limit up to the operator's cap. Off still saves successful exchanges. |
| `/recall` | Compatibility shortcut toggling between Off and the service default. |
| `/sessions` | Reopen a named chat, rename it or confirm deletion of the active transcript. Deleting a conversation leaves workspace files intact. |
| `/rename Research` | Set a private display name for this session. The underlying session ID stays the same. |
| `/new` | Confirm a fresh conversation. The old one stays in Sessions. CLI, tuning and memory settings carry over. |
| `/activity`, `/activity on`, `/activity off` | Toggle or set live tool activity in the reply bubble for this private chat (independent of streamed text and voice). |
| `/voice`, `/voice on`, `/voice off` | Toggle or set spoken replies for this private chat when enabled in setup. |
| `/usage` | Show the last run's numeric counters and sums of reported token counters per CLI for this session since bot startup. Partial counts and overlapping counters are possible. |
| `/settings`, `/status` | Show active session, CLI, activity, model, effort, tool activity toggle, profile, memory and command policy. |
| `/profile` | Choose a service-granted tuning profile if available and not fixed by the operator. |
| `/cancel` | Request cancellation, just like **Stop**. This cannot undo commands already executed. |

After deleting a session, the bot shows **No active chat**. Open **Sessions**
to resume another conversation, or send a message to start a new one with
empty history. The bot remembers the last chat number across restarts. For
example, after deleting Chat 2, the next new session is Chat 3.

This version accepts text in private chats. A second prompt during a run gets
a busy reply. Other chats can still run. Once a prompt is admitted, the bot
adds a best-effort **👀** reaction to your message (off the polling thread,
even when Activity is muted) and refreshes Telegram's typing indicator while
working. For tool runs with Activity enabled (the default), the bot maintains a
compact rolling **🛠 Activity** timeline showing receipt, active/completed tool
steps (trimmed with a sliding window on long runs) and output completion, and
delivers the answer in a clean separate plain-text bubble below so the
completed tool progress stays visible. No-tool answers—and all runs when
Activity is muted via **🛠 Activity** or `/activity off`—stay in a single
plain-text bubble with no activity clutter, while streamed text and optional
voice remain independent. Long live streams show the latest tail while running,
then leave clean lossless plain text split at paragraph, line or word
boundaries within Telegram's UTF-16 limit. Live edits throttle and back off on
Telegram 429 rate limits without auto-retrying stale drafts in transport.
Tapping **Stop** or sending `/cancel` clears the button off the polling thread
and preserves any streamed partial text with a stopped footer without sending
partial cancelled text to voice or session memory. Errors and unknown outcomes
replace drafts instead of leaving unverified text behind. When local voice
replies are enabled, the bot shows Telegram's recording-voice indicator while
Bryce synthesizes the audio note. Streaming varies by provider; some return a
whole message at once. Tool activity shows tool names and states only—never raw
arguments, output or reasoning. The assistant's answer can still include
sensitive information.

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
- The service owns session text. The bot indexes only the sessions it created
  for each private chat. It stores chat IDs, handles, display names, selections
  and up to 100 recent update IDs per chat under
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

By default only `H_AGENT_PROVIDER` is enabled. To permit switching, set
`H_AGENT_TELEGRAM_CLIS=claude,codex` or another comma-separated subset
including the default. Command permissions are set by the external server.
The Telegram status screen cannot inspect or change that server's policy.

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
