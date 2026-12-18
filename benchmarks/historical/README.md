# What changed with lean defaults?

On 18 December 2026 we ran the same three tasks against two Bash launchers
on each of two local vLLM servers. Each CLI tried each task three times per
launcher. The 144 measured runs include wrong answers and failed attempts.

[Results by CLI and task](tables.md) · [8B runs](8b.jsonl) · [35B runs](35b.jsonl)

## What we observed

Across Claude Code, Codex and Grok Build, lean used fewer tokens in **53 of
54 pairs**. Each pair compares one CLI on one task, model and repetition.
These three CLIs connect directly to local inference. Their 108 runs
make up the table below. The other 36 runs used a translator for agy.

| Model | Earlier tokens | Lean tokens | Earlier passes | Lean passes |
| --- | ---: | ---: | ---: | ---: |
| 35B | 542,775 | 231,858 | 21/27 | 21/27 |
| 8B | 601,337 | 188,640 | 9/27 | 8/27 |

On 8B, the two launchers agreed on 26 of 27 pass/fail outcomes. Only the
third Codex attempt on the Junos task changed from a pass to a failure.
On 35B, both launchers passed all 18 Linux and Junos attempts. Two code
review attempts changed from fail to pass and two changed from pass to fail.
With just three attempts per CLI, task and model, a one-pass gain or loss
is inconclusive.

The meter blocked three lean Codex runs on 8B. A cheaper attempt can still
produce no answer. All 8B passes came from the Junos task.
The meter recorded **zero identical POST repeats** across all 144 runs.
The clients did sometimes issue extra model requests with changed bodies.

## Separate agy experiment

The [test gateway](../agy_lab.md) translated agy's Gemini requests to
Chat Completions. We excluded these runs from the headline and table above.
On 35B, agy passed 5/9 attempts with the earlier launcher and 6/9 with lean.
On 8B, it passed 3/9 with each. The same small-sample caveat applies here.

The [88% reduction in tool definition bytes](../../docs/verification.md#native-request-sizes)
comes from a separate scripted request. For measured input and output
tokens, see the agy rows in the [live results](tables.md).

## How to read the results

- **Completed** means one successful terminal event and a zero exit status.
- **Tool verified** means the meter accepted exactly one prescribed command,
  the CLI reported one tool start and a later successful model request
  contained evidence from its output. A later failure can still have verified
  evidence. The meter blocks unexpected or repeated tool calls.
- **Passed** requires completion, verified evidence and a strictly correct
  JSON answer. Field names, types and values must match. Array order is free.
  A correct guess without the command fails.
- **Tokens** sum the final input and output counters of every metered HTTP 200
  response, including auxiliary calls and failed attempts. Cached input and
  reasoning are already included. We did not add them a second time.
  Tool definition bytes measure the compact JSON sent to the server.
  They are not token estimates.
- **Retries** are not exposed consistently by the CLIs. The harness never
  retried a failed task. A repeat is a second or later identical decompressed
  POST body within a run, before the meter clamps the output limit. We report
  both repeats and the number of affected runs. Changed bodies, background
  calls and ordinary tool follow-ups cannot be classified as retries from
  these records. The meter records at most six requests and stops on a blocked
  call. A zero repeat count does not prove that the CLI never retried.
- **Raw counters** appear separately in each row. `usage` is the CLI's own
  result, `requests[].usage` comes from the model server, and `totals`
  drives the tables. The CLI may omit background work. Grok also sent
  auxiliary requests that returned HTTP 404. These stay in the logs without
  inferred token counts. A missing cache measurement means the server-wide
  counters did not reconcile or were unavailable.

## What was held constant

The historical [9200a58](https://github.com/h-network/h-agent/commit/9200a585f25b79c5ed52e2b387736d86c523a09f)
predates `h-agent run`. The harness extracts both original Bash trees from
Git and pairs each with the Python entry point and adapters from
[b1feec4](https://github.com/h-network/h-agent/commit/b1feec42dcea601473ad22322a54ba75ae382031).
This isolates launcher policy with current CLI binaries. It does not recreate
an old end-to-end installation or compare with a named full profile.

Each pair used a fresh home and Git workspace per attempt, the same prompt,
one read-only `cat` command and a 2,048-token ceiling per model request.
The worker timeout was 75 seconds. CLI order rotated by task and repetition.
Within each pair, the first launcher alternated. We left effort at each
CLI's native default, disabled capture and MCP, and used unattended permissions
only inside the disposable workspaces. There was no tool override for Claude.

| Client | Model route | Setup for both launchers |
| --- | --- | --- |
| Claude Code 2.1.311 | Messages | Local provider environment |
| Codex 0.166.0 | Responses | Temporary native config with request and stream retry limits set to zero |
| Grok Build 1.0.112 | Chat Completions | Temporary native config and folder trust prompt disabled |
| agy 1.5.32 | Gemini translated to Chat Completions | [Loopback test gateway](../agy_lab.md) |

The two models were Qwen3-VL-8B-Instruct (16,384-token window) and a local
Qwen4-35B-A3B build (1,048,576-token window). Compare launchers **within**
each client and model. The API routes, tokenizers and defaults differ.
No sampling seed was forced and the shared prefix caches were left intact.
These are small, repeated observations on synthetic cases. The results
do not establish a general reliability ranking.

The product still rejects `AGENT_PROVIDER_URL` for agy. We repeated all
18 agy runs on 35B after correcting the gateway's reasoning-token split.
The 8B responses had no reasoning tokens to split. Smoke checks and
superseded calibration runs are excluded.

## Reproduce

Use the [disposable benchmark environment](../README.md#reproduce-the-measurements)
with a full Git clone, all four binaries, Python 3.10+, jq and tar.
Use one trusted HTTP vLLM server root per model. Keep the raw files private.
The report command creates a new directory and rejects incomplete, duplicated
or inconsistent measurements.

```sh
python3 benchmarks/compare.py "$SMALL_ROOT" > small.jsonl
python3 benchmarks/compare.py "$LARGE_ROOT" > large.jsonl
python3 benchmarks/compare_report.py small.jsonl large.jsonl new-results
```

The cases use a [Linux service](../cases/linux-service/case.json), a
[Junos export policy](../cases/junos-export/case.json) and a
[code review](../cases/review-bugs/case.json). Only the contents of each
`work/` directory are available to the CLI.
