<div align="center">

<img src="assets/banner.png" alt="H-AGENT" width="760">

<br/>

[![CI](https://github.com/h-network/h-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/h-network/h-agent/actions/workflows/ci.yml)
[![License: PolyForm Noncommercial 1.0.0](assets/badges/license.svg)](LICENSE)
![Agents: claude codex agy grok](assets/badges/agents.svg)
![Runtime: Bash 4+](assets/badges/bash.svg)

</div>

# h-agent

`h-agent` launches Claude Code, Codex, agy or [Grok Build](https://github.com/xai-org/grok-build) with consistent unattended-mode
flags. It supports local command logging, forks sessions, tunes
reasoning effort, and can point Claude Code, Codex or Grok at a
[local inference endpoint](#local-inference).

The wrapper is standalone: it does not create a user, change identity, or
assume a particular username or home path. The selected CLI runs as the caller
and keeps the caller's `HOME`. Claude Code, Codex and Grok use
[private configuration directories](#vendor-accounts) by default.

> **New here?** The [**Quickstart**](https://github.com/h-network/h-agent/wiki)
> walks through install → first run → reading the command log.

## Install

Install for the current user with one command:

```sh
curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/main/install.sh | bash
```

To pin the installer and its h-agent files to one commit, use the
default sources with no `H_AGENT_REPOSITORY` or URL overrides. This example
uses a tested snapshot, not an official release.

```sh
sha=ad687d6795845616874663d590be2ac4ddae9c8c
installer=$(curl -fsSL "https://raw.githubusercontent.com/h-network/h-agent/$sha/install.sh") &&
  H_AGENT_VERSION="$sha" bash -c "$installer"
```

The shell runs the installer only after the download succeeds.
`H_AGENT_VERSION` on `bash` selects the same commit for the payload.
Vendor CLI versions are separate from this pin. This historical snapshot
predates `serve` and Telegram setup. For those features, use a checkout
containing them and follow the [Telegram guide](docs/serve.md#telegram-setup).

This installs `h-agent` plus Claude Code `2.1.311`, Codex CLI `0.166.0`,
Grok Build `1.0.112` and the latest agy available from its official installer.
Claude Code, Codex CLI and Grok Build are
left untouched when the exact versions are already installed. Installation does
not require `sudo`.

Set `GROK_VERSION` to select another Grok release. The installer uses the
[official Grok installer](https://x.ai/cli/install.sh) and links only
`grok` into `~/.local/bin`. The vendor's extra aliases stay in `~/.grok/bin`.
An existing, separately managed `~/.local/bin/grok` at a different version
is left in place and reported in the install summary. If you already manage
your own CLIs, use `H_AGENT_INSTALL_CLIS=0` and put the official `grok`
executable on `PATH`.

Each CLI is installed independently: if one fails to download or install (a
dead installer URL, a bad release, etc.), the installer prints which one
failed and why, then continues with the rest — the other CLIs, `h-agent`
itself, `seedProfile`/`setupConfigDir`, and config seeding all still run. The
script only exits nonzero, with a final ok/failed summary, after everything
else has been attempted.

**Upgrading?** Sign in separately for the private default, for example with
`h-agent account login codex default`. Running `codex` directly still uses
its native configuration. h-agent leaves earlier settings and hooks in place,
including any global agy hooks. It never migrates credentials or history.

`install.sh` uses Python 3.8+ to create missing files under
`${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/accounts/<cli>/default/` only.

- Claude gets `.claude.json` with onboarding complete and trust for the
  installer's working directory, `settings.json` with a 500k auto-compact
  window for the default Sonnet/Opus models, and `statusline.pl` (Perl with
  `JSON::PP`).
- Codex gets `config.toml` with update checks off and the unattended
  [permission settings](#use).
- Grok gets `hooks/h-agent-capture.json`. agy gets no global hooks.

Seeding runs before vendor installers. An unsafe configuration directory
stops installation before any vendor installer runs. Reinstalling preserves
existing configuration files in full. Seeding ignores inherited
vendor directories and named accounts. Vendor binary installers and the
CLIs themselves can still create their own files or run first-time setup.

Choose a different h-agent prefix or stage a package by setting the same
variables supported by the Makefile:

```sh
curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/main/install.sh | \
  PREFIX=/opt/h-agent DESTDIR=/tmp/package-root bash
```

`H_AGENT_VERSION` and `H_AGENT_REPOSITORY` select the Git ref and repository
for the payload only. `H_AGENT_INSTALL_URL` overrides the launcher URL and
sets the base for sibling downloads.
`seedProfile`, `setupConfigDir`, their shared library,
`h-agent-launch-profile.sh`, and `h-agent-capture`
download as siblings of that URL by default (same directory, their own
filenames). Override them individually with `H_AGENT_SEEDPROFILE_URL`,
`H_AGENT_SETUPCONFIGDIR_URL`, `H_AGENT_PROFILELIB_URL`, `H_AGENT_LAUNCHPROFILE_URL`, and
`H_AGENT_CAPTURE_URL` if they live elsewhere.
Keep all the `h_agent_*.py` modules from `h-app/` at the same download
location. Both installation methods place them beside the launcher.
Set `H_AGENT_INSTALL_CLIS=0` to install only the h-agent scripts, without any
CLI. When `DESTDIR` is set, the installer stages only those scripts and never
changes the invoking user's CLI installations or configuration. Set
`H_AGENT_SEED_CONFIG=0` to skip seeding independently of CLI installation.
With that option or `make install`, the first private default launch creates
the directory if needed and leaves initial configuration to the CLI.

On this branch a normal online `install.sh` run also tries to install
the pinned h-ui package for Telegram. Set `H_AGENT_INSTALL_UI=1` to require
it or `H_AGENT_INSTALL_UI=0` to skip it. The default skips h-ui with
`H_AGENT_INSTALL_CLIS=0`, a `file:` launcher source or `DESTDIR`. For an
offline h-ui archive, see [Telegram setup](docs/serve.md#telegram-setup).

System-wide (typically requires elevated permissions):

```sh
make install
```

For one user, choose a prefix inside that user's home directory:

```sh
make install PREFIX="$HOME/.local"
export PATH="$HOME/.local/bin:$PATH"
```

Packagers can set `DESTDIR`, `PREFIX`, or `bindir` independently. To stage a
package, for example:

```sh
make install DESTDIR=/tmp/package-root PREFIX=/usr
```

The target machine must provide Bash 4 or newer. A Makefile installation does
not install the agent CLIs; use the one-line installer above or provide a
supported CLI on `PATH`.

## Use

```sh
h-agent                 # AGENT_CLI, or claude by default
h-agent claude --resume
h-agent agy
h-agent codex
h-agent grok
h-agent setup claude             # add default and work logins in one session
h-agent account list claude      # show the account names
h-agent fork                    # fork your most recent claude session
h-agent fork <session-id>       # fork a specific session (original untouched)
h-agent fork codex [<id>]       # same for codex (fork subcommand; unverified)
h-agent fork grok [<id>]        # fork the latest Grok session or a specific ID
h-agent mcp add NAME --url URL --token-file FILE   # register an MCP server once
h-agent mcp add NAME -- cmd args                   # ...or a stdio server
h-agent mcp list                                   # also: remove
h-agent codex mcp list          # a CLI's own mcp command
h-agent probeProvider http://localhost:8000
h-agent probeProvider http://localhost:8000 my-model
h-agent --log                   # print the capture log
h-agent --log claude            # only claude's entries
h-agent --help
```

**Use an external sandbox for unattended runs.** `AGENT_SKIP_PERMISSIONS=0`
omits the launcher's unattended flags. Codex can still read
`approval_policy = "never"` and `sandbox_mode = "danger-full-access"` from
the seeded private `config.toml`. Check both settings before relying on
approvals or sandboxing. With capture enabled, the launcher still bypasses
Codex hook trust.

All configuration is supplied at runtime, so the same installation works for
any account and home directory:

- `AGENT_CLI`: default CLI (`claude`)
- `AGENT_ACCOUNT` selects a [vendor account](#vendor-accounts) for the launch.
- `AGENT_SKIP_PERMISSIONS`: `1` to add unattended-mode flags (default), `0` not to
- `AGENT_CLAUDE_TOOLS`: space-separated Claude tool list; empty means unrestricted
- `AGENT_IDLE_COMPACTION`: `0` (default) turns claude's idle compaction off for the launch, `1` leaves it on; passed via `--settings`, so it beats `settings.json`
- `AGENT_EFFORT` sets reasoning effort for all four CLIs. It defaults to `high`. An empty value uses the CLI's default. Claude and agy take `--effort`, Codex takes a `-c model_reasoning_effort` override and Grok takes `--reasoning-effort`. Supported values depend on the selected model.
- Set `AGENT_PROVIDER_URL` and `AGENT_PROVIDER_MODEL` together to select a [local endpoint](#local-inference) and its model.
- `AGENT_PROVIDER_SMALL_MODEL` optionally selects Claude's background model
  only when `AGENT_PROVIDER_URL` and `AGENT_PROVIDER_MODEL` supply the route.
  A profile route uses its own model for background tasks.
- `AGENT_PROVIDER_TOKEN` supplies an optional endpoint token for Claude and
  Codex. Leave it unset for local Grok launches.
- `AGENT_CAPTURE` enables logging by default. Set it to `0` to disable logging.
- `AGENT_CAPTURE_FILE`: capture log path (default `~/.local/state/h-agent/commands.jsonl`)
- `AGENT_NAME`: instance label recorded as `name` in each log entry (e.g. a framework's per-agent name)

### Headless runs

Use `h-agent run [claude|codex|agy|grok] [options] <prompt|->` for one
headless task. Omit the CLI to use `AGENT_CLI` (default `claude`); an unsupported
`AGENT_CLI` is rejected with status 2. Put the
prompt last, quoted as one argument, or use `-` to read stdin through EOF.

```sh
h-agent run claude "Summarize this repository"
h-agent run agy --effort low "Explain the last change"
printf '%s\n' "Review the current diff" | h-agent run codex -
```

`run` applies the same [launch profile](#launch-profiles), account, working
directory, MCP configuration and capture settings as an interactive launch.
Plain runs pass the prompt on stdin and preserve native output and exit
status. Claude uses `-p`, Codex uses `exec`, agy reads piped text and Grok
uses `--prompt-file /dev/stdin`. Use `run --json` or `run --stream` for
[shared output formats](#output-and-conversation-history). Direct commands such as
`h-agent claude -p "Summarize this repository"` keep their existing behavior
and skip launch profiles.

In the Codex 0.166.0 lab configuration, both native and wrapped `exec`
omitted the TUI tools `list_mcp_resource_templates`, `list_mcp_resources`,
`read_mcp_resource` and `mcp__codex_worktrees`. The `exec` banner showed
`approval: never` even with `on-request` configured. The check did not
exercise tool approvals. With `AGENT_SKIP_PERMISSIONS=0`, Codex can reject
an untrusted working directory outside a Git repository.

#### Which history is saved?

Only `h-agent run --session NAME` saves a conversation in h-agent's local
JSONL store. That file provides continuity across vendors and accounts,
even when the vendor saves no transcript. Standalone prompts and
caller-managed JSON history create no h-agent transcript.

Native history depends on the CLI. These results apply to `h-agent run`,
including plain, structured and named-session runs. Interactive launches
and direct commands such as `h-agent claude -p` keep their native defaults.

| CLI | Native history behavior |
| --- | --- |
| Claude Code 2.1.311 | h-agent adds `--no-session-persistence`. Tests found no project transcript. Configuration backups and telemetry files were still written. |
| Codex 0.166.0 | h-agent adds `exec --ephemeral`. Tests found no rollout or thread history. Local databases and lock files were still created. |
| Grok 1.0.112 | Grok saved the prompt in its chat transcript and prompt history. `--no-memory` does not suppress these files. |
| agy 1.6.1 | A plain run saved both prompt and reply in the conversation database and transcript logs. No per-run suppression switch was verified. |

These controls leave [command capture](#command-capture), caches,
diagnostic logs, caller-managed storage and provider retention policies
unchanged. A run can still leave sensitive data on disk.

#### Output and conversation history

Plain runs use Bash. Adding `--json`, `--stream`, `--input-format`,
`--session` or a history limit selects a local Python 3.8+ runner. Its
standard-library adapters start a fresh CLI and read native events. The
launcher applies the same profile in both paths. Use `--effort` for a
one-run override and the vendor's `--model` to select a model.

`run` reserves `--json` for h-agent. For native JSON, invoke the CLI
directly through the launcher, e.g. `h-agent codex exec --json -`.
The Python runner chooses the native output format itself. Do not mix
its options with a vendor output-format flag.

- With no output flag, the runner prints the final answer as text.
- `--json` prints one object with `run_id`, `provider`, `status` and
  `duration_ms`. Success adds `response`, failure adds `error` with a code
  and message, and cancellation adds neither. Optional fields include
  `model`, `vendor_session_id`, native `usage`, `usage_is_incomplete`,
  `history_turns_included` and `history_truncated`. For successful Claude
  runs, both output formats prefer the model ID on the primary assistant
  reply and fall back to the startup model when that ID is absent.
- `--stream` instead emits JSON Lines with `run_id`, `provider`, `sequence`
  (starting at 1) and `type`. Between `run.started` and one terminal event
  (`run.completed`, `run.failed` or `run.cancelled`), the runner reports
  available assistant text and tool progress. The terminal event carries
  the final result. Tool events omit arguments and output.

Use the terminal result for persistence. The runner exits 0 after success
and any local commit, 1 on failure, 2 for invalid input, 127 for a missing
executable and 130 on cancellation. Diagnostics go to stderr.

For `--json`, read `error.code` when `status` is `failed`. For `--stream`,
read the same field on `run.failed`. The message is for display.
`error.exit_code`, when present, is the child process exit status.
A failed tool can be followed by a successful answer. Use the run's
terminal status to decide whether to keep the result.

For Claude Code 2.1.311, these codes require a failed API terminal result
whose HTTP status matches the latest native API error and its category.

| `error.code` | Native evidence |
| --- | --- |
| `auth_required` | Authentication failure with HTTP 401 |
| `rate_limited` | Rate limit with HTTP 429 |
| `provider_error` | Server error with HTTP 5xx |

A 403, a 404, or missing or conflicting status information can still yield
`vendor_error`. A 404 alone cannot identify an invalid model. h-agent does
not infer a timeout or classify failures from diagnostic text. Codex retry
messages can precede a successful or cancelled turn.

A nonzero child exit without a native failure result can yield `vendor_failed`.
Invalid input can exit 2 with diagnostics on stderr before any structured
output. A cancelled run has neither `error` nor `response`.

In the Python runner, SIGINT or SIGTERM cancels the run. The runner sends
SIGTERM to the CLI's process group. It sends SIGKILL if the CLI is still
running three seconds later. A cancelled run adds no session row. Once the
commit starts, a late signal does not undo it. A plain run without these
options execs the CLI directly, so signals reach the CLI itself.

```sh
h-agent run --session research "What causes this failure?"
h-agent run codex --session research --history-turns 2 --json "Suggest a fix."
h-agent run agy --session research --history-age 2h --stream "Review the fix."
```

A session name selects `~/.h-agent/sessions/NAME.jsonl` across vendors,
accounts, profiles and workspaces. Use separate names for unrelated work.
Names are 1–200 ASCII letters, digits, underscores, hyphens or dots, without a leading
dot or `..`. The private file contains plaintext. A per-session lock covers
recall through commit. Each successful turn adds one line with `run_id`,
UTC `completed_at`, the original `prompt` and the final `response`. Failed
and cancelled turns add nothing.

Local recall defaults to three complete exchanges, 30 KiB and no age
cutoff. Set `--history-turns`, `--history-bytes` (e.g. `16K`) or
`--history-age` (e.g. `30m`, `2h`, `7d`) independently. Zero skips recall
but still records a successful local turn. The newest eligible pairs that
fit are quoted in chronological order. The UTF-8 byte budget includes
headings, labels and quoting. The current prompt follows once, outside
the budget.

List or forget these local sessions:

```sh
h-agent session list            # research
h-agent session list --json     # ["research"], or [] when there are none
h-agent session forget research
```

`forget` deletes only that session's local transcript, silently. It never
touches a vendor's own sessions. It refuses at once while an `h-agent run`
holds the session, and reports a session that does not exist. Errors go to
stderr with status 1; invalid usage exits 2. These commands start no CLI and
read no launch profile.

For caller-managed history, use `--input-format json -` without `--session`.

```sh
h-agent run --input-format json --json - <<'REQUEST'
{"prompt":"Which color?","history":[
  {"role":"user","content":"Remember blue."},
  {"role":"assistant","content":"OK","completed_at":"2026-12-16T10:00:00Z"}
]}
REQUEST
```

Supply a nonblank `prompt` and optionally an oldest-first `history` of
complete user/assistant pairs. Use UTC `completed_at` on every
assistant message when filtering by age. Otherwise timestamps are optional.
All supplied pairs are included unless you set limits.
The caller owns persistence. Plain input remains text even if it looks
like JSON.

### Serve one agent over HTTP

Run `h-agent serve --port 8765 research` in the working directory you want
the agent to use. It binds to `127.0.0.1`. Omit `--port` for a free port.
The server prints its address and a temporary bearer file path on stderr.
Keep the bearer private. Anyone who has it can run the agent with the
server's tools and access its conversations.

Send `{"prompt":"Say hello."}` to `POST /api/v1/runs` for the default
session. Select another CLI with `provider` or start another conversation
with `conversation_id`. Follow the returned run ID over SSE or read its
final result with GET. Only one turn can run at a time.

See the [REST and SSE guide](docs/serve.md) for a token-safe curl walkthrough,
session history, management commands, containers and h-ui setup. The
[OpenAPI 3.1 contract](api/v1/openapi.yaml) describes the wire format.
Use a checkout containing these routes. The pinned install example above
predates `serve`.

### Telegram bots

After [installing h-ui](docs/serve.md#telegram-setup), pair a bot once,
then start it from the agent's working directory.

```sh
h-agent setup telegram work
h-agent serve --client telegram:work ospf
```

The hidden prompt accepts the BotFather token. Open the pairing link in
your private chat, press Start and confirm the chat ID in the terminal.
The approved chat can run tools with your OS account's access.

Send `/menu` to see the available CLIs, model, effort and memory controls.
Changing CLIs keeps the same session. Use `/settings` to check the active
selection and `/cancel` to stop a turn.

Use a separate name and bot token for each additional bot. The bot, vendor
account, launch profile and session are independent. Omit the name in both
commands to use the default. See [selection and storage](docs/serve.md#telegram-setup)
for the existing environment variables and running multiple bots.

### Grok Build

Sign in to the selected Grok directory with `h-agent grok login`.
Run `h-agent grok --version` to check the selected binary.

```sh
h-agent grok                                      # interactive
AGENT_CLI=grok h-agent -p "Summarize this repo"   # one shot
h-agent grok -p "What changed?" --output-format json
h-agent grok -p "Review the diff" --output-format streaming-json
AGENT_SKIP_PERMISSIONS=0 AGENT_EFFORT=medium h-agent grok
h-agent grok --continue
h-agent fork grok
h-agent --log grok
```

Direct `h-agent grok -p` calls pass through [Grok's native output](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/14-headless-mode.md),
stdin and exit status. `json` returns a single object. `streaming-json` emits
one event per line. Grok's default launcher flags are `--always-approve` and
`--reasoning-effort high`. An explicit `--permission-mode`, `--effort` or
`--reasoning-effort` takes precedence over the corresponding default.
`AGENT_SKIP_PERMISSIONS=0` leaves approvals to Grok. The launcher leaves
Grok's sandbox settings alone. Use `AGENT_EFFORT=''` for a model that
doesn't support effort levels.

`h-agent fork grok` uses `--continue --fork-session`. Supplying an ID
uses `--resume ID --fork-session`. Grok keeps its own session files.
Use a [named account](#vendor-accounts) for a separate Grok configuration
directory. Prepare its capture hooks separately if you need command logging.

### MCP servers

Use `h-agent mcp add` to register a local stdio command or an explicit
HTTPS endpoint. The registry requires `jq` and defaults to
`~/.config/h-agent/mcp.json`. Set `AGENT_MCP_FILE` to use another file.

```sh
h-agent mcp add localdocs -- python3 /opt/tools/docs_server.py
h-agent mcp add publicdocs --url https://docs.example.org/mcp
h-agent mcp add issues --url https://issues.example.org/mcp --token-env ISSUES_TOKEN
h-agent mcp add wiki --url https://wiki.example.org/mcp --token-file "$HOME/.config/wiki/token"
h-agent mcp list
```

For bearer authentication, choose either a token file or the name of an
exported variable. h-agent reads it at launch and skips the entry if the
token is missing or empty. Stdio `--env KEY=VALUE` entries are stored
literally, so keep secrets out of them.

Claude and Codex receive registry entries per launch. Grok saves missing
entries in its user configuration and stores a reference to the bearer
variable. It keeps existing same-name entries and warns on conflicts.
To replace or remove one, update the registry and remove the native
entry in the same Grok account.

```sh
h-agent mcp remove wiki
h-agent grok mcp remove --scope user wiki
```

#### Provider-managed connectors

Interactive launches and `h-agent run` (including `serve` turns) ask the CLI
to disable provider-managed connectors by default. To use native discovery,
set `"cloud_mcp": true` in a [launch profile](#launch-profiles). This
doesn't force connectors on. Direct native management commands skip the
profile. agy keeps its own MCP configuration and ignores the registry.

| CLI | Default request | Explicit launch override |
| --- | --- | --- |
| Claude | `ENABLE_CLAUDEAI_MCP_SERVERS=false` | An existing value of that variable wins |
| Codex | `-c features.apps=false` | A native `features.apps` override, `--enable apps` or `--disable apps` wins |
| Grok | `GROK_MANAGED_MCPS_ENABLED=false` and `GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED=false` | Each existing variable wins independently |

These preferences leave explicitly registered stdio and HTTPS servers
available. `AGENT_MCP=0` independently skips h-agent registry loading and
token resolution. Neither control removes existing registrations, filters
project or plugin servers, blocks network access or guarantees isolation.

### Command capture

When the hooks are configured, h-agent logs session boundaries and shell
commands to a local JSON Lines file. Capture is enabled by default for
supported launches. Use `AGENT_CAPTURE=0` to disable launcher wiring.

- **Claude** — inline per launch via `--settings` (merged with your settings).
- **Codex** — inline per launch via a `-c` TOML override plus
  `--dangerously-bypass-hook-trust` (Codex requires hooks to be trusted, and
  that can't be set through `-c` — consistent with h-agent already running Codex
  in bypass mode).
- **agy** uses native configuration. h-agent installs no global hook and
  skips automatic MCP registration. A previously installed hook in
  `~/.gemini/config/hooks.json` may still capture direct agy runs.
- **Grok** uses `$GROK_HOME/hooks/h-agent-capture.json`. The installer
  creates it only in the private default. Other roots need their own hook.
  It runs the capture script when h-agent supplies its path.

One capture script serves all four. It converts each CLI's payload into a
record containing **commands and metadata
only** — event, tool name, the command, the tool-use/session ids, and the cwd.
Prompts and tool output are never logged. The log is created mode `600` at
`AGENT_CAPTURE_FILE`. agy hooks are synchronous and require a control response,
which the capture always emits first, so capture can never block or deny an agy
tool call.

Capture never interferes with the agent: the hook always exits successfully,
tolerates malformed input and an unwritable log, and needs no `jq`. It parses
payloads with `perl` (core `JSON::PP`); without `perl` it still records a
minimal, payload-free line per event. Note that logged commands can contain
secrets — the log is local and private, but it is plaintext.

To distinguish agents a framework spins up, set `AGENT_NAME` when launching:
each log entry then carries a `name` field, and the `[agent]` tag becomes
`[agent:name]`.

```sh
AGENT_NAME=researcher h-agent claude
```

Read the log back with `h-agent --log`, which prints one line per event
(timestamp, agent/name, short `#session`, event, tool, command). Pass a filter
to narrow to one CLI, one `AGENT_NAME`, or a session id (whole or a leading
prefix like the short `#id`), e.g. `h-agent --log claude`,
`h-agent --log researcher`, or `h-agent --log abcd1234`. It reads
`AGENT_CAPTURE_FILE`, formats with `perl` when available, and otherwise prints
the raw JSON Lines.

Codex hook dispatch has been reported to be unreliable in some front-ends, so
confirm commands actually appear in the log for your Codex version.

### Probe a local provider

Run `h-agent probeProvider` (alias `probe-provider`) to check a local server
on demand. It uses `curl` and `jq` to list models through `/v1/models` or
Ollama's `/api/tags`, then sends a short inference request for each
eligible API. No native CLI is required. Normal launches skip this probe.

```sh
# Check one API for a model listed by the endpoint.
h-agent probeProvider --cli codex http://localhost:8000 my-model

# Choose a model interactively and save a named launch profile.
h-agent probeProvider http://localhost:8000 --save-profile local-35b

# Recheck the saved endpoint and model without changing the file.
AGENT_LAUNCH_PROFILE=local-35b h-agent probeProvider

# Use the profile for one launch after checking the Codex result.
AGENT_LAUNCH_PROFILE=local-35b h-agent run codex "Summarize this repository"
```

With a URL, omit the model ID to check the first listed model. When
saving from a list of several models, choose one at the terminal or pass
its exact ID after the URL. Noninteractive saves require the ID if several
models are listed. Without a URL, explicitly set `AGENT_LAUNCH_PROFILE`
to a profile with a local endpoint and model. This form is read-only.

**Check the result for your CLI.** One passing route is enough to save,
even if another fails. Use `--cli claude`, `--cli codex` or `--cli grok`
to require a specific API. Grok is skipped if a token is supplied or
discovery used Ollama's tags. agy does not support local routing. A passing
[API check](#local-inference) confirms that a request using the chosen
model ID returned the expected response shape. It cannot independently
verify which model served the request. Tool support, full CLI operation
and model capacity remain untested.

Only `--save-profile NAME` writes a [launch profile](#launch-profiles).
It saves the normalized `provider_url` and `model`. If `/v1/models` reports
a valid `max_model_len`, enter `y` or `yes` at the terminal to save it as
`context_window`. Enter `n` or press Enter to save without a window.
EOF at the prompt cancels the save. Noninteractive saves and models with
no advertised size omit the window. [CLI limits](#model-capacity-and-compaction)
still apply.

The file is private (mode `0600`). Replacement requires explicit confirmation
at a terminal and discards **all previous preferences**, including permission
settings. Omitted preferences return to built-in defaults. Saving leaves native
settings and `AGENT_LAUNCH_PROFILE` unchanged. The name `default` applies
to subsequent launches with no selector, so choose another name for opt-in use.

Discovery allows 10 seconds per listing. `PROBE_TIMEOUT` sets the timeout
per API check (default 90 seconds). Supply `AGENT_PROVIDER_TOKEN` through
the environment for authenticated Claude or Codex endpoints. After a
passing check the probe prints shell exports for the endpoint and model
only. It never prints or saves the token.

Exit status is 0 when a route passes and any requested save succeeds,
1 for failed checks or a refused or failed save, and 2 for invalid usage.

### Launch profiles

Interactive sessions (including resume and fork) and `h-agent run` share
one set of preferences. Set `AGENT_LAUNCH_PROFILE` to the file name without
the `.json` suffix. For example, use the same profile in both modes.

```sh
profiles="${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/profiles"
mkdir -p "$profiles"
printf '%s\n' '{"effort":"medium","skip_permissions":false}' >"$profiles/review.json"
AGENT_LAUNCH_PROFILE=review h-agent claude
AGENT_LAUNCH_PROFILE=review h-agent run claude "Summarize this repository"
```

With the selector unset or set to `default`, h-agent uses `default.json` if
present. Otherwise it uses the built-in settings without requiring `jq`.
Each file overrides only the built-in settings. Named profiles never inherit
from `default.json`. Explicit CLI and environment choices take precedence,
including `AGENT_SKIP_PERMISSIONS=0`. An empty `AGENT_SKIP_PERMISSIONS`
retains its legacy value of `1`.

| JSON field | Built-in setting |
| --- | --- |
| `provider_url` | Unset. Use the CLI's configured provider |
| `model` | Optional unless `provider_url` is set |
| `effort` | `"high"` |
| `skip_permissions` | `true` for externally sandboxed sessions |
| `memory`, `subagents`, `web_search` | `false` requests disabling each feature where supported. `true` leaves native behavior in place |
| `cloud_mcp` | `false` requests disabling [provider-managed connectors](#provider-managed-connectors). `true` leaves native behavior in place |
| `auto_compact` | Target 600000 tokens where supported |
| `context_window` | Unset. Optional model capacity in tokens. See [local inference](#local-inference) |

agy keeps its native memory, subagent and web search behavior. For hosted
models, Grok rounds the compaction target to the nearest whole percentage
only when a suitable context window is supplied.

Files require `jq` and one JSON object. Use single-line strings for model
and effort, booleans for switches, and token counts from 1 to 999999999 (integers only).
Names may contain letters, digits, underscores, hyphens and dots, with no
leading dot or `..`. Missing named files, invalid fields and unknown keys
stop the launch. Keep credentials out of these files. Launch profiles leave
login directories, explicit MCP registrations, capture hooks and idle compaction settings alone.

### Local inference

Interactive sessions and `h-agent run` (including `--json` and `--stream`)
use the same local route. Choose a server that supports the CLI's native
protocol. The launcher performs no protocol conversion or model discovery
and rejects local routes before starting agy.

| CLI | Required local routes |
| --- | --- |
| Claude Code | Anthropic Messages at `/v1/messages` |
| Codex | OpenAI Responses at `/v1/responses` |
| Grok (token-free endpoints only) | Model catalog at `/v1/models` and Chat Completions at `/v1/chat/completions` |

Save the endpoint and its exact model ID together. Replace the example
values with your server's details.

```sh
profiles="${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/profiles"
mkdir -p "$profiles"
cat >"$profiles/lab.json" <<'JSON'
{
  "provider_url": "http://127.0.0.1:8000",
  "model": "your-model-id",
  "skip_permissions": false
}
JSON
AGENT_LAUNCH_PROFILE=lab h-agent codex
AGENT_LAUNCH_PROFILE=lab h-agent run codex --json "Summarize this repository"
```

Use an HTTP or HTTPS base URL with an optional port and path. Omit
credentials, query strings and fragments. A trailing `/v1` is accepted.

A nonempty `AGENT_PROVIDER_URL` requires `AGENT_PROVIDER_MODEL`. Together
they override the profile's endpoint and model without inheriting its
model capacity. Explicit native model selections still take precedence.
Codex rejects conflicting provider, profile or remote options, including
`--oss`, `--local-provider`, `--profile`, `--remote` and equivalent provider
or base URL settings passed through `-c`.

#### Local authentication and network access

The same rules apply whether a profile or the environment selects the
endpoint. The launcher prints the endpoint and model on stderr.

- **Claude Code and Codex** accept `AGENT_PROVIDER_TOKEN` from the environment.
  Set it only for the intended endpoint. Without it, Claude uses a placeholder
  and Codex omits authorization. For local Claude launches, h-agent clears
  conflicting Bedrock, Vertex, Foundry and OAuth settings in the child process.
- **Grok requires an endpoint that accepts requests without a secret.** A
  nonempty `AGENT_PROVIDER_TOKEN` stops the launcher with exit 3 before Grok
  starts. With `run --json` or `run --stream`, the runner exits 1 and reports
  `error.exit_code` of 3. Unset the variable for Grok. If the endpoint
  requires a token, use Claude or Codex. The launcher sets a fixed, nonsecret
  `XAI_API_KEY` placeholder in the Grok child and clears
  `GROK_AUTH_PROVIDER_COMMAND`. In tests, Grok 1.0.112 left saved credentials
  unchanged and created no new authentication file.

Local routing applies to primary inference. Grok also sent session title
requests for `grok-4.6` to the local `/v1/responses` route. Both Grok and
Codex attempted auxiliary connections to hosted services in testing.
The test proxy blocked those connections before any payload was observed.
Use network controls if you need to restrict outbound traffic.

#### Model capacity and compaction

Set `context_window` only if you know the local model's capacity in tokens.
Omit it to keep the CLI's native window. Hosted launches always leave
capacity to the vendor.

**Claude Code** receives `context_window` through
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` unless already set. With automatic
compaction enabled, this applies to unrecognized model IDs without the
`[1m]` suffix. Claude's separate `--autocompact` window includes a
33000-token reserve above the target.

**Grok 1.0.112** reported a 256K window and an 85% auto-compaction
threshold for the local catalog model in testing.
It has no per-launch window override for this route. h-agent warns when
a local profile supplies `context_window` and leaves Grok's native window
and compaction settings in place.

**Codex** receives an explicit local `context_window` as
`-c model_context_window=N` unless you set it natively. h-agent preserves
the native catalog and model instructions and imposes no cap of its own.

In offline tests with Codex 0.166.0 and the uncatalogued local model ID
`qwen4-35b-a3b-obliterated`, Codex reported 95% of the requested window
as usable, up to 258400 tokens. This limit applies to the tested setup.

| Requested window | Usable tokens reported by Codex |
| --- | ---: |
| 128000 | 121600 |
| 200000 | 190000 |
| 272000, 300000 or 1048576 | 258400 |
| Omitted | 258400 |

`auto_compact` sets a separate target for summarizing history, defaulting
to 600000 tokens where supported. The CLI may compact earlier. A successful
launch with this target does not verify that the model can accept that many
tokens. Codex uses `model_auto_compact_token_limit` for this setting.

### Vendor accounts

Claude Code, Codex and Grok use a private `default` account for interactive
launches, native subcommands and `h-agent run`. Run setup in a terminal
for each CLI. For example, enter the following answers for two Claude
accounts. Tokens are hidden while you type.

```text
$ h-agent setup claude
Profile name [default]: default
Claude OAuth token (hidden, Enter to skip): <first token>
Add another profile? [y/N] y
Profile name: work
Claude OAuth token (hidden, Enter to skip): <second token>
Add another profile? [y/N] n
```

```sh
h-agent account list claude
h-agent claude                                   # default
AGENT_ACCOUNT=work h-agent claude                 # interactive
h-agent run claude --account work "Hello"         # one turn
AGENT_ACCOUNT=work h-agent serve research         # server default
```

Each name selects a separate CLI configuration directory. `claude/work`
and `codex/work` have independent logins. Use `--account` to choose a
login and `AGENT_LAUNCH_PROFILE` to choose model and behavior settings.
Session history still belongs to the session name and can cross accounts.

| Setup command | Hidden input | Native sign-in option |
| --- | --- | --- |
| `h-agent setup claude` | Claude OAuth token from `claude setup-token` | Claude browser login |
| `h-agent setup codex` | OpenAI API key passed to `codex login --with-api-key` on stdin | Codex device code |
| `h-agent setup grok` | xAI API key | Grok login |
| `h-agent setup agy` | None | Opens agy's single native login |

Press Enter at the hidden prompt to keep an existing token. Without a saved
token, choose whether to sign in now. Answering no prepares the directory
and leaves any existing native login intact. Each account is saved separately.
`account list` shows the implicit default and private account names without
calling the provider or checking sign-in.

Claude and Grok tokens are stored in plaintext in the selected private
directory as `.h-agent-token` (mode `0600`). Rerun setup for the same
name to replace the token, or enter `-` and confirm to clear just that
token. Codex manages its own credentials. Grok prefers an active native
session over an API key.

For hosted interactive sessions and runs, the selected CLI receives
`CLAUDE_CODE_OAUTH_TOKEN` or `XAI_API_KEY` in its environment. Its child
processes may inherit the value. Local inference, an inherited CLI directory
without an explicit account, and native management commands skip injection.
Explicit hosted credentials and endpoint overrides take precedence for the
default account. The named-account conflict checks below still apply.

You can also prepare an account or start the native sign-in directly.

```sh
h-agent account prepare codex work
h-agent account login codex work
h-agent account status codex work
AGENT_ACCOUNT=work h-agent codex
h-agent run codex --account work --json "Summarize this repository"
```

`prepare` only creates the empty directory and prints its path. It is
safe to repeat and optional before `login`. To sign in directly, run
`h-agent account login <cli> NAME [native login options]`. After checking
for conflicts, h-agent prepares the directory and starts the vendor's
sign-in command. For accounts other than `default`, status and ordinary
launches require an existing directory.
Preparation alone does not sign you in. The vendor handles a missing login
at launch without a separate status check.

| CLI | Directory variable | Native login | Status |
| --- | --- | --- | --- |
| Claude Code | `CLAUDE_CONFIG_DIR` | `claude auth login` | `claude auth status` |
| Codex | `CODEX_HOME` | `codex login --device-auth` | `codex login status` |
| Grok | `GROK_HOME` | `grok login` | Local `auth.json` file check |
| agy | Default only | `agy login` | `agy login --status` |

For both `default` and named accounts, `h-agent account login codex NAME`
uses a device code so you can sign in from a browser on another machine.
Keep the code private. If you supply native login options, h-agent passes
them through unchanged and omits the default flag. For example,
`h-agent account login codex work --with-api-key` reads the key from stdin.
Direct `h-agent codex login` keeps Codex's own login behavior.

`h-agent account status <cli> NAME` passes through native output and exit
status, which can reveal the signed-in identity. Claude status uses the
selected OAuth token when configured. Grok has no native status command.
For Grok, h-agent reports whether a saved key or a nonempty regular
`auth.json` file is present. It rejects symlinks. Only Grok can verify
the login at launch.

**Selection lasts for the launched process and its children.** Your shell
and `HOME` stay unchanged. `run --account NAME` overrides `AGENT_ACCOUNT`
for that run. An explicit empty name is invalid. If `AGENT_ACCOUNT` is
empty or unset and you omit the flag, h-agent preserves any inherited
vendor directory, including one supplied by h-mesh. With neither an
account selection nor an inherited directory, h-agent prepares the
private default. Explicit `default` selects that same private directory
and refuses a conflicting root. agy supports only its native `default`
and continues to use `~/.gemini/antigravity-cli`.

Logins and launches for other names refuse a conflicting directory,
hosted credential or endpoint override in the environment. A launch profile with a local
`provider_url` also conflicts with a named launch. Omit the account for
local inference.

Private accounts, including ordinary default launches, require Python 3.8+
and live under
`${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/accounts/<cli>/<name>/`.
Use 1–255 ASCII letters, digits, underscores, dots or hyphens. Names cannot
start with a dot or hyphen or contain `..`. The name `default` selects the private default for these three CLIs.
Use an absolute configuration path without symlinks or `..` components.
The configuration root and its `h-agent` directory must belong to you and
deny writes by other users and groups. From `accounts` down, directories
must belong to you and have mode `0700`. h-agent refuses unsafe paths and
leaves existing permissions unchanged. If an existing configuration parent
has mode `0775` (common with `umask 0002`), review who needs write access
before using `chmod go-w` on the reported directory. For a shared directory,
choose a separate private `XDG_CONFIG_HOME` instead.

Keep this directory out of version control and cloud sync. Vendor logins
can store credentials here. Preparation copies no credentials, settings,
trust decisions or hooks. A fresh named Grok account needs its own
[command capture hook](#command-capture) before capture works. Launch
profiles and local `--session` history remain shared across accounts.
Existing `seedProfile` and `setupConfigDir` directories stay separate.

### Named profiles

These older tools use the native Claude and Codex profiles at `$HOME/.claude` and `$HOME/.codex`.
Two commands, installed alongside `h-agent`, create isolated, named copies of
that default profile — for running multiple concurrent agents on one host
without them sharing config, skills, or (unless asked) logins. Neither ever
overwrites a file that already exists in the target profile, so re-running
either is always safe.

`setupConfigDir` is interactive: it prints `export`/`unset` lines for you to
`eval`, so it can switch your current shell.

```sh
eval "$(setupConfigDir work)"     # ~/.claude-work + ~/.codex-work, no login
eval "$(setupConfigDir work --same)"  # ...and copy today's logins across
eval "$(setupConfigDir default)"  # unset overrides and restore h-agent defaults
setupConfigDir                    # show what this shell is currently on
```

`seedProfile` is noninteractive, for subprocesses and automation — one CLI
per call, printing the resulting variable rather than exporting it itself.
Login credentials are never copied; a seeded profile is unauthenticated by
design.

```sh
seedProfile claude ci-run           # CLAUDE_CONFIG_DIR=/home/you/.claude-ci-run
seedProfile --export codex ci-run   # export CODEX_HOME=/home/you/.codex-ci-run
```

Both validate the profile name (no path traversal, alphanumeric/`.`/`_`/`-`
only) and refuse `agy`: it has no config-dir override of its own (it reads
`~/.gemini/antigravity-cli` straight off `HOME`), so isolating it would mean
splitting `HOME` entirely rather than pointing an env var elsewhere.

## Develop

Run `make test` from the repository root for the fast regression suite in
`tests/ci/`. It uses Bash, Make, GNU coreutils, curl, jq, Perl with
`JSON::PP`, and Python 3 for the local HTTP server and headless tests. No vendor downloads or
credentials are needed. [GitHub Actions](.github/workflows/ci.yml) runs
the same command and checks the launcher and CI scripts with ShellCheck.

Run `make test-offline` only in a disposable lab VM. “Offline” means
`tests/offline/lab-test` runs outside CI. By default it downloads and runs
vendor installers. Set `H_AGENT_INSTALL_CLIS=0` to use preinstalled CLIs
on `PATH`.

The command checks `--version` and `--help` for Claude, Codex, agy, and Grok,
then switches Claude and Codex profiles and verifies that changes persist.
Only Claude runs live inference. It calls a real MCP tool and the lab checks
the session start and end hooks. No cloud login is needed. Replace both
placeholders with an Anthropic-compatible lab endpoint and a model it serves.

```sh
AGENT_PROVIDER_URL='https://lab.example.invalid' \
AGENT_PROVIDER_MODEL='your-lab-model' \
make test-offline
```

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Third-party agent CLIs remain under
their vendors' separate terms; see [NOTICE](NOTICE). Project and h-network
names are covered by the [trademark policy](TRADEMARKS.md).
