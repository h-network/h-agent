# Antigravity CLI (`agy`) Adapter and Lean Defaults

This document describes the `agy` one-shot streaming adapter (`h-app/h_agent/agy.py`)
and the lean session defaults helper (`h-app/h-agent-lean-agy.sh`), verified against
`agy 1.5.32`.

## One-shot command (`h_agent.agy.command`)

```python
argv, stdin_text = agy.command(prompt)
```

- Returns native streaming arguments without the executable:
  `["--disable-slash-commands", "--input-format", "stream-json", "--output-format", "stream-json"]`
- Delivers the prompt on `stdin` as one compact NDJSON line:
  `{"event":"user","message":{"content": prompt}}\n`
- Closing `stdin` after writing the line causes `agy` to finish the single turn,
  emit its terminal `result` event, and exit cleanly.
- Delivering the prompt via `stdin` avoids `agy -p` flag-ordering pitfalls,
  shell/argv length limits, and dash-leading argument ambiguity while preserving
  multiline text and Unicode. `--disable-slash-commands` prevents prompt lines
  beginning with `/` from expanding CLI skills or slash commands.

## Stream parser (`h_agent.agy.Adapter`)

`Adapter.feed(event)` consumes parsed NDJSON objects from `agy --output-format stream-json`:

| Native `agy` event | `feed()` return | `adapter.result` effect |
|---|---|---|
| `init` | `[]` | Captures `conversation_id` and `init.model` when present |
| `step_update` (`step_type="agent_response"`, non-empty `text_delta`) | `[{"type": "assistant.delta", "text": ...}]` | None (per-step `usage` is ignored) |
| `step_update` (`step_type="tool"`) | `tool.started` and/or `tool.completed` with `tool` and `call_id` only | None (tool parameters and outputs are dropped) |
| `result` | `[]` | Sets terminal `adapter.result` once |
| Unrecognized / post-terminal events | `[]` | Ignored |

### Terminal `adapter.result` mapping

- `adapter.result` stays `None` until a native `event="result"` arrives.
- `status`:
  - `SUCCESS` (with string `response`) → `"completed"` with `"response"`.
  - `CANCELED`, `CANCELLED`, `INTERRUPTED` → `"cancelled"`.
  - `ERROR`, `INVALID`, `WAITING`, `RUNNING`, or malformed payload → `"failed"` with a safe generic `error: {"code": ..., "message": ...}`. Raw vendor error text is never forwarded.
- Optional fields (`vendor_session_id`, `model`, `usage`, `usage_is_incomplete`) are included only when reported by `agy` and omitted otherwise.
- Terminal `usage` is preserved verbatim (including native fields such as `thinking_tokens`, `cache_read_tokens`, and explicit zeros) and is never summed with intermediate `step_update.usage` records.

## Lean session defaults (`h-app/h-agent-lean-agy.sh`)

When the launcher runs `agy` with the default lean toolset, it sources
`h-app/h-agent-lean-agy.sh` and calls `ha_lean_agy "$@"` after MCP setup.

- Generates a managed custom agent at `~/.gemini/config/agents/h-lean.md` with
  `excludeDefaultComponents: true`, `mainAgent: true`, `subagent: false`, and
  `tools: [run_command]` (the `agy` runtime automatically pairs `manage_task`
  with `run_command`), and appends `--agent h-lean` to `flags`.
- **Overrides before `--`**: if `--agent`, `--agent=...`, or `--remote-agent`
  appears before `--`, `ha_lean_agy` returns `0` without modifying `flags` or
  writing files. Values of value-taking flags (such as `-p --agent`) and
  arguments after `--` are not treated as agent overrides.
- **Existing user files**: generated files carry the marker
  `<!-- h-agent-managed: h-lean -->` and are updated atomically (`mktemp` + `mv`).
  If an unmanaged `~/.gemini/config/agents/h-lean.md` or a symlink exists at
  that path, `ha_lean_agy` leaves it untouched and **fails with a non-zero exit
  status and clear error on `stderr`** rather than silently widening the tool
  set. The caller can remove the conflicting file, pass `--agent` explicitly,
  or select a wider profile.
- **MCP** stays available with `--agent h-lean`. agy adds `call_mcp_tool`,
  `list_resources` and `read_resource` when a server connects. A local
  read-only test server returned a fresh marker through this bridge.
  The agent file contains no server definitions or credentials.

## Per-run MCP isolation (`h-app/h-agent-mcp-agy.sh`)

`agy 1.5.32` has no `--settings` key, environment variable, or custom-agent
frontmatter flag that suppresses `~/.gemini/config/mcp_config.json` (or global
plugin `mcp_config.json` files) while keeping `HOME` unchanged, and its HTTP
`mcp_config.json` headers do not expand `${VAR}` placeholders.

To provide per-run MCP selection without mutating or deleting user
registrations:

- **`ha_mcp_agy "$selected" "$@"`** is called once after MCP selection (and
  after `_ha_agy_ensure_lean_agent` when lean). `$selected` is a JSON object
  mapping server names to h-agent entries (`{}` means none).
- **Clean launches**: when `$selected` is `{}` and neither
  `~/.gemini/config/mcp_config.json` nor `~/.gemini/config/plugins/*/mcp_config.json`
  contains an enabled server (`disabled != true`), `ha_mcp_agy` leaves `HOME`
  completely unchanged (`ha_mcp_agy_active=0`) and creates no temporary files.
- **Isolated launches**: when `$selected` is non-empty or an enabled native or
  global-plugin MCP server exists, `ha_mcp_agy` creates a private `0700`
  temporary directory (`$TMPDIR/h-agent-agy.XXXXXX`) and writes an ephemeral
  `0600` `.gemini/config/mcp_config.json`.
  - Existing entries under `~/.gemini/` (such as `antigravity-cli/`, preserving
    login, `settings.json`, approvals, and conversations) except `config` are
    symlinked into the private `.gemini/`.
  - Existing entries under `~/.gemini/config/` (such as `agents/`, `hooks.json`,
    `config.json`, `projects/`) except `mcp_config.json`, `plugins`, and
    `plugins.json` are symlinked into the private `.gemini/config/`.
  - `$HOME` is never symlinked wholesale, original files are never copied or
    modified, and no new files are written into the user's real `$HOME`.
  - HTTP bearer tokens are read from the exported `mcp_token_var "$name" agy`
    environment variable via `jq`'s `env` (never in argv), written only to the
    ephemeral `0600` `mcp_config.json`, and unset in the `agy` child
    environment.
- **`ha_exec_mcp_agy "${flags[@]}" "$@"`** runs in place of `exec agy`. On
  clean launches it calls `exec agy "$@"` directly. On isolated launches it
  supervises `agy` with `HOME` set to the private directory, forwards `TERM`
  and `HUP`, preserves foreground `INT`, and removes the private directory on
  normal exit, launch failure, or signals. Concurrent `agy` runs in the same
  `HOME` each get their own isolated directory.

### `HOME` tradeoff and alternate MCP sources (`agy 1.5.32`)

- **Tool shells inside isolated runs**: while an isolated `agy` process runs,
  `HOME` inside `agy` and its `run_command` child shells points at the private
  temporary directory (not the user's real `$HOME`). Existing `agy` state
  (`antigravity-cli`, `hooks.json`, `agents`) remains shared through targeted
  symlinks, while `~/.gitconfig`, `~/.ssh`, and other top-level dotfiles are
  intentionally not symlinked. Clean launches (`selected == "{}"` with no
  enabled native/global-plugin MCP servers) keep the real `HOME` unchanged.
- **Workspace MCP files**: `agy 1.5.32` also loads MCP configs from workspace
  customization directories (`.agents/`, `.agent/`, `_agents/`, `_agent/` —
  including `mcp_config.json`, `plugins/*/mcp_config.json`, and `plugins.json`)
  walking from `cwd` up to the Git repository root. Because those live in the
  workspace rather than `$HOME`, `ha_mcp_agy` scans from `cwd` up to the
  repository root and **fails closed (exit `2`) before launching `agy`** with a
  generic error (never printing config contents) whenever an enabled workspace
  MCP server or workspace `plugins.json` would run outside `h-agent` isolation.

## Verified lean scope (`agy 1.5.32`, headless and interactive PTY)

Verified against an isolated loopback gateway (`AGY_LLM_GATEWAY_URL`) in a
disposable `HOME` and Git repository planted with inert markers for global and
project skills, global and project plugins (skills, `always_on` rules, and
agents), global and project custom subagents, `AGENTS.md` / `GEMINI.md`, and a
`SessionStart` hook in `~/.gemini/config/hooks.json`:

| Mode | Tools | Tool bytes | `systemInstruction` bytes | Skills / plugins / vendor subagents | `SessionStart` hook |
| --- | --- | ---: | ---: | --- | --- |
| Native baseline (headless) | 15 | 23,698 | 15,460 | Present (global, project, bundled, plugin) | Fired |
| Native baseline (interactive PTY `-i`, main request) | 15 | 23,698 | 15,139 | Present (global, project, bundled, plugin) | Fired |
| Lean `h-agent run agy` (headless) | 2 (`run_command`, `manage_task`) | 2,852 | 179 | Excluded (0 markers) | Fired |
| Lean `h-agent agy -i` (interactive PTY, main request) | 2 (`run_command`, `manage_task`) | 2,852 | 179 | Excluded (0 markers) | Fired |

Native `--agent <name>` overrides bypass `h-lean` generation and run the
selected custom agent intact. Interactive PTY also emits an auxiliary
zero-tool title request (`gemini-3.1-flash-lite`) before the main request.

## Known limits (`agy 1.5.32`)

- `agy` automatically pairs `manage_task` with `run_command` even when only
  `run_command` is listed in `h-lean.md`.
- `excludeDefaultComponents: true` is required on `agy 1.5.32` to keep global,
  project, bundled, and plugin skills/rules out of the model request. As a
  trade-off in `agy 1.5.32`, it also omits automatic workspace `AGENTS.md` /
  `GEMINI.md` rule injection (verified even when `rules: [//AGENTS.md, //GEMINI.md]`
  is listed in frontmatter). Setting `excludeDefaultComponents: false` restores
  `AGENTS.md` / `GEMINI.md` while keeping tools at 2 (`run_command`,
  `manage_task`) and subagents off, but re-exposes discovered skills and plugin
  rules (`systemInstruction` grows from 179 to 8,158 bytes). Callers that need
  automatic `AGENTS.md` / `GEMINI.md` loading can pass `--agent` explicitly or
  use a wider profile.
- `agy` persists registrations in `~/.gemini/config/mcp_config.json`.
  A saved entry can still be called with `AGENT_MCP=0` or after
  `h-agent mcp remove NAME`. Check `h-agent agy mcp list` and use
  `h-agent agy mcp remove NAME` to remove the saved copy.
- `agy` reports `model` in `init` only when overridden via `--model`; when
  absent, `adapter.result` omits `model` rather than guessing.
- `agy` `step_update` tool events identify calls by `step_index` rather than a
  dedicated `call_id`; the adapter derives a stable `step-<step_index>` `call_id`
  when no explicit `call_id` is present.
