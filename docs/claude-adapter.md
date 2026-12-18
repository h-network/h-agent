# Claude lean defaults and one-shot adapter

The [shared runner](run.md) launches Claude Code and emits lifecycle events.

## Launch flags: `h-app/h-agent-lean-claude.sh`

Interactive `h-agent claude` sessions keep Claude's slash commands, including
`/model`, `/effort`, `/context` and `/permissions`. This includes resume and fork.
You can invoke a local skill by name. The default Bash toolset keeps skill
descriptions out of the model's prompt. To turn off the menu for a particular
session, pass `--disable-slash-commands`.

The launcher calls `ha_lean_claude "$@"` after MCP selection. A `full` toolset
skips the lean helper. The shared MCP policy applies to both toolsets.

| Control | Effect |
|---|---|
| `--disable-slash-commands` | Added in lean print mode (`-p`, `--print` or redirected stdout), including `run` and `serve`. Prevents a slash-prefixed prompt from invoking a local skill. |
| `--strict-mcp-config` | Loads only explicitly supplied servers, including those selected from the h-agent registry. The launcher also sets [`ENABLE_CLAUDEAI_MCP_SERVERS=false`](https://code.claude.com/docs/en/mcp#disable-claudeai-connectors) for Claude sessions to disable automatic connector fetching. |
| `enabledPlugins` set to `false` in the launcher's `--settings` | Turns off every plugin that user, project or local settings enable: its skills, commands, agents, hooks and MCP servers. |
| `--disallowed-tools=Agent,Skill` | Suppresses model delegation and skill invocation while keeping the interactive menu. When slash commands are disabled, only `Agent` needs a separate denial. Explicit native tool choices still take precedence. |

A flag already in `flags`, or in the native arguments before `--`, is not added
again. A native `--settings` is the caller's choice and disables the plugin step.
Tools, model, effort, permissions, capture and resume belong to the launcher.
Login, hooks, user and project instructions and approval choices are untouched.
`--bare`, `--safe-mode`, `--restricted` and `--setting-sources` are never added.

### Why per-launch settings and not a switch

No Claude flag disables all plugins. The plugin step reads `enabledPlugins` from
the files Claude reads for them with `jq` (see below), and merges
`{name: false}` for each into the launcher's single `--settings` JSON, next to the
capture hooks. It takes a few `jq` calls and starts no Claude process. Missing or malformed files are ignored. If a settings file mentions
`enabledPlugins` and `jq` is missing, a lean launch stops with exit 2.

#### Which settings files count

Claude 2.1.311 was launched from a subdirectory of a git repository, in `-p` mode
and in the interactive TUI, with `demo` enabled in one file at a time:

| File | From the repository root | From a subdirectory |
|---|---|---|
| `$CLAUDE_CONFIG_DIR/settings.json` or `~/.claude/settings.json` | loaded | loaded |
| `<cwd>/.claude/settings.json` and `settings.local.json` | loaded | loaded |
| `<repo root>/.claude/settings.local.json` | loaded | **loaded** |
| `<repo root>/.claude/settings.json` | loaded | not loaded |
| a directory between the root and the working directory | n/a | not loaded |
| anything above the repository root, or a parent of a non-git directory | not loaded | not loaded |

The launcher reads exactly those files. It finds the root by walking up from the
working directory to the first `.git` (directory or file) with a `test`, never
past it, and reads nothing outside a repository except the working directory.
A file that does not contain `enabledPlugins` costs no process, so sessions
without plugins start no `jq`. A test using the real CLI (`test_vendor_canary_...`)
fails if Claude starts reading the root's `settings.json` from a subdirectory.

### Evidence

Claude Code 2.1.311, a private `HOME` with a local marketplace holding a plugin
that contributes a skill, command, agent, hook and MCP server, a project skill,
project agent and `CLAUDE.md`, and a loopback endpoint that recorded the first
request. No account or model was used. `h-app/test/test_claude.py` (`RealCliTest`) repeats this through
the real launcher when `claude` and `jq` are installed.

| Launch | Plugin | Skills | Plugin hook | Plugin MCP | Agent tool | Instructions | Capture hook |
|---|---|---|---|---|---|---|---|
| `--tools Bash` only | loaded | 20 listed | runs | `plugin:demo:plugsrv` | absent | present | n/a |
| + `--disable-slash-commands --strict-mcp-config` | loaded | none | **runs** | none | absent | present | n/a |
| + `enabledPlugins:{demo:false}` in `--settings` | gone | none | none | none | absent | present | runs |
| `--tools default`, no lean flags | loaded | in prompt | runs | in prompt | present | present | n/a |
| `--tools default` + all four controls | gone | none | none | none | **absent**, no Explore or project agent in prompt | present | n/a |
| interactive TUI through `h-agent claude` | gone | absent from model prompt | none | none | absent | present | `SessionStart` logged |

Tool-schema size, for the same prompt, falls from about 29.8 KB (`--tools
default`) to about 4 KB with the lean default (Bash and a placeholder).

### Vendor constraints found

- **A second `--settings` replaces the first**; it does not merge. The capture
  hooks stop firing if plugin settings are passed separately, so the plugin
  entries must be merged into the one value.
- **`--disallowed-tools` is variadic.** `--disallowed-tools Agent PROMPT` makes the
  option swallow the prompt and fail with "Input must be provided". The `=` form
  takes one value and is safe in front of native arguments.
- **`--setting-sources project,local` is not a substitute.** It drops plugins but
  also user instructions (`~/.claude/CLAUDE.md`), user hooks and user settings.
- **`enabledPlugins` has no wildcard** (`"*": false` is ignored), so plugins
  are named individually.
- `--disable-slash-commands` alone leaves plugin hooks, plugin agents and plugin
  MCP configuration active; `--strict-mcp-config` removes only the MCP part.
- The built-in `cc-plugin-*` plugins and anything enabled by managed (policy)
  settings or `--plugin-dir` cannot be turned off this way and stay loaded.
- With `--tools Bash`, skills, agents and plugin MCP never reach the prompt, so
  the controls above mainly stop plugin hooks and startup work. With a wider tool
  list they also remove skill and agent listings.
- The CLI-default tool set (`AGENT_CLAUDE_TOOLS=''`) still includes `ListAgents`,
  `Workflow` and `ScheduleWakeup`; only Agent and Skill are removed.

### Opt-out

`AGENT_PROFILE` with `"toolset": "full"` skips this file entirely. A native
`--tools` naming Agent, `--settings`, `--disable-slash-commands` or
`--strict-mcp-config` overrides the matching control only.

## One-shot adapter: `h-app/h_agent/claude.py`

`command(prompt) -> (argv, stdin)` returns the native arguments without the
executable (`-p --output-format stream-json --verbose
--include-partial-messages --no-session-persistence`) and the prompt as stdin
text, so dash-leading, multiline and Unicode prompts pass unchanged. The run
is not persisted; the vendor still reports a `session_id`.

`Adapter().feed(event) -> list[dict]` takes one parsed stream line.

| Native event | Emitted |
|---|---|
| `stream_event` `text_delta` | `{"type":"assistant.delta","text"}` |
| `assistant` text block | `{"type":"assistant.message","text"}` |
| `assistant` `tool_use` block | `{"type":"tool.started","tool","call_id"}` |
| `user` `tool_result` block | `{"type":"tool.completed","call_id"}` plus `tool` when known |

Deltas and the following full message repeat the same text; callers use one.
Tool inputs and results are never copied. Subagent traffic, thinking deltas and
synthetic API-error messages are dropped.

`adapter.result` stays `None` until the native `type=result` line, then holds:

- `status`: `completed`, `failed` or `cancelled`.
- `response` (completed only), `vendor_session_id`, `model` (from the init
  event, never a synthetic one), `usage` (the raw terminal object, deep
  copied) and `usage_is_incomplete` (only if the vendor sent it). Missing
  fields are omitted.
- `error {code, message}` on failure, with fixed generic text. Codes:
  `provider_error`, `max_turns`, `budget_exceeded`, `execution_error`,
  `vendor_error`, `malformed_result`. Native result text is never copied.

Failure is any result with `is_error` not false or a subtype other than
`success`; note that API errors arrive as `subtype=success, is_error=true`.
`cancelled` is chosen when the subtype or `terminal_reason` mentions abort,
cancel or interrupt. This is unverified against a real cancelled run. A stream
that ends without a result leaves `result` as `None`; the caller must treat
that, and a nonzero exit, as failure. Events after the terminal one are
ignored.

## Fixtures and tests

`h-app/test/fixtures/claude/*.jsonl` were captured from the real Claude Code
2.1.311 binary in an empty temporary home, against a loopback mock of the
messages endpoint with a fake key, then trimmed (ids, timings, cost and large
metadata removed). The provider error text in `api_error_stream.jsonl` is a
planted marker used to prove it is not leaked.

    PYTHONPATH=h-app python3 -m unittest discover -s h-app/test -p test_claude.py
