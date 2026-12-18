# Run one turn

Use `h-agent run` when an app or shell script needs the answer to one prompt.
It starts the selected vendor CLI in the caller's working directory. It uses
Python 3.10+ and the standard library. There is no server, history store or
vendor SDK to install for this command.

```sh
h-agent run claude "Explain this directory"
h-agent run codex --json --effort medium "Which tests cover install.sh?"
printf '%s\n' 'Explain this change' | h-agent run agy --stream -
h-agent run grok --account work --profile review "Summarize the README"
```

Install and authenticate the vendor first. Use a trusted workspace. The
vendor's own project checks still apply, including Codex's Git check.
The launcher adds unattended approval flags by default. Set
`AGENT_SKIP_PERMISSIONS=0` to defer to the vendor. A shell can access
anything allowed by its OS and sandbox.

Use `-` or an omitted prompt to read to EOF on stdin. Prefer stdin for
sensitive or large text. An argument supplied to h-agent itself is visible
to the OS. Use `--` before a prompt starting with a dash. The vendor receives
text on a pipe. Grok reopens `/dev/stdin` and trims surrounding whitespace.
Supply a nonblank prompt. Use `--session NAME` to keep a local conversation,
or pipe a request with `--input-format json` to supply external history.
See [session examples and limits](sessions.md). JSON input and JSON output
are independent.

`--model`, `--effort`, `--account` and `--profile` override their environment
settings for this request. See [model preferences](accounts-and-profiles.md).
For [local inference](../README.md#local-inference-with-vllm-or-ollama) with Claude, Codex or Grok,
set `AGENT_PROVIDER_URL` and `AGENT_PROVIDER_MODEL`. Omit `--model`. Local
agy requests fail before launching the CLI. A model or effort
rejected by a vendor fails the run. h-agent never retries inference on
another model. A vendor may warn when it ignores an effort setting.

With `AGENT_PROVIDER_URL`, Claude launches default to a
4,096-token output budget. Claude Code can otherwise request 32,000 output
tokens, which exceeds the entire context of some local models. Set
`CLAUDE_CODE_MAX_OUTPUT_TOKENS` to override this limit. Leave room for
instructions, tools, prior dialogue and your prompt. Hosted Claude runs
retain their native defaults.

## Choose an output format

Plain text writes the final response followed by a newline. Diagnostics go
to stderr. `--json` writes one terminal object. A typical Codex result is

```json
{"run_id":"80c14fbc8bfa47b787777112203a4904","provider":"codex","status":"completed","duration_ms":321,"response":"The Makefile runs the tests.","vendor_session_id":"thread-1","usage":{"input_tokens":11,"cached_input_tokens":0,"output_tokens":2},"history_turns_included":0,"history_truncated":false}
```

`--stream` writes JSON Lines. Each record has `run_id`, `provider`,
`sequence` (starting at 1) and `type`. For example, a short run can produce

```jsonl
{"run_id":"abc","provider":"codex","sequence":1,"type":"run.started"}
{"run_id":"abc","provider":"codex","sequence":2,"type":"assistant.message","text":"Hello"}
{"run_id":"abc","provider":"codex","sequence":3,"type":"run.completed","duration_ms":314,"status":"completed","response":"Hello","history_turns_included":0,"history_truncated":false}
```

- Render `assistant.delta` chunks as a draft. `assistant.message` may repeat
  those chunks as a whole message. Some vendors only send whole messages.
- `tool.started` and `tool.completed` can include `tool` and `call_id`.
  The event stream excludes tool arguments, raw outputs and native
  diagnostics. Assistant text can still include sensitive information.
- Read the answer from the single terminal event. `run.completed` requires
  a valid native result and a successful process exit. `run.failed` includes
  a safe `error.code`, `error.message` and optional `error.exit_code`.
  `run.cancelled` discards partial answers. Native progress may be incomplete.
- `agent_name` comes from `AGENT_NAME`. `requested_model` reflects an explicit
  model override when available. `model` and `vendor_session_id` come from
  native output. A reported `usage` object and `usage_is_incomplete` flag are
  preserved on every outcome. Missing values stay absent. h-agent neither
  calculates costs nor translates the vendor's counter names.

Successful runs exit 0. Failure exits 1, missing executables 127 and
cancellation 130. Invalid command syntax exits 2 before a run starts.
The runner limits each native JSON line and accumulated delta text to
8 MiB each. SIGINT and SIGTERM cancel the vendor process group. Disconnecting
a [service event stream](middleware.md) leaves that job running.

## Lean defaults

No profile is required. Define a profile such as `"full": {"toolset": "full"}`
under `profiles` and use `AGENT_PROFILE=full` to opt into the earlier tool set.

| CLI | What the default changes | Important limits |
| --- | --- | --- |
| [Claude](claude-adapter.md) | Bash and explicitly configured MCP servers. Lean print mode disables slash commands. The interactive terminal keeps them. | With `jq`, h-agent disables plugins enabled in ordinary settings. Managed plugins and native settings overrides can still apply. |
| [Codex](codex-adapter.md) | Disables optional features, skill discovery, delegation, web and image tools | Shell continuation, patching and MCP discovery depend on the model. Some overrides are experimental. |
| [agy](agy-adapter.md) | Selects a managed `h-lean` agent that declares `run_command` | agy adds `manage_task` and any enabled MCP bridge. An unmanaged file or symlink blocks generation. |
| [Grok Build](grok-adapter.md) | Keeps the terminal and optional MCP discovery in both modes. Suppresses skill listings, subagents, memory, web search and planning. | Requires `jq`. An enabled plugin blocks a lean launch because its hooks can run independently. |

The [registry and profile](accounts-and-profiles.md#select-mcp-servers)
select MCP servers independently of the toolset. `AGENT_MCP=0` excludes
all servers, including those in saved vendor settings. agy uses a private
home for isolated runs and refuses unfilterable workspace servers. Grok
uses a private configuration when it needs to add or exclude servers.

Every `run` starts fresh even if `AGENT_RESUME=1` is inherited. Claude uses
`--no-session-persistence` and Codex uses `--ephemeral`. Other CLIs may keep
local transcripts. Use `h-agent <cli> ...` for native resume, continue, and
other passthrough flags. For bounded cross-vendor history use
[named sessions or structured stdin](sessions.md) or [the HTTP service](middleware.md).
