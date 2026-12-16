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

We also submitted two requests to the HTTP service with the same scope
and chat. Between the requests we restarted the service and changed the
workspace and Claude home. The model recalled a fresh random codeword
exactly, with tools disabled. After reconnecting to both event streams,
the session store contained exactly the original four messages.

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
- The [Redis integration test](middleware.md#test-against-disposable-redis)
  used Redis 8.0.2 with JSON and Search, h-sessions from `d4dba0f` and
  fake vendor executables. All 12 cross-vendor handoffs and four
  same-vendor controls recalled the correct marker after a process restart.
  History contained exactly two user and two assistant messages per chat
  after replay. The suite also checked tenant and chat separation,
  concurrent services, queued and running cancellation, a lost commit reply,
  duplicate writes and lost lease ownership.
- The optional [vLLM smoke test](clean-container.md#optional-vllm-check)
  also passed against a local Anthropic protocol stub with Claude Code
  sending the selected model ID and zero tools.
