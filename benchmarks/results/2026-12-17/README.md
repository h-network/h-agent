# Local inference costs on 17 December 2026

**For a known read-only command, run it once and send the relevant output in the initial prompt.** For example, on 35B with Claude Code, supplying the same ten-file listing reduced the median turn from 6,425 to 3,292 tokens. This saved 49% and returned the same filename in all three trials. If only names are needed, `ls -1` reduces the listing itself by another 235 tokens.

## What one shell command costs

The two tokenizers both counted `ls -l` as **3 tokens** and `ls -l ` with a trailing space as **4**. Running a command in an ordinary shell consumes no model tokens. The model sees instructions, tool schemas, the tool exchange and the returned text when a CLI acts on its behalf.

| Directory | Long listing | Names only |
| --- | ---: | ---: |
| Empty | 4 | 0 |
| 1 generated file | 34 | 7 |
| 10 generated files | 305 | 70 |
| 100 generated files | 3,006 | 700 |
| h-agent root at `afec06a` | 262 | 27 |

These are separate tokenizations of raw stdout with the final newline. Real CLI serialization changes the count. The generated files were named `report-001.txt` through `report-100.txt` with fixed sizes, modes and timestamps. The Git archive has different names and sizes. The [8B](outputs-8b.jsonl) and [35B](outputs-35b.jsonl) records include the exact commands and byte counts.

Each row below is the median of three verified `ls -l` executions against ten files. The first column of figures is a no-tool control with the same final answer supplied in the prompt. The increase includes the difference in instructions and any extra reasoning. The cache-adjusted column subtracts matched prefix hits. GPU time also depends on the hardware and the balance between input and generation.

| Model | CLI | Control | Total | Increase | Uncached input + generated | Correct filename |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 8B | Claude Code | 2,664 | 5,726 | 3,062 | 2,574 | 3/3 |
| 8B | Codex | 4,487 | 9,412 | 4,925 | 548 | 3/3 |
| 8B | Grok Build | 2,340 | 4,813 | 2,473 | 1,131 | 3/3 |
| 35B | Claude Code | 2,959 | 6,425 | 3,466 | 4,313 | 3/3 |
| 35B | Codex | 4,656 | 9,835 | 5,179 | 1,387 | 3/3 |
| 35B | Grok Build | 2,547 | 5,172 | 2,625 | 3,060 | 2/3 |

In the median 35B Claude trial the first request used 2,951 input tokens and generated 87. The follow-up used 3,353 input tokens and generated 34. Together they used 6,425 tokens, including 2,112 cached input tokens. A 305-token listing caused a second request that carried earlier context along with the tool output. These totals count traffic across requests. They do not measure unique context retained by h-agent.

Grok's median 35B run illustrates a reporting difference. The CLI reported 4,659 tokens. A third, auxiliary request used 365 input and 150 output tokens, bringing server usage to **5,172**. The meter drains these requests even if the client disconnects. Their full cost may exceed the cost of a direct run that cancels them. The original CLI counters are preserved.

## Other useful patterns

| Question | Larger output, 8B / 35B tokens | Targeted output, 8B / 35B tokens |
| --- | --- | --- |
| Which functions exist in `runner.py`? | `cat` 1,805 / 1,952 | `grep -n ^def` 90 / 98 |
| What failed first in the service log? | Full journal 766 / 783 | First fatal line 49 / 50 |
| How large was the middleware change? | `git diff --stat` 1,078 / 1,128 | `git diff --shortstat` 22 / 23 |

Use the targeted command when it answers the question. The fatal line alone cannot establish the final systemd failure result, and a diff summary cannot establish correctness.

## Quality and context

**For a mixed workload, I would pilot Codex on 35B with the evidence supplied up front.** This combination produced at least one exact answer on each workload and used the fewest uncached input plus generated tokens per pass on 35B. Claude Code was the strongest operations client with all 12 Linux and Junos attempts correct when supplied with evidence. Grok Build had the lowest total token count per pass. None of the combinations was reliable enough to approve code or change routers without review.

| 35B, evidence supplied | Exact answers | Linux + Junos | Three-bug review | Clean review | Total tokens per pass | Uncached input + generated per pass |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Claude Code | 14/18 | 12/12 | 0/3 | 2/3 | 11,183 | 9,221 |
| Codex | 13/18 | 10/12 | 2/3 | 1/3 | 9,014 | 3,166 |
| Grok Build | 11/18 | 10/12 | 1/3 | 0/3 | 7,938 | 7,938 |

With a required shell call, the 35B results were 10/18 for Claude, 10/18 for Codex and 9/18 for Grok. All nine Junos change attempts were blocked by the exact-command check. With the evidence supplied, eight of those nine attempts passed. That gap measures the effect of getting the evidence into the model. It does not show that the model lacked the routing knowledge.

On 8B, the three clients together passed 10/54 shell tasks and 18/54 inline tasks. No 8B attempt returned all three review findings with exact line numbers. Some answers had invalid JSON or no verified tool call. A failed clean review may indicate a formatting or execution failure. Only parseable, verified findings count as demonstrated false positives.

The 2,048-token limit was consequential. On 35B, one failed Claude review used 25,352 tokens across five model requests, with four requests reaching the ceiling. The tests used each CLI's own reasoning defaults. A larger output budget or a different reasoning configuration could change the ranking. The two methods ran in separate batches and the prefix cache was shared. There was no wall-clock speed guarantee from inlining.

**History used much less context than a new tool round trip in these examples.** On 35B with Codex, keeping three of six short exchanges reduced median input from 4,935 to 4,805 tokens. The named session with its default three used 4,803. At three, the earlier work order was unavailable and the recent lab identifier remained. A full history was needed to answer both parts. Of 45 exact recall checks per endpoint, 8B passed 45 and 35B passed 38. The latter failures included six malformed Grok answers and a failed Claude turn. They do not establish that the stored data was lost.

Independent QA passed 6/8 on 8B and 7/8 on 35B. Its 35B Claude trial gave the expected filename without calling the tool and was excluded as an execution measurement. A separate direct session check on both servers confirmed that Codex recalled the random identifier saved by Claude with no model tool calls.

## Evidence and scope

The [complete tables](tables.md) break down outcomes, cache hits, elapsed time, first model delta, repeat requests, output limits, tool starts, and context recall. There are 198 records for [8B](runs-8b.jsonl) and 198 for [35B](runs-35b.jsonl). Each set includes 54 tasks requiring a command, 54 matched tasks with inline evidence, 45 history checks, 27 control and shell runs, and 18 inline listing runs. The 58 raw tokenizer probes and [independent QA checks](../../qa/README.md) are separate. No office conversations or real router configurations were used.

The launcher was h-agent `afec06a`. The main measurement harness was `97e2e4f`. The paired inline comparison and history extension are in `a88f9e3`. Later checks tightened handling of malformed traffic and tool evidence. The report validates the recorded successes against the new evidence requirement. The stored JSON Lines contain counters and verdicts with generic model labels. Prompts can be reconstructed from the fixtures. Raw answers, credentials, private paths and endpoint addresses are omitted.

| Component | Version or setting |
| --- | --- |
| Claude Code | 2.1.311, Messages |
| Codex | 0.166.0, Responses |
| Grok Build | 1.0.112, Chat Completions |
| Qwen3-VL-8B-Instruct | vLLM 0.32.0, 16,384-token context |
| Qwen4-35B-A3B local build | vLLM 0.1.dev26393+gf247de72b, 1,048,576-token context |
| Generation | CLI-native effort and sampling, maximum 2,048 output tokens per request |

The agy Gemini-format probe returned HTTP 404 on these servers and was excluded. Each CLI uses its own API and vendor instructions. Measurements reflect those combinations. Prefix caches were left intact. The small number of repeated tasks and differences between protocol adapters limit generalization. See the [method and rerun commands](../../README.md).

Regenerate the tables from the saved evidence with `python3 benchmarks/report.py benchmarks/results/2026-12-17/runs-*.jsonl` from the repository root.
