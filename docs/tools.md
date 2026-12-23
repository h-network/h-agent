# MCP and command logs

[Home](../README.md) · [MCP servers](#mcp-servers) · [Cloud connectors](#provider-managed-connectors) · [Command capture](#command-capture)

## MCP servers

Use `h-agent mcp add` to register a local stdio command or an HTTP endpoint.
Use HTTPS when sending a bearer token. The registry requires `jq` and defaults to
`~/.config/h-agent/mcp.json`. Set `AGENT_MCP_FILE` to use another file.

```sh
h-agent mcp add localdocs -- python3 /opt/tools/docs_server.py
h-agent mcp add publicdocs --url https://docs.example.org/mcp
h-agent mcp add issues --url https://issues.example.org/mcp --token-env ISSUES_TOKEN
h-agent mcp add wiki --url https://wiki.example.org/mcp --token-file "$HOME/.config/wiki/token"
h-agent mcp list
```

For bearer authentication, choose either a token file or the name of an
exported variable. For example, `--token-env ISSUES_TOKEN` stores the
variable name. The process launching h-agent must have `ISSUES_TOKEN` in
its environment. h-agent reads it at launch and skips the entry if the
token is missing or empty. Stdio `--env KEY=VALUE` entries are stored
literally, so keep secrets out of them.

Claude and Codex receive registry entries per launch. Grok saves missing
entries in its user configuration and stores a reference to the bearer
variable. It keeps existing same-name entries and warns on conflicts.
To replace or remove one, update the registry and remove the native
entry in the same Grok account.

```sh
h-agent mcp remove wiki
h-agent grok mcp remove --scope user wiki
```

Use `h-agent mcp remove -- NAME` for a server named `-h` or `--help`.

### Provider-managed connectors

Interactive launches and `h-agent run` (including `serve` turns) ask the CLI
to disable provider-managed connectors by default. To use native discovery,
set `"cloud_mcp": true` in a [launch profile](profiles.md#launch-profiles). This
doesn't force connectors on. Direct native management commands skip the
profile. agy keeps its own MCP configuration and ignores the registry.

| CLI | Default request | Explicit launch override |
| --- | --- | --- |
| Claude | `ENABLE_CLAUDEAI_MCP_SERVERS=false` | An existing value of that variable wins |
| Codex | `-c features.apps=false` | A native `features.apps` override, `--enable apps` or `--disable apps` wins |
| Grok | `GROK_MANAGED_MCPS_ENABLED=false` and `GROK_MANAGED_MCP_GATEWAY_TOOLS_ENABLED=false` | Each existing variable wins independently |

These preferences leave explicitly registered stdio and HTTPS servers
available. `AGENT_MCP=0` independently skips h-agent registry loading and
token resolution. Neither control removes existing registrations, filters
project or plugin servers, blocks network access or guarantees isolation.

## Command capture

When the hooks are configured, h-agent logs session boundaries and shell
commands to a local JSON Lines file. Capture is enabled by default for
supported launches. Use `AGENT_CAPTURE=0` to disable launcher wiring.

- **Claude** — inline per launch via `--settings` (merged with your settings).
- **Codex** gets inline hooks via a `-c` TOML override. Capture adds
  `--dangerously-bypass-hook-trust` for **all enabled hooks**, even with
  `AGENT_SKIP_PERMISSIONS=0`. Use `AGENT_CAPTURE=0` to omit that bypass.
- **agy** uses native configuration. h-agent installs no global hook and
  skips automatic MCP registration. A previously installed hook in
  `~/.gemini/config/hooks.json` may still capture direct agy runs.
- **Grok** uses `$GROK_HOME/hooks/h-agent-capture.json`. The installer
  creates it only in the private default. Other roots need their own hook.
  It runs the capture script when h-agent supplies its path.

One capture script serves all four. It converts each CLI's payload into a
record with the event, tool name, command, tool-use and session IDs, and
working directory. If a hook provides `transcript_path`, the local log
also keeps that absolute JSONL path (up to 4096 characters). Capture never
opens that path. Treat hook metadata as untrusted input.
The hook omits prompt and tool output fields. The default log is
`~/.local/state/h-agent/commands.jsonl`. Set `AGENT_CAPTURE_FILE` to choose
a different path. New files use mode `0600`. Check permissions separately
for an existing file. For agy, the hook sends its control response before
writing the log.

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
