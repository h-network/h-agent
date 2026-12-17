<div align="center">

# h-agent

**Choose your assistant. Control what it remembers.**

Launch Claude Code, Codex, agy or [Grok Build](https://github.com/xai-org/grok-build) from one place. In a named chat, switch assistants and choose how much history to share.

[![CI](https://github.com/h-network/h-agent/actions/workflows/ci.yml/badge.svg)](https://github.com/h-network/h-agent/actions/workflows/ci.yml)
[![License: PolyForm Noncommercial 1.0.0](assets/badges/license.svg)](LICENSE)
![Agents: claude codex agy grok](assets/badges/agents.svg)
![Runtime: Bash 4+](assets/badges/bash.svg)

[Install](#install) · [Usage](#use) · [Local inference](#local-inference-with-vllm-or-ollama) · [REST API](api/v1/README.md) · [TypeScript SDK](sdk/README.md) · [Web demo](examples/web/README.md)

[![Claude Code, Codex and Grok Build investigate one outage. Watch how changing the history limit changes what Codex can answer.](assets/demo/walkthrough.gif)](assets/demo/poc.mp4?raw=true)

**[Watch with sound · 2 min · MP4](assets/demo/poc.mp4?raw=true)** · [Full GIF](assets/demo/walkthrough.gif) · [Transcript](examples/terminal/README.md#transcript) · [Try the incident](examples/terminal/README.md#try-the-incident)

</div>

## Lean by default

**Lean mode used fewer tokens than the full toolset in 17 of 18 comparisons.**
[`h-agent run`](docs/run.md#lean-defaults) keeps the shell available and
trims the tool list the model has to read. No extra flags required.

On two local vLLM models, Claude Code, Codex and Grok Build each attempted
three tasks once per setting — Linux troubleshooting, Junos routing and
code review. Each arrow shows **full → lean**.

| Model | Total tokens | Saved | Tasks passed |
| --- | ---: | ---: | ---: |
| Qwen 35B | 171,526 → 93,648 | **45%** | 5/9 → **7/9** |
| Qwen 8B | 160,797 → 61,967 | **61%** | 3/9 → **2/9** |

We counted input and output tokens across all attempts, including failures.
A pass required the right tool call and an exact answer.
[See all 36 runs and the test setup](https://github.com/h-network/h-agent/issues/3#issuecomment-7797111946).

<details>
<summary>How much smaller were the tool descriptions for each CLI?</summary>

In a separate test, we measured the tool definitions each CLI sent with its
first request for `Say OK.` using the previous launcher and then `h-agent run`.

| CLI | Tools | Tool definition bytes | Reduction |
| --- | ---: | ---: | ---: |
| Claude Code | 7 → 2 | 11,446 → 3,936 | **66%** |
| Codex | 10 → 3 | 9,191 → 3,198 | **65%** |
| agy | 15 → 2 | 25,173 → 3,044 | **88%** |
| Grok Build | 25 → 1 | 38,254 → 918 | **98%** |

These percentages measure only the tool definitions in bytes.
[See CLI versions, request sizes and test conditions](docs/verification.md#native-request-sizes).

</details>

## One incident. Three assistants.

A branch office loses access to its business software after maintenance.
Claude Code reads the [incident report](examples/terminal/incident/incident.txt)
once and finds the missing network route. You ask for just its address,
then switch to Codex **without copying the report or Claude’s reply**.

> Direct launches and `run` skip approval prompts by default. Use a trusted
> workspace. Run `export AGENT_SKIP_PERMISSIONS=0` to keep vendor approvals.

[Install h-agent](#install), then try the first three turns from the repository
root. Use a fresh session name if you already have a chat called `erp`.

```sh
h-agent run claude --session erp < examples/terminal/incident/incident.txt
h-agent run claude --session erp "Give only the missing prefix in CIDR format."
h-agent run codex --session erp --history-turns 1 \
    "From this chat only, give the missing IPv4 prefix
    and change ID. Use UNKNOWN for each missing value.
    One line. No tools."
```

In the video, Codex gets the same question three times. Each time, you
choose how many earlier exchanges to include. One exchange is a prompt
and its reply.

| History sent to Codex | Missing route | Change ID |
| --- | --- | --- |
| Last exchange (`--history-turns 1`) | `10.255.0.7/32` | Unknown |
| None (`--history-turns 0`) | Unknown | Unknown |
| All four exchanges (`--history-turns 4`) | `10.255.0.7/32` | `CHG-4817` |

Zero skips history for one reply. The saved chat stays intact. Grok Build
then uses all five exchanges to suggest a repair.

[Try all six turns](examples/terminal/README.md#try-the-incident) or
[replay the terminal recording](assets/demo/poc.gif). The incident is
fictional. All six replies came from real calls to one local vLLM model.

## Open an interactive assistant

```sh
h-agent claude
h-agent codex
h-agent agy
h-agent grok
```

Each command opens the vendor’s interactive terminal interface with its own
history. Use [`h-agent run`](docs/run.md) for a single reply. Add `--session NAME`
to share recent conversation text across tools. [Accounts and profiles](#accounts-and-tuning-profiles)
let you choose a login and tune tools independently.

Building an app? [`h-agent serve`](docs/middleware.md) streams authenticated
jobs over HTTP. The [TypeScript SDK](sdk/README.md) works in Node.js and
browsers. The launcher and service run without Node.js.

> **New here?** The [**Quickstart**](https://github.com/h-network/h-agent/wiki)
> walks through install → first run → reading the command log.

## Install

Install the current release from `main` for your user account.

```sh
curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/main/install.sh | bash
```

To run the [REST v1 service](api/v1/README.md) from `develop`, use its
matching installer and source revision. The [TypeScript SDK](sdk/README.md)
and [web demo](examples/web/README.md) have separate setup instructions.

```sh
curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/develop/install.sh | \
  H_AGENT_VERSION=develop bash
```

Both commands install `h-agent` plus Claude Code `2.1.311`, Codex CLI `0.166.0`,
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

The installer also seeds unattended defaults in the invoking identity's
`$HOME`: Claude's completed-onboarding state and settings (including a status
line and a 500k-token auto-compact window for the default Sonnet/Opus models),
Codex's update/approval/sandbox defaults, agy's command-capture hooks
(`~/.gemini/config/hooks.json`) and Grok's capture file
(`~/.grok/hooks/h-agent-capture.json`). Missing values are added, but existing user
values are never replaced. Project trust is granted only to the directory from
which the installer is run. The installer does not create or switch users and
works the same for root or any provisioned user/UID.

Choose a different h-agent prefix or stage a package by setting the same
variables supported by the Makefile:

```sh
curl -fsSL https://raw.githubusercontent.com/h-network/h-agent/main/install.sh | \
  PREFIX=/opt/h-agent DESTDIR=/tmp/package-root bash
```

Set `H_AGENT_VERSION` to install another Git ref, `H_AGENT_REPOSITORY` to use a
fork, or `H_AGENT_INSTALL_URL` to download `h-agent` itself from a custom URL.
The `h-agent-lean-*.sh` helpers and `h_agent/` Python modules must be available
beside the launcher. `seedAccount`, `h-agent-tuning.sh`, `seedProfile`,
`setupConfigDir`, their shared library and `h-agent-capture`
download as siblings of that URL by default (same directory, their own
filenames). Override them individually with `H_AGENT_SEEDACCOUNT_URL`,
`H_AGENT_TUNING_URL`, `H_AGENT_SEEDPROFILE_URL`,
`H_AGENT_SETUPCONFIGDIR_URL`, `H_AGENT_PROFILELIB_URL`, and
`H_AGENT_CAPTURE_URL` if they live elsewhere.
Set `H_AGENT_INSTALL_CLIS=0` to install only the h-agent scripts, without any
CLI. When `DESTDIR` is set, the installer stages only those scripts and never
changes the invoking user's CLI installations or configuration. Set
`H_AGENT_SEED_CONFIG=0` to leave CLI configuration untouched. Merging defaults
into an existing Claude JSON file uses `jq` when present, otherwise `perl`
(its `JSON::PP` is a core module, and `perl` ships by default on Ubuntu,
Debian, and macOS where `jq` does not) — so a full merge needs no extra
package on a typical base image. If neither is available, only the
first-run-critical flags (`hasCompletedOnboarding`, `skipDangerousModePermissionPrompt`)
are injected and other defaults are skipped; existing values are never
replaced in any case.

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

Provide Bash 4+ and a supported CLI on `PATH` when installing with Make.
Direct launch stays in Bash. Profiles and the shared MCP registry use `jq`.
`run`, `session` and `serve` use Python 3.10+ with the standard library
on POSIX systems. No mode needs Redis, a vendor SDK or a separate session service.

## Use

```sh
h-agent                 # AGENT_CLI, or claude by default
h-agent claude --resume
h-agent agy
h-agent codex
h-agent grok
h-agent run claude "Summarize this repository"
h-agent run codex --json "Which tests cover the installer?"
printf '%s\n' 'Explain the build' | h-agent run agy --stream -
h-agent run grok --effort low "List the entry points"
h-agent run claude --session research "Investigate the failing import"
h-agent run codex --session research --history-turns 3 --history-age 2h "Review the findings"
h-agent session list
h-agent serve --help
h-agent account prepare claude work
h-agent account login claude work
h-agent account status claude work
h-agent profile list
h-agent profile check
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

`serve` defaults to `AGENT_SKIP_PERMISSIONS=0` and requires explicit launch
authorization and an operator-selected workspace.

`run` is stateless by default. `--session` reads and writes local conversation
files. An application that owns history can instead pass complete pairs on
stdin with `--input-format json`. All three history limits apply to the model
input independently of storage. See [sessions and external input](docs/sessions.md),
[one-shot output and lean defaults](docs/run.md), [offline tests and
vLLM](docs/clean-container.md) and [verification results](docs/verification.md).

All configuration is supplied at runtime, so the same installation works for
any account and home directory:

- `AGENT_CLI`: default CLI (`claude`)
- `AGENT_ACCOUNT` selects a vendor login. Omit it to preserve the caller's environment.
- `AGENT_PROFILE` selects tuning from `AGENT_PROFILE_FILE` (default `~/.config/h-agent/profiles.json`). Reading profiles requires `jq`.
- `AGENT_MODEL` selects a model for this run. An empty value leaves the choice to the CLI.
- `AGENT_RESUME=1` continues the latest native session. The default adds no resume argument.
- `AGENT_SKIP_PERMISSIONS`: `1` to add unattended-mode flags (default), `0` not to
- `AGENT_CLAUDE_TOOLS` selects Claude built-ins. The default is `Bash`.
  Supply a space-separated list, `none` for no built-ins or an empty string
  for Claude's native defaults.
- `AGENT_IDLE_COMPACTION`: `0` (default) turns claude's idle compaction off for the launch, `1` leaves it on; passed via `--settings`, so it beats `settings.json`
- `AGENT_EFFORT` sets reasoning effort for all four CLIs. It defaults to `high`. An empty value uses the CLI's default. Claude and agy take `--effort`, Codex takes a `-c model_reasoning_effort` override and Grok takes `--reasoning-effort`. Supported values depend on the selected model.
- `AGENT_PROVIDER_URL`: local endpoint URL for Claude Code, Codex or Grok Build
- `AGENT_PROVIDER_MODEL`: model exposed by the endpoint
- `AGENT_PROVIDER_SMALL_MODEL`: optional smaller Claude model
- `AGENT_PROVIDER_TOKEN`: optional endpoint token
- `CLAUDE_CODE_MAX_OUTPUT_TOKENS` overrides the local Claude output budget
  (4,096 by default).
- `AGENT_CAPTURE` enables logging by default. Set it to `0` to disable logging.
- `AGENT_CAPTURE_FILE`: capture log path (default `~/.local/state/h-agent/commands.jsonl`)
- `AGENT_NAME`: instance label recorded as `name` in each log entry (e.g. a framework's per-agent name)

### Accounts and tuning profiles

An **account** selects a login. A **profile** chooses how a run behaves.
`AGENT_NAME` labels the running instance in the command log. All three are
optional. Once you have signed in and defined a `review` profile, you can
reuse it with different logins.

```sh
AGENT_ACCOUNT=work AGENT_PROFILE=review AGENT_NAME=reviewer h-agent claude
AGENT_ACCOUNT=personal AGENT_PROFILE=review AGENT_NAME=reviewer h-agent claude
AGENT_ACCOUNT=work AGENT_PROFILE=review AGENT_RESUME=1 h-agent codex
```

Claude, Codex and Grok can use named directories. agy supports its default
account only. Grok can check for a login file but cannot confirm session
validity before launch. See [Accounts and profiles](docs/accounts-and-profiles.md)
for a working configuration, model and effort precedence, MCP restrictions,
sign-in checks and the h-mesh migration.

### Grok Build

Sign in once with `h-agent grok login` or use your existing Grok authentication.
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

The launcher passes through [Grok's native output](https://github.com/xai-org/grok-build/blob/main/crates/codegen/xai-grok-pager/docs/user-guide/14-headless-mode.md),
stdin and exit status. `json` returns a single object. `streaming-json` emits
one event per line. Grok's default launcher flags include `--always-approve`,
`--reasoning-effort high` and [lean tool controls](docs/grok-adapter.md).
An explicit `--permission-mode`, `--effort` or
`--reasoning-effort` takes precedence over the corresponding default.
`AGENT_SKIP_PERMISSIONS=0` leaves approvals to Grok. The launcher leaves
Grok's sandbox settings alone. Use `AGENT_EFFORT=''` for a model that
doesn't support effort levels.

**Use unattended Grok only in trusted workspaces.** With
`AGENT_SKIP_PERMISSIONS=1` (the default), h-agent sets `GROK_FOLDER_TRUST=0`
if the variable is unset. Grok can then load project configuration without
the directory prompt, even on repeated launches with a temporary local
home. h-agent writes no persistent trust grant.

Use `GROK_FOLDER_TRUST=1 h-agent grok` to restore the directory check while
keeping your tool approval settings. Use `AGENT_SKIP_PERMISSIONS=0` to leave
both decisions to Grok. Explicit `GROK_FOLDER_TRUST` values, including an
empty value, pass through unchanged. Native `--permission-mode` controls
tool approvals independently of folder trust.

`h-agent fork grok` uses `--continue --fork-session`. Supplying an ID
uses `--resume ID --fork-session`. Grok keeps its own session files.
Local inference uses a temporary Grok home that is removed on exit.
Local Grok rejects native resume, continue and fork. Use
`h-agent run grok --session NAME` to retain text across launches.
Grok Build 1.0.112 may send separate session-title requests for `grok-4.6`
to the local server. [These can return 404](docs/verification.md#local-inference-through-the-shared-launcher)
even when the selected model answers successfully.
Use `h-agent account prepare grok work` to prepare a named Grok home with
capture hooks. Existing callers can still set `GROK_HOME` directly when
`AGENT_ACCOUNT` is omitted.

#### MCP servers in Grok

`h-agent mcp add` manages the shared registry. On launch, h-agent uses
`grok mcp add` for missing HTTP and stdio servers. Grok saves these entries
in its user configuration. A same-name native entry is preserved. If the
settings differ, h-agent warns and keeps the native configuration.
To apply a changed registry entry, remove the old native entry first.

```sh
h-agent mcp add docs --url https://docs.example.org/mcp --token-file "$HOME/.config/docs/token"
h-agent grok
h-agent grok mcp list
h-agent mcp remove docs
h-agent grok mcp remove --scope user docs
```

HTTP bearer tokens are resolved at launch. Grok stores an environment
reference in the header. Stdio `--env` values are stored literally in
both configurations, so avoid putting secrets there. `AGENT_MCP=0` skips
registration and token loading. Servers already in Grok's configuration
remain registered until removed with its native command.

### Command capture

For all four CLIs, `h-agent` records what the agent does to a local
JSON Lines log, one record per hook event. It logs session boundaries and shell
commands only — `SessionStart`, session end (`SessionEnd`, or `Stop` on agy),
and the before-tool event scoped to the shell command (`Bash` on claude/codex,
`run_command` on agy and `run_terminal_command` on Grok). It is **on by default**. Set `AGENT_CAPTURE=0` to turn it
off.

How the hooks are wired differs per CLI, and none of it clobbers your own
config:
- **Claude** — inline per launch via `--settings` (merged with your settings).
- **Codex** — inline per launch via a `-c` TOML override plus
  `--dangerously-bypass-hook-trust` (Codex requires hooks to be trusted, and
  that can't be set through `-c` — consistent with h-agent already running Codex
  in bypass mode).
- **agy** — a global `~/.gemini/config/hooks.json` seeded at install (merged
  into any existing file). Because it's global, it captures **every** agy run on
  the machine, not only those launched through h-agent.
- **Grok** uses `$GROK_HOME/hooks/h-agent-capture.json`, seeded by `install.sh`
  under `~/.grok` by default. The hook runs the capture script only when
  h-agent supplies its path. An existing hook file is preserved. If you
  use a custom `GROK_HOME`, set it when running the installer too.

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

### Local inference with vLLM or Ollama

Set the URL and the exact model ID once. Choose the CLI on each call.
For example, with `qwen3:8b` already served by Ollama, run

```sh
export AGENT_PROVIDER_URL=http://127.0.0.1:11434/v1
export AGENT_PROVIDER_MODEL=qwen3:8b

h-agent run claude "Explain this directory."
h-agent run codex --json "Review the latest diff."
h-agent run grok --session research "Summarize the README."
```

For vLLM use its server root, for example `http://127.0.0.1:8000`, and its
served model ID. Either root or trailing `/v1` works. Supply an optional
`AGENT_PROVIDER_TOKEN` through the environment if the server requires one.
Leave `AGENT_ACCOUNT`, `AGENT_MODEL` and native model overrides unset.
The same settings work for direct launches and for the process running
[`h-agent serve`](docs/middleware.md). Unset the provider settings to
return to the normal vendor configuration.

| CLI | Required HTTP route | How h-agent selects it |
| --- | --- | --- |
| Claude Code | `/v1/messages` | Anthropic-compatible endpoint and model settings |
| Codex | `/v1/responses` | A per-launch Responses provider |
| Grok Build | `/v1/chat/completions` | A private temporary Grok home |

A server offering only Chat Completions supports the Grok route. Check the
server version, model, streaming and tool support for the CLI you want.
agy uses another protocol and rejects this local setting. h-agent never
switches to a different CLI if a call fails. Local inference controls model
requests. Native extensions, tools and MCP servers may have their own network
access.

Compare [measured CLI costs and accuracy](benchmarks/results/README.md)
before choosing. The [December comparison](benchmarks/results/2026-12-17/README.md)
covers code review, Linux, Junos, sessions and shell commands.

#### Probe a local provider

```sh
h-agent probeProvider "$AGENT_PROVIDER_URL" "$AGENT_PROVIDER_MODEL"
h-agent probeProvider --cli codex "$AGENT_PROVIDER_URL" "$AGENT_PROVIDER_MODEL"
```

The first command lists models through `/v1/models` or Ollama's `/api/tags`
and sends one small request to each supported route for the same model.
Omit the model ID to use the first listed model. A server with all three
routes produces a summary like this one.

```text
  claude  OK       /v1/messages
  codex   OK       /v1/responses
  grok    OK       /v1/chat/completions
  agy     SKIPPED  local inference unsupported
Verified API routes for 3 of 4 CLIs (model: qwen3:8b)
```

Only verified routes count. A Chat Completions-only server can score 1 of 4.
The probe checks response formats. Streaming and tool use require a separate
test with the actual CLI and model.
Use `--cli claude`, `--cli codex` or `--cli grok` to check just one route.
The second command above requires Codex's Responses route to pass.

The probe prints the URL and model exports once and exits 0 if at least
one requested route passes. It exits 1 if none pass and 2 for invalid usage.
The token stays out of the output and curl arguments. Use HTTPS when sending
a token over a network. The probe requires `curl` and `jq`.
Discovery allows 10 seconds per route. Set `PROBE_TIMEOUT` to
change the 90-second timeout for each generation request.

To test the actual CLIs, run `python3 benchmarks/local_smoke.py` from a
checkout with the two settings above. See the [live checks](benchmarks/README.md).

### Legacy account helpers

The older commands below use “profile” to mean a vendor configuration
directory. They remain available for existing callers. For new setups use
`h-agent account prepare` or `seedAccount`. These leave project trust to
the operator and never copy another login.

Claude and Codex use their default profiles at `$HOME/.claude` and `$HOME/.codex`.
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
eval "$(setupConfigDir default)"  # back to the shared ~/.claude + ~/.codex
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

```sh
make test
shellcheck h-app/h-agent h-app/h-agent-capture install.sh h-app/seedProfile \
    h-app/setupConfigDir h-app/h-agent-profile-lib.sh h-app/test/h-agent-test \
    h-app/test/grok-test h-app/test/h-agent-capture-test h-app/test/install-test \
    h-app/test/profile-test h-app/test/probe-provider-test h-app/seedAccount \
    h-app/h-agent-tuning.sh h-app/h-agent-{lean,local}-*.sh h-app/test/{local-codex,local-grok,accounts,tuning}-test \
    h-app/test/clean-container/{run.sh,clean-container-test,fixtures/fake-cli,vllm-smoke} \
    examples/terminal/*.sh examples/terminal/lunch/*.sh
```

## License

[PolyForm Noncommercial 1.0.0](LICENSE). Third-party agent CLIs remain under
their vendors' separate terms; see [NOTICE](NOTICE). Project and h-network
names are covered by the [trademark policy](TRADEMARKS.md).
