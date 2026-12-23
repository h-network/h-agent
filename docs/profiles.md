# Accounts and profiles

[Home](../README.md) · [Vendor accounts](#vendor-accounts) · [Launch profiles](#launch-profiles) · [Older directory helpers](#named-profiles)

| Choose | Example | Controls |
| --- | --- | --- |
| Account | `--account work` | Login and provider configuration directory |
| Launch profile | `h-agent --profile review …` | Preferences such as model and effort |
| [Session](cli.md#named-sessions) | `--session ospf` | Conversation history, shared across accounts and providers |

## Vendor accounts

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
h-agent account list                             # all providers
h-agent account list claude                      # one name per line
h-agent claude                                   # default
AGENT_ACCOUNT=work h-agent claude                 # interactive
h-agent run claude --account work "Hello"         # one turn
AGENT_CLI=claude AGENT_ACCOUNT=work h-agent serve research
```

Each name selects a separate CLI configuration directory. `claude/work`
and `codex/work` have independent logins. Use `--account` to choose a
login for a run and `--profile` before the command to select model and
behavior settings. For example, `h-agent --profile review run claude --account work "Hello"`
uses the `review` launch profile and the Claude `work` login.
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
`account list` groups names by provider. Each row starts with the implicit
`default` account. Add a provider for one name per line. Neither form
starts a vendor CLI or checks sign-in.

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
h-agent account login codex                      # default account
h-agent account prepare codex work
h-agent account login codex work
h-agent account status codex work
AGENT_ACCOUNT=work h-agent codex
h-agent run codex --account work --json "Summarize this repository"
```

`prepare` only creates the empty directory and prints its path. It is
safe to repeat and optional before `login`. To sign in directly, run
`h-agent account login <cli> [NAME] [native login options]`. Omit `NAME` to select
`default`, even when `AGENT_ACCOUNT` is set. After checking
for conflicts, h-agent prepares the directory and starts the vendor's
sign-in command. For accounts other than `default`, status and ordinary
launches require an existing directory.
Preparation alone does not sign you in. The vendor handles a missing login
at launch without a separate status check.

| CLI | Directory variable | Native login | Status |
| --- | --- | --- | --- |
| Claude Code | `CLAUDE_CONFIG_DIR` | `claude auth login` | `claude auth status` |
| Codex | `CODEX_HOME` | `codex login --device-auth` | `codex login status` |
| Grok | `GROK_HOME` | `grok login` | Saved key or local `auth.json` file check |
| agy | Default only | `agy login` | `agy login --status` |

For both `default` and named accounts, `h-agent account login codex [NAME]`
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
[command capture hook](tools.md#command-capture) before capture works. Launch
profiles and local `--session` history remain shared across accounts.
Existing `seedProfile` and `setupConfigDir` directories stay separate.

## Launch profiles

Use a launch profile to share preferences across interactive sessions,
`fork`, `run` and `serve`. The name is the filename without `.json`.

```sh
profiles="${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/profiles"
(umask 077 && mkdir -p "$profiles")
printf '%s\n' '{"effort":"medium","skip_permissions":false}' >"$profiles/review.json"
h-agent profile list
h-agent profile check review
h-agent --profile review claude
h-agent --profile review run claude "Summarize this repository"
AGENT_CLI=claude h-agent --profile review serve demo
```

`profile list` shows saved names, including files that need repairs.
`profile check` validates every named file without starting a vendor CLI or
contacting an endpoint. Pass a name to check just one. Exit status 2 means
a check failed. Both commands accept a trailing `--json`. Listing returns
an array of names. Checking returns rows such as `{"name":"review","valid":true}`.
Neither prints settings. Use `probeProvider` for a live endpoint check.

Put `--profile NAME` before the command to override `AGENT_LAUNCH_PROFILE`
for one invocation. `h-agent codex --profile work` still selects a native
Codex profile. Use `--account` to select a login independently.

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
| `cloud_mcp` | `false` requests disabling [provider-managed connectors](tools.md#provider-managed-connectors). `true` leaves native behavior in place |
| `auto_compact` | Target 600000 tokens where supported. Boolean `false` requires [automatic compaction off](#automatic-compaction). |
| `context_window` | Unset. Optional model capacity in tokens. See [local inference](local-inference.md#local-inference) |

agy keeps its native memory, subagent and web search behavior. For hosted
models, Grok rounds the compaction target to the nearest whole percentage
only when a suitable context window is supplied.

Files require Python 3.8+ and one UTF-8 JSON object with unique keys.
Use regular files up to 4 MiB. Symlinks are refused. Use single-line strings for model
and effort, booleans for switches, and token counts from 1 to 999999999 (integers only).
Names use up to 200 ASCII letters, digits, underscores, hyphens and dots, with no
leading dot or `..`. Missing named files, invalid fields and unknown keys
stop the launch. Keep credentials out of these files. Launch profiles leave
login directories, explicit MCP registrations and capture hooks alone.

### Preferences by CLI

Put shared defaults at the top level and exceptions under `providers`.
For example, save this as `review.json` in the launch profile directory.

```json
{
  "effort": "medium",
  "skip_permissions": false,
  "providers": {
    "claude": {"effort": "low", "tools": ["Read", "Grep"]},
    "codex": {"model": "my-codex-model", "web_search": false},
    "grok": {"subagents": false},
    "agy": {"effort": ""}
  }
}
```

Replace `my-codex-model` with a model your account can use. Run
`h-agent profile check review` before launching. The check covers all
four sections, including providers you haven't installed.

| Preference | Where it works |
| --- | --- |
| `model` | All four hosted CLIs. A profile with `provider_url` requires one shared model and rejects nested model choices. An environment endpoint and model override the profile. |
| `effort` | All four accept `low`, `medium`, `high` and `""` (native default). Claude also accepts `xhigh` and `max`. Codex also accepts `minimal` and `xhigh`. Model support varies. |
| `memory`, `web_search`, `subagents`, `cloud_mcp` | Claude, Codex and Grok use the same boolean behavior as the shared fields. |
| `auto_compact` | Claude accepts a positive token target or `false`. |
| `tools` | Claude and Grok accept a nonempty array of unique built-in tool names. Use the vendor's exact spelling. This sets `--tools` and leaves MCP registrations and tool approvals independent. |

Explicit native options, including `--tools`, win over the profile.
`AGENT_CLAUDE_TOOLS` overrides Claude's saved list. Selecting a different
CLI in the same session applies its own section on that turn. Login,
credentials and permission bypass cannot be set in a provider section.

### Automatic compaction

If you manage rollover yourself, use `AGENT_AUTO_COMPACT=0 h-agent claude`
or put the following in a launch profile shared across CLIs.

```json
{"providers":{"claude":{"auto_compact":false}}}
```

This sets `DISABLE_AUTO_COMPACT=1` for Claude, omits the automatic window
flag and disables idle compaction for that launch. Manual `/compact`
remains available. Monitor context yourself. A full window can stop a turn.

A top-level `{"auto_compact":false}` or `AGENT_AUTO_COMPACT=0` requires a
real off switch for **every** selected CLI. Codex, Grok and agy have
thresholds without a verified off switch. These launches fail before the
CLI runs. Use the Claude section above to retain normal behavior elsewhere.
JSON `0`, `true` and strings are invalid. Positive integer targets keep
their existing meaning.

`AGENT_AUTO_COMPACT=1` overrides a profile opt-out for one launch and
restores the built-in target if no positive target was selected. Unset
or empty uses the profile. A conflicting native `--autocompact` or
`DISABLE_AUTO_COMPACT` value other than `1` with an explicit off request
fails validation. h-agent leaves native authentication and management
commands alone. These settings apply to interactive launches, fork, run
and served prompts.

## Named profiles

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
