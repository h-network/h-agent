# Grok lean defaults and one-shot adapter

Two independent pieces support `h-agent grok`. Both follow the Grok Build 1.0.x
headless documentation. Interactive savings are not measured.

## Lean launch flags

`h-app/h-agent-lean-grok.sh` defines `ha_lean_grok`. The launcher sources it and
calls `ha_lean_grok "$@"` after MCP setup when the profile toolset is lean (the
default). It appends to the global `flags` array, reads the global `mcp_active`
(0 or 1) and returns 0. It does not touch model, effort, permissions, capture,
registry or resume.

| Run | Flags added |
| --- | --- |
| Headless (`-p`, `--single`, `--print`, `--prompt-json`, `--prompt-file`), no MCP | `--tools run_terminal_cmd --disallowed-tools search_tool,use_tool` |
| Headless, MCP active | `--tools run_terminal_cmd` (keeps the MCP meta-tools `search_tool` and `use_tool`) |
| Any run | `--no-subagents --no-memory --disable-web-search --no-plan` |

- `--tools` and `--disallowed-tools` are headless-only. The TUI ignores them
  with a warning, so interactive runs get only the global switches.
- The tool input name is `run_terminal_cmd`, not the `run_terminal_command` the
  model sees.
- Native overrides win. Passing `--tools` or `--disallowed-tools` disables both
  tool filters. Passing `--no-subagents`, `--no-memory` or `--experimental-memory`,
  `--disable-web-search` or `--no-plan` suppresses the matching default.
- Arguments after `--` are prompt text and are never inspected.
- Grok 1.0.112 accepted the combined flags and exposed one terminal tool
  in the [headless loopback check](verification.md). The interactive
  effect of the switches remains unmeasured.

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
