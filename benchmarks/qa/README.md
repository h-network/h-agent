# Independent live QA (real vLLM inference)

Branch base `a88f9e3`. Synthetic cases only, fresh homes, MCP and capture off, no credentials.
Endpoints are labelled by size only. Rows come from `benchmarks/run.py` with
`--cases control long linux-service junos-export --vendors claude codex --reps 1`;
the model label is replaced with `8B`. No prompts, responses or addresses are stored.
Claude Code 2.1.311, codex-cli 0.166.0. Grok was not installed here and was not run.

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

6 of 8 passed. All tool counts were confirmed by the meter. Cached counts reconciled against
server counters on every row; they are server-wide deltas, so they include prefix-cache state
left by earlier trials (order effects). One rep per cell: these are single observations, not rates.

Direct recall (`qa/direct_recall.py`, no meter or proxy, Claude then Codex sharing one home and
one `--session`, no tools): passed. Claude acknowledged a random marker (1259 in / 3 out, 0 tools);
Codex, one history turn included, returned exactly the marker (4529 in / 15 out, 0 tools).

Caveats: `environment()` sends proxy variables to a dead port and exempts only localhost, so a
direct run must add the endpoint host to `NO_PROXY` (the script does); without it the first
attempt hung until killed. Claude is run with `AGENT_CLAUDE_TOOLS=none`
and a 1024 output cap in the direct check only.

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

7 of 8 passed. The Claude `long` row is counted as a failure because the task required running
`ls -l` once; the model wrote the right filename without using the tool (it is guessable from the
prompt's naming pattern), so the measurement of tool-output cost is missing for that cell.
Direct recall passed with the same procedure: Claude 1503 in / 24 out, 0 tools; Codex 4674 in /
18 out, 0 tools, one history turn included, exact marker returned.

Files: `8b-run.jsonl`, `8b-recall.jsonl`, `35b-run.jsonl`, `35b-recall.jsonl`.
