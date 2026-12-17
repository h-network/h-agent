# Claude lean defaults and one-shot adapter

The [shared runner](run.md) launches Claude Code and emits lifecycle events.

## Launch flags: `h-app/h-agent-lean-claude.sh`

Source the file and call `ha_lean_claude "$@"` after MCP is applied, on session
launches when the profile toolset is lean. It appends to the global `flags`
array and returns 0.

| Flag | When |
|---|---|
| `--disable-slash-commands` | Always. Turns off skills and slash commands. |
| `--strict-mcp-config` | Always in lean mode. Only explicitly supplied MCP configurations are loaded. |

A flag already in `flags`, or in the native arguments before `--`, is not
added again. Tools, model, effort, permissions, capture and resume belong to
the launcher. Login, hooks and project instructions are untouched; `--bare` is
never added.

Limits: Claude has no per-run flag that turns off installed plugins or the
Agent (subagent) tool apart from `--tools`, `--bare` and `--safe-mode`, which
also drop login, hooks or MCP. Plugin and subagent reduction therefore comes
from the launcher's tool list, not from this file.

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
