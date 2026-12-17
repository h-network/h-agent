# Independent live QA (real vLLM inference)

Branch base `a88f9e3`. Synthetic cases only, fresh homes, MCP and capture off, no credentials.
Endpoints are labelled by size only. Rows come from `benchmarks/run.py` with
`--cases control long linux-service junos-export --vendors claude codex --reps 1`;
the model labels are replaced with `8B` and `35B`. No prompts, responses or addresses are stored.
The independent host had Claude Code 2.1.311 and codex-cli 0.166.0. Only the main suite included Grok.

## 8B (16K context window)

| case | vendor | result | tools | input / output tokens | cached | requests |
|---|---|---|---|---|---|---|
| control | claude | pass | 0 | 2661 / 7 | 464 | 1 |
| control | codex | pass | 0 | 4482 / 7 | 4352 | 1 |
| long (`ls -l`) | claude | pass | 1 | 5701 / 29 | 3152 | 2 |
| long (`ls -l`) | codex | pass | 1 | 9394 / 29 | 8880 | 2 |
| linux-service | claude | wrong `final_result` | 1 | 6546 / 120 | 3248 | 2 |
| linux-service | codex | `run.failed` (`vendor_error`), meter blocked a request | 0 | 9365 / 93 | 9024 | 2 |
| junos-export | claude | pass | 1 | 6282 / 99 | 3248 | 2 |
| junos-export | codex | pass | 1 | 10098 / 73 | 9008 | 2 |

Six of eight passed. The meter confirmed the tool counts. Cache deltas reconciled against
server counters for every row and reflect cache state left by earlier trials. Each cell represents one run.

Claude recorded a random marker in a named session using 1,259 input and 3 output tokens.
Codex included one exchange and recalled it exactly using 4,529 input and 15 output tokens.
Both clients used zero tools. The first attempt timed out because the direct client inherited
the proxy settings used by the local meter. Adding the endpoint host to `NO_PROXY` fixed it.

## 35B (1M context)

| case | vendor | result | tools | input / output tokens | cached | requests |
|---|---|---|---|---|---|---|
| control | claude | pass | 0 | 2929 / 34 | 0 | 1 |
| control | codex | pass | 0 | 4631 / 8 | 4224 | 1 |
| long (`ls -l`) | claude | answer matched but **unverified**: no tool call was made | 0 | 2953 / 8 | 0 | 1 |
| long (`ls -l`) | codex | pass | 1 | 9910 / 266 | 8448 | 2 |
| linux-service | claude | pass | 1 | 7170 / 644 | 2112 | 2 |
| linux-service | codex | pass | 1 | 10777 / 413 | 8448 | 2 |
| junos-export | claude | pass | 1 | 6927 / 353 | 2112 | 2 |
| junos-export | codex | pass | 1 | 10460 / 231 | 8448 | 2 |

Seven of eight passed. Claude returned the correct filename without calling the shell, so the
trial failed verification. Claude recorded a random marker using 1,503 input and 24 output
tokens. With one history exchange, Codex returned it exactly using 4,674 input and 18 output
tokens. Both clients used zero tools.

## Repeating the independent check

Run these commands from the repository root on the same isolated host used for the other
[benchmark checks](../README.md). The direct test shares one temporary home between Claude
and Codex. It connects without the measurement relay, disables Claude tools and caps Claude
at 1,024 output tokens. It verifies the number of tool calls from the native events.

```sh
python3 benchmarks/run.py "$VLLM_ROOT" --cases control long linux-service junos-export --vendors claude codex --reps 1
python3 benchmarks/qa/direct_recall.py "$VLLM_ROOT"
```

The saved records include [8B runs](8b-run.jsonl), [8B recall](8b-recall.jsonl),
[35B runs](35b-run.jsonl) and [35B recall](35b-recall.jsonl).
