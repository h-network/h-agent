# Verification for issue 3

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
and smaller schemas. Actual billed tokens, model quality, interactive tool
sets and the number of shell calls needed for real editing tasks remain
unmeasured.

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

| CLI | What worked | After skipping injection or removing the registry entry |
| --- | --- | --- |
| Claude | `mcp__test__read_marker` alongside Bash | No connection |
| Codex | The `gpt-5.4` fallback metadata exposed the server namespace. `gpt-5.5` exposed tool search. | No connection in the isolated test home |
| agy | `h-lean` kept the shell and task tools. agy added its three MCP bridge tools. | The saved native server remained callable |
| Grok | `search_tool` found the tool and `use_tool` called it | Grok still connected to the saved server. The headless tool filter hid both discovery tools. |

Check native settings before deploying. Remove an obsolete registration
from h-agent and any saved copies you intend to remove.

```sh
h-agent mcp remove NAME
h-agent agy mcp list
h-agent agy mcp remove NAME
h-agent grok mcp list
h-agent grok mcp remove --scope user NAME
```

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
