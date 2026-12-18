# Codex adapter

For a lean session, source `h-app/h-agent-lean-codex.sh` and call
`ha_lean_codex "$@"` with the native arguments after assembling shared
launch flags. Skip the helper for full sessions. It appends per-process
`-c` settings to `flags` and leaves installer preferences, capture hooks,
permissions, model, effort and MCP registrations alone. Explicit native
`-c`, `--config`, `--enable`, `--disable` and `--search` options before
`--` take precedence. An inline table reserves the entire named subtree.

The defaults turn off both subagent switches (`multi_agent` and
`multi_agent_v2`), apps, plugins, memories, image tools,
goals, sleep, tool suggestions, web search, planning and user input tools.
They also disable bundled and cloud skills, host skill discovery, skill
search and automatic skill instructions. Codex 0.166.0 marks
`skip_host_skill_discovery` under development and emits a warning. Other
versions may ignore or reject settings. Project instructions and files
remain accessible under the user's normal permissions.

## Registry MCP selection

The launcher supplies the selected registry names as a JSON array to
`ha_mcp_codex "$names" "$@"` before injecting registry entries. The helper
runs `codex mcp list --json` once. It appends per-process exclusions to
`mcp_codex_flags` for every native name, including disabled entries. An
empty selection therefore excludes native entries even after a registry
server is removed. A native name matching a selected registry name stops
the launch because Codex can merge settings from both definitions.
Unreadable inventory, duplicate names and names outside ASCII letters,
digits, underscores and hyphens also stop the launch. An empty native
inventory (`[]`) needs no jq.

When permitted by the launcher, native `-p`/`--profile` and `-C`/`--cd`
select the inventory profile and working directory. Codex 0.166.0 accepts
`-C` on `mcp list` but ignores it, so discovery changes directory in a
subshell. Empty or repeated context options and `--worktree` are refused
because the launch directory or profile is ambiguous. Explicit h-agent
profile server lists retain the launcher's stricter override checks.

Codex 0.166.0 has no documented offline switch for this command. Listing
servers alone contacted an HTTP MCP endpoint and probed OAuth metadata.
Discovery sets both cases of HTTP, HTTPS and ALL proxy variables to an
unreachable loopback port and clears both cases of NO_PROXY. The launched
client retains its original environment. This depends on Codex honoring
proxy settings. It is not a network sandbox. Disabled stdio and HTTP
entries also get inert transports so plugin-only names remain valid when
the plugin is absent or `exec --ignore-user-config` omits a config layer.
The helper writes no configuration files.

Run `h-app/test/codex-mcp-test` for the offline Bash and jq regression
checks. A separate Codex 0.166.0 loopback check used disposable homes, a
trusted project, a native profile and a local plugin. All four stdio
markers started in unfiltered PTY and exec controls. None started with an
empty selection. In exec, injecting one selected registry entry started
only its marker. Native HTTP and HTTPS listeners observed discovery traffic
in the control and no connections with filtering. User, profile and project
TOML files remained byte-identical in the filtered HTTP check. This covers
the inventory at launch time. Later changes to configuration or interactive
session context were outside the check.

## One turn

`h_agent.codex.command(prompt)` supplies
`exec --json --ephemeral -c allow_login_shell=false -` and the original
stdin text. For `h-agent run codex` and Codex jobs in `h-agent serve`,
shell tools use a non-login shell so login profiles cannot replace the
inherited `PATH`. Put required tools on the caller's or service's `PATH`
before launch. Codex rejects explicit `login=true` tool requests in this
mode. Direct `h-agent codex` and `h-agent codex exec` keep native behavior.

Use a fresh Adapter for each invocation. Pass
decoded JSONL objects to `feed` and publish its returned progress records.
The last completed agent message supplies the answer on `turn.completed`.
Tool events expose only the tool category and item ID. An error item can
be a warning, while a top-level error or `turn.failed` fails the turn.
Drain the stream even after an error so a subsequent failure record can
supply usage. A completion without an agent message fails validation.

The runner owns decoding, process exit checks, cancellation, missing
terminal detection and lifecycle events. Codex 0.166.0 did not report
the model or a distinct cancellation event in the tested streams.
Cancellation spellings and incomplete usage are defensive test cases.
The fixtures combine sanitized 0.166.0 event shapes with synthetic
edge cases, including usage on failure.

## Verification

Run `PYTHONPATH=h-app python3 -m unittest discover -s h-app/test -p test_codex.py`.
The tests need Bash and Python 3.10+ and use no vendor account.

A manual loopback check used Codex 0.166.0 in an isolated Git repository
with temporary HOME and CODEX_HOME, a local Responses API stub, native
effort defaults, `exec --ephemeral --strict-config --json -` and stdin
`Say OK.`. The table shows one first request per configuration without
MCP. Sizes use compact UTF-8 JSON for the tools array.

| Model argument | Native tools / bytes | Lean tools / bytes | Lean names |
| --- | ---: | ---: | --- |
| gpt-5.5 | 10 / 9,192 | 3 / 3,198 | exec_command, write_stdin, apply_patch |
| gpt-5.4 | 9 / 17,271 | 2 / 2,351 | exec_command, write_stdin |

Codex used fallback model metadata for gpt-5.4. Distinct descriptions in
`$CODEX_HOME/skills/demo/SKILL.md` and `.agents/skills/project/SKILL.md`
appeared in native requests. Disabling bundled skills alone still exposed
local skills. Neither marker appeared in either lean request. The warning
item preceded a successful turn. A separate HTTP 400 produced a top-level
error, a failed turn and exit code 1.

With a local stdio MCP server, gpt-5.5 retained tool search and gpt-5.4
exposed the server namespace. On the latter, a scripted function call to
a tool with `readOnlyHint=true` returned a fresh marker, which the stub
echoed exactly. Without the hint, the same call required approval.

### Interactive and headless checks on 0.166.0

A separate loopback comparison used fresh homes and trusted Git repositories
for each launch. A custom Responses provider read a dummy key from its
configured environment variable. The stub checked the bearer header and
returned a scripted answer. Capture and h-agent MCP injection were off.
The checks inspected the first main prompt request, excluding title requests.

With the full profile, both `h-agent codex` in a PTY and `h-agent codex exec`
sent distinct skill descriptions from `$CODEX_HOME/skills`, the project's
`.agents/skills` and a skill installed via a local Codex plugin marketplace.
User and project roles in `$CODEX_HOME/agents` and `.codex/agents` appeared
in `multi_agent_v1` with gpt-5.4 and in `collaboration` with gpt-5.5 and
`features.multi_agent_v2=true`. Disabling only `multi_agent` left the latter
tool and both role descriptions visible in both modes.

Lean omitted all five markers and both agent tools. The gpt-5.5 v2 case
also passed through `h-agent run codex` with full and lean profiles.
In both PTY and exec, `--enable multi_agent_v2` restored the role descriptions.
`--disable skip_host_skill_discovery -c skills.include_instructions=true`
restored user and project skills. Adding `--enable plugins` restored the
plugin skill too.

The lean PTY retained native MCP resource tools and either `tool_search`
(gpt-5.5) or `mcp__codex_worktrees` (gpt-5.4). These observations concern
request contents only. They do not establish filesystem isolation, plugin
execution behavior, hosted authentication, task quality or token savings.
