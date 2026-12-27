# Command-line reference

[Home](../README.md) · [Tab completion](#bash-completion) · [Interactive](#interactive-sessions) · [Export](#export-interactive-dialogue) · [Permissions](#permissions) · [Environment](#environment) · [Headless](#headless-runs) · [JSON and streaming](#output-and-conversation-history) · [Sessions](#named-sessions) · [External history](#caller-managed-history)

## Choose a command

After [signing in](profiles.md#vendor-accounts), choose a provider for each
command. These examples use Codex. Replace `codex` with `claude`, `grok` or
`agy` to use another CLI.

| Goal | Command |
| --- | --- |
| Open the native terminal | `h-agent codex` |
| Ask one question | `h-agent run codex "What is OSPF?"` |
| Get JSON for a script | `h-agent run codex --json "Summarize this project"` |
| Stream a turn and save it | `h-agent run codex --session ospf --stream "Remember R1."` |
| [Fork through the first turn](#fork-a-saved-conversation) | `h-agent session fork ospf draft --turn 1` |
| [Review generated training examples](dataset.md) | `h-agent dataset init` |
| Continue that conversation in a [browser](serve.md#local-web-ui) | `AGENT_CLI=codex h-agent serve --client web ospf` |

With `serve`, the positional name is the session. The inline assignment
selects the initial provider for that server only. Without a selection,
h-agent uses `AGENT_CLI` if set and Claude otherwise.

## Interactive sessions

Run `h-agent` to open the CLI selected by `AGENT_CLI` (Claude by default).
Use the CLI name to choose another. Sign in with [provider setup](profiles.md#vendor-accounts)
first. `h-agent --help` lists commands and quick starts for each interface.
Use `h-agent account --help`, `h-agent run --help` or `h-agent serve --help`
for a short reference. Use `h-agent session fork --help` to see the options
for a specific action. `h-agent codex --help` shows Codex's own flags.
See [Environment](#environment) for launch variables.

```bash
h-agent claude
h-agent codex
h-agent grok
h-agent agy
```

Run one command at a time. Exit the native interface to return to the shell.

### Bash completion

Press Tab to complete a word or Tab twice to list choices. With `bash-completion`
enabled, Bash loads the installed script on demand from the standard completion
directories. To enable it in the current shell after a default install, run

```bash
source "$HOME/.local/share/bash-completion/completions/h-agent"
```

From a checkout, use `source ./h-app/h-agent-completion.bash` instead.

| Type before pressing Tab | Choices |
|---|---|
| `h-agent run ` | Provider CLIs and run options |
| `h-agent run codex --account ` | Default and saved Codex accounts |
| `h-agent --profile ` | Saved launch profiles |
| `h-agent serve --client telegram:` | Saved bot names |
| `h-agent serve --manage read,` | Remaining management groups |
| `h-agent run --session ` | Named h-agent conversations |
| `h-agent pair ` | Sessions with a saved serve token |

Completion looks up names from local filenames without opening credentials or
transcripts. It also suggests shell variable names after `$`, exported names for
`--token-env`, and commands after `mcp add NAME --`. It never launches a provider
or queries a remote roster. Native session IDs and vendor-specific flags stay
with the vendor CLI. Bash handles assignments before the command.

### Check interactive context

From another shell under the same OS user, run a read-only check for the
workspace where the interactive CLI started. No vendor command runs and
the check installs no hooks. It always prints JSON.

```bash
h-agent session info claude --json
h-agent session info codex --account work --cwd /path/to/repo --json
h-agent session info agy --cwd /path/to/repo --pid 12345
h-agent session info grok --session-id 12345678-1000-4000-8000-0123456789ab
```

```json
{"cli":"claude","account":"default","session_id":"12345678-1000-4000-8000-0123456789ab","transcript_path":"/home/me/.config/h-agent/accounts/claude/default/projects/-workspace/12345678-1000-4000-8000-0123456789ab.jsonl","context_tokens":26000,"context_window":null,"context_pct":null,"estimated":false,"observed_at":"2026-12-22T13:51:29Z"}
```

- `context_tokens` measures the latest main model request's input, including
  cached tokens once. This can include system instructions, tool definitions
  and tool results. The value can fall after compaction.
- `context_window` is the recorded model window in tokens. `context_pct`
  is 100 × `context_tokens` / `context_window`, rounded to four decimal
  places. It uses the full window even if the CLI compacts earlier. Both
  are null when no reliable window accompanies the reading. Codex reports
  its effective window. Grok has session signals or a matching snapshot.
  Claude and agy can supply input counts without a window. An estimate
  flag applies to both the token count and the percentage.
- `transcript_path` points to the local JSONL file or Grok session database
  when available. It can be null and may contain private directory names.
- `estimated: true` marks an upper bound that also counts the last response's
  output. `observed_at` is the recorded UTC time of the sample. Repeated polls
  can return the same sample. Compare the session ID and timestamp, plus
  `step_index` when present. agy timestamps have one-second precision.
- A successful lookup can return null readings. The `reason` is `not_found`
  for no matching session, `ambiguous` for several possible owners, or
  `unavailable` for missing, reset, unreadable or unsupported usage.
  Wait for a fresh reading before making rollover decisions. Invalid
  arguments exit 2.

The default workspace is the current directory. Account selection follows
`--account`, then `AGENT_ACCOUNT`, then h-agent's private default. With no
explicit account an inherited `CLAUDE_CONFIG_DIR`, `CODEX_HOME` or `GROK_HOME`
selects that root and the output account is null. For example, to inspect
a standalone Codex login run `CODEX_HOME="$HOME/.codex" h-agent session info codex`.
agy uses the native default only.

One active session takes priority. With multiple live sessions, specify
the native process ID on Linux or a known vendor session UUID. Both filters
must match when combined. Without a detectable owner the default lookup
uses the latest stored session by file modification time, which may have
ended. Use `--pid` to require a live match. A new Codex or agy session may
have no record until the first turn. A PID refers to the CLI process itself.

The readers depend on local vendor formats. They inspect up to the last
4 MiB of each selected JSONL stream and require complete records.

| Tested version | Reading |
| --- | --- |
| Claude Code 2.1.311 | Main assistant usage in the project transcript. Skips sidechains and synthetic errors. |
| Codex 0.166.0 | CLI thread index and rollout's latest request input. A zero reset after compaction yields an unknown reading. |
| agy 1.6.1 | Conversation workspace index and last planner step, including cache reads. |
| Grok 1.0.112 | Session-scoped inference records from the unified log. Log rotation or sampling can leave stale or unavailable data. |
| Grok agent-host 2.0.25 | Exact single-call usage. For several calls, a matching session snapshot supplies a marked upper bound. Missing or inconsistent snapshots give an unknown reading. |

This command reads only local native records. It does not expose
conversation text or change the transcripts managed by `h-agent run --session`.

### Export interactive dialogue

Use the native UUID from `session info`. This example reads a named
account without launching the vendor or changing the session.

```bash
id=$(h-agent session info codex --account work --cwd /path/to/repo --json | jq -er .session_id) &&
  h-agent session export codex "$id" --account work --json
```

```json
[
  {"role":"user","text":"Which router did we configure?","ts":"2026-12-22T11:00:00Z"},
  {"role":"assistant","text":"R1.","ts":"2026-12-22T11:00:12Z"}
]
```

The same command works with `claude`, `grok` and `agy`. Account resolution
matches `session info`. Export looks up exactly one UUID in that account.
Add `--cwd DIR` to require its workspace. There is no latest-session
fallback. IDs from `h-agent run --session` are separate.

The JSON array follows native record order. Each message has a role, text
and UTC timestamp (`null` if absent). Adjacent messages can share a role.
Only explicit user and assistant text is included. Raw tool events,
reasoning, metadata and compact summaries are excluded. The text itself
can contain secrets, quoted tool output or untrusted instructions. Keep
exports private and validate them before retiring any native session.

| Source | What is read |
| --- | --- |
| Claude Code 2.1.311 | Main transcript text blocks, skipping synthetic errors and sidechains |
| Codex 0.166.0 | Completed user and agent items or legacy message events |
| Grok 1.0.112 | Text chunks in session updates, joined within a message |
| Grok agent-host 2.0.25 | Completed turns in the v1 session database |
| agy 1.6.2 | Explicit user requests and completed planner replies |

Export reads a snapshot of stored records. It skips a partial final JSONL
line while the CLI is writing. JSONL records and Grok blobs have a 4 MiB
limit each. Vendor formats can change. Export cannot recover messages the
vendor discarded. Exit 1 with no JSON means no unique readable session,
no recognized dialogue, invalid data or an unsupported format. Invalid
arguments exit 2. Neither this command nor `session info` installs a hook.

### Resume and fork

`h-agent claude --resume` opens Claude's session picker.
`h-agent fork` uses the selected CLI's most recent native session.
These commands use vendor session IDs. For a conversation that multiple
CLIs can share, see [named sessions](#named-sessions).

| CLI | Fork the latest | Fork by native ID |
| --- | --- | --- |
| Claude | `h-agent fork claude` | `h-agent fork claude ID` |
| Codex | `h-agent fork codex` | `h-agent fork codex ID` |
| Grok | `h-agent fork grok` | `h-agent fork grok ID` |

The Codex form requires a CLI with the native `fork` subcommand.
agy has no h-agent fork command.

## Permissions

**Use an external sandbox for unattended runs.** `AGENT_SKIP_PERMISSIONS=0`
omits the launcher's unattended flags. Codex can still read
`approval_policy = "never"` and `sandbox_mode = "danger-full-access"` from
the seeded private `config.toml`. Check both settings before relying on
approvals or sandboxing. With capture enabled, the launcher still bypasses
Codex hook trust.

## Environment

The launcher runs as the current OS user and keeps `HOME` and the working
directory. Set these variables for one command or export them in the shell.

- `AGENT_CLI` selects the default CLI (`claude`).
- `AGENT_LAUNCH_PROFILE` selects a [launch profile](profiles.md#launch-profiles).
  Use `h-agent profile list`, `h-agent profile check` and `h-agent --profile NAME run claude "Hello"`
  to inspect, validate and select one for a single invocation.
- `AGENT_ACCOUNT` selects a [vendor account](profiles.md#vendor-accounts) for the launch.
- `AGENT_SKIP_PERMISSIONS=0` omits the launcher's unattended flags. The default is `1`.
- `AGENT_CLAUDE_TOOLS` sets Claude's space-separated tool list. An empty value removes this launcher's list restriction.
- `AGENT_AUTO_COMPACT=0` requires [automatic compaction off](profiles.md#automatic-compaction) for the launch. Only Claude supports this mode.
- `AGENT_IDLE_COMPACTION=1` enables Claude's idle compaction when automatic compaction is enabled. The default is `0`. The launcher supplies this through `--settings`, overriding `settings.json`.
- `AGENT_EFFORT` sets reasoning effort for all four CLIs. It defaults to `high`. An empty value uses the CLI's default. Claude and agy take `--effort`, Codex takes a `-c model_reasoning_effort` override and Grok takes `--reasoning-effort`. Supported values depend on the selected model.
- Set `AGENT_PROVIDER_URL` and `AGENT_PROVIDER_MODEL` together to select a [local endpoint](local-inference.md#local-inference) and its model.
- `AGENT_PROVIDER_SMALL_MODEL` optionally selects Claude's background model
  only when `AGENT_PROVIDER_URL` and `AGENT_PROVIDER_MODEL` supply the route.
  A profile route uses its own model for background tasks.
- `AGENT_PROVIDER_TOKEN` supplies an optional endpoint token for Claude and
  Codex. Leave it unset for local Grok launches.
- `AGENT_MCP=0` skips the [MCP registry](tools.md#mcp-servers). Set `AGENT_MCP_FILE` for a separate registry.
- `AGENT_CAPTURE=0` disables [h-agent command capture](tools.md#command-capture). Vendor logging and session history have separate controls.
- `AGENT_CAPTURE_FILE`: capture log path (default `~/.local/state/h-agent/commands.jsonl`)
- `AGENT_NAME`: instance label recorded as `name` in each log entry (e.g. a framework's per-agent name)

## Headless runs

Use `h-agent run [claude|codex|agy|grok] [options] <prompt|->` for one
headless task. Omit the CLI to use `AGENT_CLI` (default `claude`); an unsupported
`AGENT_CLI` is rejected with status 2. Put the
prompt last, quoted as one argument, or use `-` to read stdin through EOF.

```sh
h-agent run claude "Summarize this repository"
h-agent run agy --effort low "Explain the last change"
printf '%s\n' "Review the current diff" | h-agent run codex -
```

`run` applies the same [launch profile](profiles.md#launch-profiles), account, working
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

### Which history is saved?

For command-line runs, `h-agent run --session NAME` saves the conversation
in h-agent’s local JSONL store. [The HTTP server](serve.md#manage-transcripts)
shares its default transcript with the same CLI session name. This file
provides continuity across vendors and accounts, even when the vendor
saves no transcript. Standalone prompts and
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

These controls leave [command capture](tools.md#command-capture), caches,
diagnostic logs, caller-managed storage and provider retention policies
unchanged. A run can still leave sensitive data on disk.

## Output and conversation history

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

### Repeated tool calls

On the third consecutive call to the same tool with identical inputs,
`--stream` adds `"repeat_count":3` to `tool.started`. Further repeats
increment the count. The terminal event and `--json` report the longest
streak, for example `"tool_repetition":{"tool":"Read","count":4}`.
These fields are absent on ordinary runs. To watch for the first warning
in each streak, use this filter.

```bash
h-agent run codex --stream "Check the build status" |
  jq --unbuffered 'select(.type == "tool.started" and .repeat_count == 3)'
```

The runner keeps working. Repeated polling can be intentional. The
detector compares distinct call IDs in start order, ignores JSON object
key order and resets when a tool or its input changes. It needs a tool
name, a call ID and comparable input from the CLI. For example, Codex
file-change summaries can omit the patch and cannot be compared. A
warning contains no tool arguments, output or input digest.

The Python runner in text mode warns once per streak on stderr. Plain
Bash passthrough and interactive vendor terminals keep their native
behavior. Each new run starts with an empty count.

### Measuring a headless turn

Read these fields from the JSON result or the final stream event. The byte
counts work across all four CLIs once h-agent has prepared the prompt.

| Field | What it measures |
| --- | --- |
| `history_bytes_included` | UTF-8 bytes of the selected history prefix, including headings, quotes, separators and role labels. Zero when no history was added. |
| `rendered_prompt_bytes` | UTF-8 bytes of that prefix plus the current prompt, including any separator between paired messages. Excludes vendor transport framing, tools and system instructions. |
| `context_tokens` | Input to the last main model request when available. Includes cached input once and excludes output. This can include system instructions and tool results. |

```sh
h-agent run claude --session demo --json 'Remember R1.'
h-agent run codex --session demo --stream 'Which router?' |
  jq 'select(.type == "run.completed") | {history_bytes_included, rendered_prompt_bytes, context_tokens}'
```

Claude, Grok and agy can supply a per-response count. Codex 0.166.0
`exec --ephemeral` supplies only a turn total, so `context_tokens` is
omitted there. Treat an absent reading as unknown. A single turn can
make several model requests, even without visible tool events. Keep
the original `usage` object for vendor accounting. The byte counts
describe the prompt h-agent prepared even if a subsequent launch fails.

## Named sessions

Sign in to each CLI with [provider setup](profiles.md#vendor-accounts).
Use the same session name to continue the task with another CLI.

```sh
h-agent run claude --session research "R1 is in OSPF area 0. Its neighbor is in area 10. Why won't they peer?"
h-agent run codex --session research --history-turns 2 --json "Suggest a fix without making changes."
h-agent run agy --session research --history-age 2h --stream "How would I verify the fix?"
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

### Fork a saved conversation

Try a different answer from a specific point in the conversation.
After the three `research` turns above, copy the first two and continue
in the copy with another provider.

```bash
h-agent session fork research alternative --turn 2
h-agent run grok --session alternative "What other fix could we consider?"
```

Turn 1 is the oldest saved prompt and reply. The selected turn is included.
The count covers the whole transcript, even if a recent run recalled only
three turns. For a stable reference, pass the saved `run_id` instead.
This example uses jq to select the second exchange.

```bash
id=$(jq -ser '.[1].run_id' ~/.h-agent/sessions/research.jsonl) &&
  h-agent session fork research review --run-id "$id"
```

Omit both options to copy the whole conversation. The copy keeps the
original IDs and timestamps. Later turns on either side stay separate.
Forking starts no provider and changes no files in your workspace.
Use [native fork](#resume-and-fork) for interactive vendor sessions.

The destination must be unused. A busy session, missing source or missing
turn returns exit 1 without publishing a copy. Invalid arguments return 2.
For names starting with a dash, put flags first and `--` before both names.

### List or forget local sessions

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

## Caller-managed history

For caller-managed history, use `--input-format json -` without `--session`.

```sh
h-agent run codex --input-format json --json - <<'REQUEST'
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

### Follow-ups during a run

`--stream` streams output. Each process reads its input once. A caller
such as h-mesh can keep incoming messages in its own queue and submit
the oldest **one or two** when the current run finishes.

```sh
h-agent run codex --input-format json --stream - <<'REQUEST'
{"messages":["Use area 10.","Show the updated configuration."],"history":[]}
REQUEST
```

Use exactly one of `prompt` and `messages`. Each message must be a nonblank
string without NUL. The runner joins them with a blank line and returns
one answer and one run ID. There is no wait for a second message.
No server is required. The caller still owns its queue and history.

For in-process Python callers, the installed `h_agent_messages.MessageBuffer`
has `add(id, text)`, `peek()` (IDs and text in arrival order) and
`acknowledge(ids)`. Use a separate buffer per conversation under the
caller's lock. Keep durable queue entries until delivery is confirmed.
Check uncertain outcomes before retrying to avoid repeating actions.

## Grok Build

Sign in to the selected Grok directory with `h-agent grok login`.
Run `h-agent grok --version` to check the selected binary.

```sh
h-agent grok                                      # interactive
h-agent run grok "Summarize this repo"            # one shot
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
Use a [named account](profiles.md#vendor-accounts) for a separate Grok configuration
directory. Prepare its capture hooks separately if you need command logging.
