# Local CLI benchmark results

Compare each CLI on the same endpoint and workload. The dated reports preserve
the measured CLI versions, request costs, success counts and raw usage counters.
See the [method](../README.md) and [refresh instructions](../refresh.md).

[Historical versus lean defaults](../historical/README.md) compares launcher revisions on the same tasks.

<!-- latest -->
## Latest comparison • [2026-12-17](2026-12-17/tables.md)

Shell tasks require the CLI to read the evidence. Inline tasks supply it in the prompt. Tokens per pass include failed attempts. The listing column is the median total for a verified ten-file `ls -l` turn. Compare CLIs within one model.

| Model | CLI | `ls -l` tokens | Shell pass | Shell tokens/pass | Inline pass | Inline tokens/pass |
| --- | --- | --- | --- | --- | --- | --- |
| Qwen3-VL-8B-Instruct | claude | 5,726 | 3/18 | 37,809 | 4/18 | 15,554 |
| Qwen3-VL-8B-Instruct | codex | 9,412 | 4/18 | 44,292 | 5/18 | 19,287 |
| Qwen3-VL-8B-Instruct | grok | 4,813 | 3/18 | 25,563 | 9/18 | 8,151 |
| Qwen4-35B-A3B (local build) | claude | 6,425 | 10/18 | 18,363 | 14/18 | 11,183 |
| Qwen4-35B-A3B (local build) | codex | 9,835 | 10/18 | 18,548 | 13/18 | 9,014 |
| Qwen4-35B-A3B (local build) | grok | 5,172 | 9/18 | 11,622 | 11/18 | 7,938 |
<!-- /latest -->

## Archive

- [2026-12-17](2026-12-17/README.md) · 8B and 35B vLLM, 396 trials and 58 listing measurements
