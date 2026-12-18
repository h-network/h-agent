# Verification for issue 3

## Interactive and one-shot defaults

On 17 December 2026 we launched the four Linux clients in disposable homes
and workspaces. We inspected requests sent to loopback servers, including
interactive sessions driven through a pseudo-terminal. The servers supplied
scripted responses. These tests measure what each client sends and which
hooks run. Live task accuracy is a separate measurement.

| Client | Result in both modes | Important limit |
| --- | --- | --- |
| [Claude Code 2.1.311](claude-adapter.md) | Bash and a deferred-tool placeholder. User and project instructions survived. An installed plugin's startup hook stopped while the capture hook still ran. | Enterprise policy, built-in plugins and deliberate native overrides can still apply. |
| [Codex 0.166.0](codex-adapter.md) | Neither skill markers nor task delegation appeared, including with `multi_agent_v2` configured. | The TUI can add built-in resource and worktree tools. Tool names alone do not prove a server connection. |
| [agy 1.5.32](agy-adapter.md) | Two declarations in place of 15, with no global, project or plugin skill markers. The session hook still ran. | agy pairs `manage_task` with `run_command` and also omits automatic project instructions in its lean agent. |
| [Grok Build 1.0.112](grok-adapter.md) | One terminal tool, no user or project skill markers, project instructions retained. The earlier interactive launch offered 21 tools. | The plugin hook also ran with a shell-only definition until the inventory check blocked that launch. |

## Live comparison with the earlier launcher

The [December 18 comparison](../benchmarks/historical/README.md) pairs
`9200a58` with `b1feec4` on the same code review, Linux and Junos cases.
It reports measured input and output tokens, request repeats, verified tool
calls and exact answers for each client and model. The agy rows use a
benchmark-only translator. No translator ships with the launcher.

## Native request sizes

On 2026-12-16 we ran the four official Linux binaries against scripted model
endpoints on loopback. Each invocation used a temporary HOME, an empty
Git repository, test credentials, capture off, no MCP and the prompt
`Say OK.`. The endpoints returned a fixed text reply and synthetic usage.
The baseline was the native headless command through h-agent `9200a58`.
The candidate used `h-agent run <cli> --json`. Both requested high effort.
Grok's test model declared no effort levels and warned that it ignored high.

Each cell shows baseline → candidate. The first main request counts once.
The byte counts measure compact UTF-8 JSON. For agy the count is the number
of declarations inside the tool groups. The input column combines the
vendor's instruction and conversation fields. It excludes tool schemas.
Auxiliary title requests are excluded.

| CLI and version | Model argument or observed route | Tools | Tool bytes | Instruction and input bytes |
| --- | --- | ---: | ---: | ---: |
| Claude Code 2.1.311 | `claude-sonnet-5-5` | 7 → 2 | 11,446 → 3,936 | 18,685 → 18,685 |
| Codex 0.166.0 | `gpt-5.5` | 10 → 3 | 9,191 → 3,198 | 27,405 → 22,796 |
| agy 1.5.32 | `gemini-3.1-pro-preview` | 15 → 2 | 25,173 → 3,044 | 14,960 → 681 |
| Grok Build 1.0.112 | `localmock` | 25 → 1 | 38,254 → 918 | 8,031 → 7,789 |

All eight scripted turns completed on the first attempt. Claude included
`DeferredToolPlaceholder` alongside Bash. A separate forced HTTP 400 test
elicited a Claude retry without that placeholder, leaving six tools in the
baseline and one in the candidate. All four adapters produced failure
results for the forced error.

[Raw usage from the scripted replies](loopback-usage.json) records the
vendor terminal fields and one elapsed wall time per invocation. The mock
supplied fixed input and output counts. Grok's plain JSON baseline includes
aliases absent from its native streaming terminal. The adapter preserves
that difference. These single observations demonstrate protocol handling
and smaller schemas. These counts alone cannot determine token use, model quality or the
number of shell calls needed for a real editing task.

## Grok folder trust and provider discovery

On 2026-12-17 we checked Grok Build 1.0.112 in 13 interactive launches
using disposable homes. Two consecutive local launches and the standard
launcher reached the welcome screen without a directory prompt under the
default settings. With `AGENT_SKIP_PERMISSIONS=0`, Grok prompted unless
we explicitly set `GROK_FOLDER_TRUST=0`. Both an explicit `1` and an
explicitly empty value kept the prompt with permission skipping enabled.
The checks used a test workspace and made no persistent trust grants.

On both the 8B and 35B vLLM servers, `probeProvider` reported three of
four CLIs. Claude, Codex and Grok each returned a fresh marker in a
separate installed-launcher test with zero tool starts. The probe checks
API routes. It skips agy and does not test tool use.

## Local inference through the shared launcher

On 2026-12-17 we installed launcher `a28f72c` into a temporary prefix.
Claude Code 2.1.311, Codex 0.166.0 and Grok Build 1.0.112 used the same
URL and served model settings with their native protocols.

| Live check | vLLM 8B | vLLM 35B |
| --- | ---: | ---: |
| Installed `run` returned a fresh marker with zero tool starts | 3/3 | 3/3 |
| Authenticated `serve` jobs returned the marker and usage | 3/3 | 3/3 |
| Verified ten-file `ls -l` and three-exchange session recall | 6/6 | 6/6 |
| Direct Claude to Codex named-session recall | 1/1 | 1/1 |

h-agent rejected local agy jobs before vendor execution on both servers.
Independent QA reproduced the four Claude and Codex marker checks.

Grok Build sent two automatic session-title requests for `grok-4.6` to
the configured local server before the main request. These returned 404
on the single-model servers. Main requests used the selected model and
completed. Disabling title refresh did not suppress initial title generation
in 1.0.112. The benchmark lists the extra HTTP requests and counts any
successful auxiliary generation in the token totals.

Ollama 0.40.23 accepted all three routes. On the final installed check with
`qwen3:0.6b`, all three clients returned the exact marker. Earlier checks
included Claude marker mismatches on the 0.6B and 1.7B models and Codex
mismatches on 1.7B, despite completed requests. These short checks verify
connectivity and report exact-answer failures. They do not measure TUI
usability or predict task accuracy.

See the [live check commands](../benchmarks/README.md#check-a-live-endpoint)
and the separate [dated workload measurements](../benchmarks/results/README.md).

## Offline model check

Claude Code 2.1.311 sent `Reply with the single word: pong` to a local
Qwen3-VL-8B-Instruct model through vLLM's Anthropic-compatible endpoint.
Its context window was 16,384 tokens. The native 32,000-token output
request failed before inference with HTTP 400. We set
`CLAUDE_CODE_MAX_OUTPUT_TOKENS=1024` for the comparison, kept effort high,
disabled MCP and capture, left approvals with the vendor and used a
fresh home for each launch. Each configuration completed once, with
no retries, returning `pong`. All reported cache counters were zero.

| Claude built-ins | Input tokens | Output tokens | Duration |
| --- | ---: | ---: | ---: |
| Previous six-tool profile | 6,753 | 2 | 1,922 ms |
| Default Bash | 4,719 | 2 | 1,440 ms |
| No tools | 3,508 | 2 | 1,175 ms |

This prompt used 2,034 fewer input tokens with Bash than with six tools
(30.1%). The test measures one short exchange per setting. It does not
predict savings on coding tasks or other models. The [native usage
records](vllm-usage.json) preserve the provider's fields. A separate
streaming run with the new 4,096-token local output default completed
successfully. Hosted runs keep their previous output settings.

The earlier Redis-backed draft also passed a two-request HTTP check
across a process restart. See the [current file-based checks](#reproducible-checks)
below for the replacement implementation.

## A real tool round trip

A local stdio MCP server exposed one read-only tool. Each test created a
new random marker. The scripted endpoint requested the tool and returned
the marker only after seeing the tool result in a follow-up request.
All four servers observed `tools/call` and the final text matched exactly.

On 18 December 2026 we repeated the test with all four real CLIs, disposable
homes and Git projects. We observed each server's initialization separately
from its tool calls. The first 20 launches covered a clean start, registration,
disable and removal on all four clients, plus native-only controls for Claude
and Codex. Another 20 covered a second saved server alongside the registry.

| Selection with a separate native server present | CLI runs | Registry marker returned | Unselected native server started |
| --- | ---: | ---: | ---: |
| `mcp_servers: ["test"]` | 4 | 4 | 0 |
| Full toolset, ordinary registry | 4 | 4 | 0 |
| `mcp_servers: []` | 4 | 0 | 0 |
| `AGENT_MCP=0` | 4 | 0 | 0 |
| After removing the registry entry | 4 | 0 | 0 |

All 40 launches completed. Each selected server received exactly one
`tools/call`. No excluded server received an initialization. The saved
registrations remained unchanged. Claude and Codex can update unrelated
state in their configuration files, so we compared their server maps
separately. agy and Grok kept the original files byte-for-byte intact.

Codex discovery itself can probe HTTP services. Separate loopback checks
verified discovery-only proxy settings on 0.166.0. Grok tests covered
a user entry, project TOML and `.mcp.json`. agy refuses unfilterable
workspace registrations before startup. See [server selection and limits](accounts-and-profiles.md#select-mcp-servers).
These are startup and protocol checks using scripted model responses.

## Reproducible checks

- `make test` runs the shell suites, adapter and HTTP tests, followed by
  the [temporary installation checks](clean-container.md). CI also builds
  a non-root Debian container and runs the installation checks offline.
- The [local handoff test](../h-app/test/test_handoff.py) uses the real HTTP
  service with fake vendor executables. All 12 cross-vendor handoffs and four
  same-vendor controls recalled the correct marker after a process restart.
  History contained exactly two user and two assistant messages per chat
  after replay. The suite also checked scope and conversation separation,
  concurrent services, queued and running cancellation, and list/forget.
  [Storage tests](../h-app/test/test_sessions.py) cover interrupted and
  duplicate writes, including a simulated lost commit acknowledgement.
- In a separate live check, Claude Code used two offline vLLM endpoints
  serving Qwen3-VL-8B-Instruct and Qwen4-35B-A3B. Each recalled a fresh
  random codeword from a named session, from structured stdin and across
  a REST restart. Each process used a fresh vendor configuration directory
  and workspace. Zero recall suppressed the codeword while preserving the
  new exchange. These checks cover one vendor and short contexts.
- The optional [vLLM smoke test](clean-container.md#optional-vllm-check)
  also passed against a local Anthropic protocol stub with Claude Code
  sending the selected model ID and zero tools.

## Headless REST v1 and TypeScript SDK

On 17 December 2026 the [installed service](../api/v1/README.md) at
`3ee0c5b` ran Claude Code 2.1.311, Codex 0.166.0 and Grok Build 1.0.112
against both local vLLM servers. Each pair used a new home, workspace and
conversation. A fresh code appeared only in a test file. The
[benchmark meter](../benchmarks/meter.py) allowed one exact read command
and verified that its contents returned to the model. We removed the file,
restarted the service with the same home and asked a different CLI to
recall the code without tools.

| Endpoint | Verified tool calls | Exact first answers | Exact handoffs after restart |
| --- | ---: | ---: | ---: |
| 8B | 3/3 | 3/3 | 3/3 |
| 35B | 3/3 | 2/3 | 3/3 including the repeat described below |

Grok on 35B read the file and generated a different answer on its first
trial. We retained that miss in the first-answer column. A separate fresh
trial returned the exact code and supplied the Grok to Claude handoff.
The other handoffs were Claude to Codex and Codex to Grok. Every successful
follow-up used one prior exchange, started no tools and returned the exact
code. All 13 completed jobs reported usage, emitted a terminal event equal
to the status result and saved one exchange each. These are smoke checks.
The small sample does not establish a provider ranking. Local agy remains
unsupported.

The combined checkout at `1a101ec` passed the following local checks using
real Make, Python 3.12, Node.js 22.16.0 and Chromium 140. The HTTP and
browser suites used disposable vendor fixtures. No hosted account was used.

| Check | Result |
| --- | --- |
| `REST_V1_REQUIRED=1 python3 -B -m unittest discover -s h-app/test/rest-v1` | 22 legacy and 50 v1 passed, zero skipped |
| `python3 -B api/v1/test_contract.py` | 4 passed, including installed packets and example validation |
| `python3 -B -m unittest discover -s examples/web` | 19 passed |
| `cd sdk && npm ci && npm test` | 19 passed, including an offline packed consumer |
| `npm run test:browser` and `npm run test:installed` from `sdk/` | Authenticated streaming, browser outage, demo navigation, cancellation, history and restart passed |

The [CI workflow](../.github/workflows/ci.yml) runs these checks alongside
the CLI, benchmark and clean-container suites. Browser coverage is limited
to Chromium. Service restart intentionally discards live job records.

The follow-up at `9c305e2` added four SDK cases for progress extensions,
including cursor recovery without exposing unknown event payloads.
All 23 SDK tests and both Chromium commands passed with zero skips.
The remaining local checks passed with the same service code. `make test`
ran ten shell suites, 196 application tests, 85 benchmark tests and 43
temporary-install checks. All passed with zero skips. The 72 HTTP, 4
schema and 19 demo-host tests also passed. The browser test uses the
installed HTTP service and disposable CLIs for the actual demo page.
