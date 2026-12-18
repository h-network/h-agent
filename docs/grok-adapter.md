# Grok lean defaults and one-shot adapter

## Lean sessions

Grok Build 1.0.112 reads a small agent definition from the h-agent installation
through `GROK_AGENT`. Its `discoverSkills: false` setting removes skill
descriptions from the prompt. A tool allowlist alone still sends those
descriptions. The definition has no prompt body, so project instructions
remain available.

| Selection | What the model can use |
| --- | --- |
| Default, including the TUI | The terminal (`run_terminal_command`) |
| MCP active | The terminal plus `search_tool` and `use_tool` for MCP |
| Native `--tools` or `--disallowed-tools` | Grok's native tool selection, with skill discovery still off |
| Explicit `--agent` or nonempty `GROK_AGENT` | The chosen agent's instructions and discovery settings |
| Named profile with `"toolset": "full"` | Native Grok defaults, without the lean definition, plugin check or lean switches |

Grok's interactive client ignores the headless tool flags. The definition
limits both modes. Headless launches also keep `--tools run_terminal_cmd`
and, without MCP, `--disallowed-tools search_tool,use_tool` unless the caller
supplies a tool filter. Both modes use `--no-subagents`, `--no-memory`,
`--disable-web-search` and `--no-plan`. Native overrides win. Parsing ends
at `--` and skips prompt values.

### Plugins and hooks

Grok can run plugin hooks even with skill discovery off. It has no per-run
switch for all installed plugins. In lean mode h-agent checks
`grok inspect --json` with `jq` before starting a session. An enabled plugin,
an unreadable inventory or an explicit `--plugin-dir` stops the launch with
exit 2. Disable unwanted plugins in Grok or deliberately choose a full
profile. The launcher leaves plugin configuration, ordinary hooks, login
state and approval settings alone. Management commands such as
`h-agent grok plugin` remain available.

On 1.0.112, interactive and one-shot requests to a loopback model both
retained an `AGENTS.md` marker and advertised one terminal tool. Neither
included planted user or project skills or a custom subagent description.
The full profile restored the markers and ran a test plugin hook. The lean
check stopped that plugin before it ran or sent a model request.
See [verification](verification.md) for the other clients.

## MCP selection

Grok 1.0.112 starts servers even when its discovery tools are hidden.
The launcher checks `grok inspect --json`, which finds project `.mcp.json`
servers missing from `grok mcp list --json`. It turns off compatibility
imports and managed connectors for the process. It also checks native
definitions for name conflicts before adding a service. Launch from the
target directory. Changing workspace through native flags would invalidate
the inventory.

When the inventory or registry requires filtering, hosted runs get a private
`GROK_HOME`. h-agent copies the original `config.toml` into that directory,
keeps existing sessions and hooks accessible and points Grok's login reader
at the original location. Native `mcp disable` and `mcp add` operate on the
temporary copy. Other settings changed in that copy last for one launch.
Local inference already uses a temporary home. The supervising launcher
cleans it up on normal exit and handled signals. A forced kill can leave
a temporary directory containing private configuration.

## One-shot adapter

`h_agent.grok` (Python 3.10+, standard library only).

`command(prompt) -> (argv, stdin_text)` returns
`--prompt-file /dev/stdin --output-format streaming-json` and the prompt as
stdin. Headless Grok does not read piped stdin as the prompt, so the prompt
file is the stdin pseudo-file. The prompt never appears in argv. Notes:

- Grok trims leading and trailing whitespace. An empty prompt raises
  `ValueError`.
- `/dev/stdin` must be a pipe or file. Spawn with `subprocess.Popen` pipes. A
  socket on fd 0, which some async spawners create, cannot be reopened.
- The executable and launcher flags (model, effort, permissions) come from
  `h-agent grok`.

`Adapter().feed(event) -> list[dict]` takes one decoded `streaming-json` line.

| Native line | Result |
| --- | --- |
| `text` | `assistant.delta` with `text` |
| `tool_call` (first sight of `toolCallId`) | `tool.started` with `call_id` and `tool` (when `toolName` is known) |
| `tool_call_update` or `tool_call` with status `completed` or `failed` | `tool.completed`, once per call |
| `end`, `stopReason=end_turn` | `assistant.message` with the final response, result `completed` |
| `end`, `stopReason=cancelled` | result `cancelled` |
| `end`, `refusal`, `max_tokens`, `max_turn_requests` or anything else | result `failed` |
| `error` | result `failed` |
| `thought`, `usage`, `plan`, `available_commands`, unknown | ignored |

`assistant.message` carries the whole final answer so a consumer can replace
its draft. The adapter never emits `run.*` events. Tool input, output and
titles are never copied.

`adapter.result` is `None` until a native terminal line. Then it is a dict:

- `status`: `completed`, `failed` or `cancelled`.
- `response` (completed only): text of the last model response, not text that
  preceded a tool call.
- `vendor_session_id` from `sessionId`; `model` from `modelUsage` when it has
  exactly one key; `usage` is the native object, copied unchanged;
  `usage_is_incomplete` when reported, even with no `usage`. Missing fields are
  omitted. Usage is kept on failed and cancelled runs.
- `error` (failed only): `{"code", "message"}` with fixed generic text. Codes:
  `refused`, `limit_reached`, `vendor_error`. Grok's own message is dropped.

An `error` line is treated as terminal. A later `end` line only adds missing
`usage`, session and model fields and never changes the status. After a
terminal the adapter ignores further events.

The adapter cannot see the process. The runner owns exit status, a missing
terminal line and cancellation, and must fail a run whose `result` is still
`None` at EOF.

## Tests

```sh
PYTHONPATH=h-app python3 -m unittest discover -s h-app/test -p test_grok.py
```

The tests use sanitized fixtures in `h-app/test/fixtures/grok/` and need no Grok
binary or account.
