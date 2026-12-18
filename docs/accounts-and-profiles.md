# Accounts and profiles

Use an **account** for the vendor login, a **profile** for tuning and
`AGENT_NAME` for the instance label in the command log. Changing a profile
doesn't move the workspace, copy login state or create a new conversation.
Each command inherits the current directory and runs as the invoking OS user.
The launcher needs no service, SDK or Redis instance.

## Prepare a login

Run these commands as the user who will run the agent.

```sh
h-agent account prepare claude work
h-agent account login claude work
h-agent account status claude work
AGENT_ACCOUNT=work h-agent claude
```

Repeat the steps with `codex` or `grok` for a separate login. The same label
on two vendors refers to two independent logins. Use `default` for the vendor's
usual account. With `AGENT_ACCOUNT` unset, h-agent inherits the existing vendor
environment and skips its own login check. This keeps plain `h-agent claude`
and existing callers working.

| CLI | Where `work` is resolved | What `account status` checks |
| --- | --- | --- |
| Claude | `CLAUDE_CONFIG_DIR=$HOME/.claude-work` | Exit status of `claude auth status --json` |
| Codex | `CODEX_HOME=$HOME/.codex-work` | Exit status of `codex login status` |
| Grok Build | `GROK_HOME=$HOME/.grok-work` | Presence of a readable, nonempty `auth.json` only |
| agy | Only `default` is supported. Preparation is a no-op. | Exit status of `agy login --status` |

`prepare` creates missing directories privately. It preserves existing files,
native sessions, permissions and trust decisions. For a new named Claude
account it seeds the completed-onboarding flag. For a named Grok account it
installs the opt-in capture hook if absent. Preparation grants no project
trust and imports no skills, agents, settings or logins. Complete any
required project approval separately. `seedAccount [--export] CLI NAME` is
the equivalent preparation helper for shell callers that need a directory
assignment. The launcher itself sets the variable only for its child process.

`login` delegates to `claude auth login` or the vendor's `login` command.
Additional options go to that command. Use the vendor's interactive flow or
its supported stdin mechanism. Keep secrets out of arguments and profiles.
A normal vendor refresh is shared by all profiles using that account.

An explicit account triggers the same local check as `status` before a
session. The check consumes no prompt input, hides native status output and
makes no inference request. The vendor still decides whether the login is
valid for a particular model or operation. Grok Build 1.0.112 lacks a
login-status command. A stale Grok file can pass the presence check.
Named homes separate Grok's ordinary login file, user settings, hooks and
session history. Project settings, managed policy, external authentication
and the OS user remain shared. Account selection is not a security boundary.

### Recover from a failed launch

- For an unknown account, check the spelling or run `account prepare`.
  Names accept letters, digits, `.`, `_` and `-`. Empty names, `.`, names
  containing `..` and symlinked named directories are rejected.
- For a missing or expired login, repeat `account login` for that CLI and
  name. Management commands such as `AGENT_ACCOUNT=work h-agent codex login`
  and `AGENT_ACCOUNT=work h-agent grok mcp list` use the selected home without
  requiring a previous login or loading tuning.
- For a conflict, remove a mismatched vendor directory override. Named
  accounts also reject known inherited authentication and endpoint overrides,
  including Claude OAuth or API keys, Codex/OpenAI API keys and Grok's
  alternate auth path, provider command or configuration overlay. Callers
  intentionally managing those settings can omit `AGENT_ACCOUNT`.
- [Local inference](../README.md#local-inference-with-vllm-or-ollama) for Claude Code, Codex and Grok Build uses `AGENT_PROVIDER_URL` and `AGENT_PROVIDER_MODEL`.
  Omit the named account and model override. This path skips the vendor
  login check and ignores configured vendor model pairs.
- Selection errors exit with 2 for invalid configuration or 3 for unavailable
  accounts or conflicting identity settings. A missing executable returns
  127. After a successful launch the vendor owns stdout, stderr and exit status.

## Define preferences

Save this example as `~/.config/h-agent/profiles.json`, or set
`AGENT_PROFILE_FILE` to another path. Replace the illustrative model IDs with
ones your vendor offers. Use `jq` for profile support. Without this file or a
profile selection, ordinary launches keep their built-in defaults.

```json
{
  "vendors": {
    "claude": [{"model": "sonnet", "effort": "high"}],
    "codex": [{"model": "gpt-5.5", "effort": "high"}]
  },
  "profiles": {
    "full": {"toolset": "full"},
    "coding": {"claude_tools": ["Bash", "Read", "Write", "Edit"]},
    "review": {
      "claude_tools": ["Bash", "Read"],
      "vendors": {
        "claude": [
          {"model": "sonnet", "effort": "medium"},
          {"model": "opus", "effort": "high"}
        ],
        "codex": [{"model": "gpt-5.5", "effort": "medium"}]
      }
    },
    "quick": {"effort": "low", "history_turns": 2, "history_age": "2h", "history_budget_bytes": 16384},
    "with-docs": {"mcp_servers": ["docs"]},
    "offline-tools": {"mcp_servers": []}
  }
}
```

```sh
h-agent profile check
h-agent profile list
AGENT_ACCOUNT=work AGENT_PROFILE=coding h-agent claude
AGENT_ACCOUNT=work AGENT_PROFILE=review AGENT_MODEL=opus h-agent claude
AGENT_PROFILE=quick h-agent agy
AGENT_PROFILE=quick h-agent grok
```

`check` validates the entire file offline, including profiles you did not select.
Use unique JSON keys. History counts and byte limits must be whole numbers.
For profile files, `2` and `2.0` both mean two. Send integers in API requests.
`list` prints profile names only. A missing explicitly selected file,
malformed JSON, an unknown profile or an unsupported field stops the run.
Profile names start with a letter, digit or underscore and can also contain
dots and hyphens. The file is data. It cannot supply shell code, native
flags, account names, directory overrides, credentials, permission policy,
skills, plugins or subagents.

### How a run is resolved

1. Explicit native arguments win. Examples include `--model`, `--effort`,
   Grok's `--reasoning-effort` and Codex's `-c model='"..."'` and
   `-c model_reasoning_effort='"..."'`. Arguments after `--` stay literal.
   A native Codex `--profile` remains a Codex option.
2. For `h-agent run`, explicit `--model`, `--effort`, `--account` and
   `--profile` take priority over the corresponding environment values.
   `AGENT_MODEL`, `AGENT_EFFORT` and `AGENT_CLAUDE_TOOLS` override file
   values. An explicitly empty model or effort delegates to the CLI.
   Empty `AGENT_CLAUDE_TOOLS` omits the launcher tool restriction.
3. The selected profile's first model for this vendor is its preference.
   Selecting another model by name uses that pair's effort when available.
   A profile-wide `effort` comes next.
4. Top-level `vendors` supplies a missing model preference and effort for
   a matching model. Missing vendors inherit the launcher defaults.
5. The launcher otherwise leaves the model to the vendor, requests `high`
   effort and uses `toolset: "lean"`. This limits Claude to `Bash`.
   A named profile with `"toolset": "full"` restores the previous defaults
   across vendors, including `Bash Read Write Edit Glob Grep` on Claude.
   `claude_tools` can select a nonempty subset of those tools in either mode.
   See [the adapter limits](run.md) for what each CLI supports.

Each vendor entry is a nonempty ordered array of model IDs with optional
effort. A later model is available for explicit selection. h-agent never
automatically retries a failed request on another model, vendor or account.
The vendor validates model availability and the effort levels it supports.
`AGENT_SKIP_PERMISSIONS`, `AGENT_CAPTURE`, `AGENT_IDLE_COMPACTION` and
`AGENT_MCP` remain operator settings outside the profile.

### History limits

The `quick` profile above selects at most two complete exchanges from the
last two hours within 16 KiB of rendered dialogue. All three fields are
optional. Selecting a profile alone never creates a session.

```sh
h-agent run claude --profile quick --session review "Explain the failure"
h-agent run codex --profile quick --session review --history-turns 0 "Check independently"
```

Explicit flags override JSON input values, then the selected profile, then
defaults. The second call saves the new exchange while skipping recall.
See [history settings and units](sessions.md#limit-the-context).

### Select MCP servers

Register a server once. Keep HTTP credentials in a separate token file or
environment variable.

```sh
h-agent mcp add docs --url https://docs.example.org/mcp --token-file "$HOME/.config/docs/token"
AGENT_PROFILE=with-docs h-agent claude
AGENT_PROFILE=offline-tools h-agent codex
```

For stdio, supply a nonblank executable after `--`. Each `--env KEY=VALUE`
key must start with an ASCII letter or underscore and contain only letters,
digits and underscores. HTTP registrations reject `--env`. An invalid update
leaves any existing server intact. If an earlier version saved a bad entry,
use `h-agent mcp remove NAME` and register it again.

The registry uses a sibling `.lock` file for writes. Leave it in place.
Concurrent updates to different names are preserved. For the same name,
the last update wins.

With no `mcp_servers` setting, h-agent selects the shared registry. An
explicit list selects names before any token files are read. Missing
entries or unavailable tokens for an explicit list stop the launch.
The ordinary registry skips entries with missing tokens and warns.
`AGENT_MCP=0` overrides every profile and skips registry and token reads.
An empty list does the same. The policy applies to both lean and full toolsets.

```json
{
  "profiles": {
    "with-docs": {"mcp_servers": ["docs"]},
    "offline-tools": {"mcp_servers": []}
  }
}
```

| Adapter | How selection works |
| --- | --- |
| [Claude](claude-adapter.md) | Strict configuration excludes saved servers. An explicit native `--mcp-config` can add servers unless a profile list or `AGENT_MCP=0` restricts the selection. |
| [Codex](codex-adapter.md#registry-mcp-selection) | Reads the effective inventory and disables native entries for this run. Conflicting names, direct MCP settings or an ambiguous discovery context stop the run. A profile list also rules out native directory and profile overrides. |
| [agy](agy-adapter.md) | Uses a private `HOME` when needed. Its tool shells see that home. Existing agy settings, hooks and accounts remain reachable. A workspace server that cannot be isolated stops the launch. |
| [Grok](grok-adapter.md) | Checks user, project and compatibility sources, then applies exclusions and additions to a private configuration. A conflicting name stops the launch. |

Removing an entry with `h-agent mcp remove NAME` affects subsequent launches.
No unrelated server is deleted. Native management commands such as
`h-agent codex mcp list` still use the real account. Run from the intended
working directory. Do not change server definitions while a session is
starting or running. These controls select startup configuration and do
not sandbox the vendor CLI or a shell command it executes.

Use a token file or token environment variable for HTTP authentication.
Stdio arguments and `--env` values are stored literally in the registry
and can be visible in command arguments. Keep secrets out of them.
agy needs a literal HTTP header in a temporary mode-0600 file. Grok stores
the environment variable reference in its private configuration. Use
a private local `TMPDIR` on shared machines. An uncatchable kill or a
power loss can leave temporary files behind.

## h-mesh launch contract and migration

The caller selects a working directory and logical names. Prepare and sign
in once during provisioning. A launch can then use only h-agent operations.

```sh
(
  cd -- "$workspace" || exit 1
  export AGENT_NAME=reviewer-2 AGENT_ACCOUNT=work AGENT_PROFILE=review
  export AGENT_RESUME=1 AGENT_SKIP_PERMISSIONS=0
  exec h-agent "$vendor"
)
```

For an explicit model use `AGENT_MODEL`. `AGENT_RESUME=1` asks Claude, agy
and Grok to `--continue` and Codex to `resume --last`. An explicit native
resume or fork takes precedence. Leave it unset for normal startup. For
native `codex exec` use the vendor's own resume syntax. The vendor chooses
which history matches the current directory. Account and profile names
never authorize access to shared conversations.

Existing h-mesh `hire --profile`, `AGENT_PROFILES` and stored `profile`
values still mean **account**. Map them to `AGENT_ACCOUNT` when moving a
caller over. Introduce `AGENT_PROFILE` separately. Existing Claude and Codex
homes work in place. Keep legacy environment-based launches intact until
their authentication is provisioned in the selected home.

`seedProfile` and `setupConfigDir` retain their original seeding and copying
behavior. Existing h-mesh callers can continue seeding before their project
trust step. New callers should use `account prepare`. Keep the compatibility
helpers and directory layout until h-mesh has migrated trust, status line,
native history inspection and purge, and its rollback path has been tested.

This is the standalone h-agent interface for [issue #4](https://github.com/h-network/h-agent/issues/4).
h-mesh caller changes are separate. For a fresh turn use [`h-agent run`](run.md).
For conversation continuity across providers use [`--session`](sessions.md)
or [`h-agent serve`](middleware.md).
