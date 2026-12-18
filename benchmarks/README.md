# Local CLI benchmarks

Use the [latest comparison](results/README.md) to choose a CLI for your model and workload. The [December 2026 measurements](results/2026-12-17/README.md) include individual server counters and original CLI usage. [Publish a dated refresh](refresh.md) when changing the CLI versions, launcher, model or inference server. The comparison is maintained from real runs on operator-controlled endpoints.

The [paired launcher comparison](historical/README.md) asks a different question.
How much does the default toolset change token use and task accuracy for the
same CLI and model? It includes the three native local routes and a separate
agy experiment.

## Check a live endpoint

Set [the same URL and model](../README.md#local-inference-with-vllm-or-ollama) used for normal launches. Install the selected CLIs and Git, then run one of these commands from the repository root.

```sh
python3 benchmarks/local_smoke.py
python3 benchmarks/local_smoke.py --launcher "$(command -v h-agent)" --vendors claude codex
```

Use `--endpoint` for an HTTP(S) server root or a base ending in `/v1`. With `AGENT_PROVIDER_MODEL` unset, use `--model ID` or `--discover` on a server listing exactly one model. An optional `AGENT_PROVIDER_TOKEN` applies to discovery and inference. The smoke check works on vLLM and Ollama and needs no metrics route.

Each CLI gets a fresh home and Git directory. Capture and MCP are off. The check requests an exact random marker without tools and requires one successful terminal event, exit 0 and zero observed tool starts. A wrong marker fails even if the request reached the model. The JSON Lines output includes native usage and omits the endpoint, prompt and answer. Use a disposable environment. Only Claude has built-ins explicitly disabled.

## Reproduce the measurements

Run on a disposable Linux host with Python 3.10+, Git, GNU core utilities, a full clone of h-agent and the native CLIs on `PATH`. The benchmark keeps vendor credentials out of the child environment. It uses the launcher's unattended permission mode in temporary working directories. Use only a trusted, isolated vLLM server and these synthetic workloads. The local meter checks model tool calls before forwarding them. It is not a system sandbox.

Use the HTTP root of a single-model vLLM server you administer. The harness requires unauthenticated access on the local network to the relevant native API and `/v1/models`. `/metrics` is optional for cache attribution. `/tokenize` is needed for measuring text strings. The test makes no configuration changes to the server.

```sh
# Set VLLM_ROOT to your local server root, without /v1.
python3 benchmarks/listings.py "$VLLM_ROOT" > outputs.jsonl
python3 benchmarks/run.py "$VLLM_ROOT" > shell.jsonl
python3 benchmarks/run.py "$VLLM_ROOT" --cases history-0 history-1 history-3 history-6 session-3 > history.jsonl
python3 benchmarks/run.py "$VLLM_ROOT" --inline > inline.jsonl
python3 benchmarks/report.py shell.jsonl history.jsonl inline.jsonl > tables.md
```

Run those commands once per endpoint in separate output directories or choose distinct output filenames. Run one benchmark client per host at a time for comparable latency and cache data. The full sequence starts 198 fresh CLI processes per model. The six task fixtures are each attempted three times by each CLI in both modes. Order rotates across cases and repetitions. The report checks for gaps, duplicates, inconsistent usage, and missing tool evidence before computing totals.

For a short **live** smoke test with two installed CLIs, use the following command. Inspect each output row's `passed`, `status` and `grade`. A completed process can still give a wrong answer. The full matrix report deliberately rejects partial data.

```sh
python3 benchmarks/run.py "$VLLM_ROOT" --vendors claude codex --cases control long linux-service junos-export --reps 1
```

Run `python3 -m unittest discover -s benchmarks` for deterministic checks of the meter, scoring and context boundaries. Pair these checks with live runs when assessing vendor behavior. No live traffic is sent by the unit tests or the normal h-agent test suite.

## What is measured

- **Raw strings.** `listings.py` tokenizes the command and captured stdout separately without special tokens. It uses deterministic filenames and timestamps for 0, 1, 10 and 100 files, a fixed h-agent source snapshot, diff summaries and the synthetic service journal. Git reads the original trees by content ID. The sample commands keep the historical labels `9200a58` and `afec06a` so the tokenizer sees the same text after the Git attribution correction. Filenames, owner names, timestamps, output formatting and tokenizers affect results.
- **Whole turns.** A control asks for the literal filename. The other cases require exactly one `ls -l` or `ls -1` and ask for the last filename. The meter checks the tool command, the launcher must emit a tool start and the next inference must contain evidence from stdout. A CLI may already supply a Git status with filenames. An answer without the shell call cannot pass that test.
- **Task quality.** The same six review, Linux and Junos cases are evaluated with one prescribed read-only `cat` command and with its exact output supplied in the first prompt using `--inline`. Only `work/` is copied into the trial directory. Strict grading requires an exact JSON object, typed values and order-independent lists without extra items. Review findings need both the correct function and the new-file line number. An unparseable review receives no clean-review credit. Tool deviations, wrong formats and missing evidence matter for unattended use. This measures a constrained workflow, not open-ended investigation.
- **History.** Six fixed exchanges contain an older work-order identifier and a recent lab identifier. External JSON input is limited to 0, 1, 3 or 6 exchanges. A separately seeded named session uses h-agent's default three and must append the seventh exchange. The score checks exact identifiers and explicit `UNKNOWN` for omitted information. There are no vendor resume calls.
- **Accounting.** `usage` is the native terminal object. `requests` preserves server counters for each response, including work on auxiliary requests. `totals` sums input and output across metered HTTP 200 responses. Input includes repeated context. Reasoning and cached tokens are subsets and never get added twice. The runner reports a cache delta only when the changes in server input, output and request counts all match the individual responses. The comparison uses the full token sum across all attempts divided by correct attempts. Zero correct attempts have no finite cost per pass.
- **Timing.** `since_start_ms` measures time from launching h-agent to the meter observing the first content, reasoning or tool delta. `first_delta_ms` starts at the individual upstream request. Neither is the time to the first visible character in a UI. `ms` ends at CLI exit. The meter buffers a response for tool validation and drains background inference even if the native CLI disconnects. That can increase auxiliary usage compared with a client that cancels on exit.

## Environment and limits

The default is a 2,048-token ceiling per request, six upstream requests per trial and a 75-second launcher timeout. A CLI can issue continuations after reaching its output limit. Use `--limit` to run a separate sensitivity test. Keep different limits in separate reports. A timeout is a failed attempt and excluded from latency medians. Byte-identical request bodies are marked `repeat`. A continuation with updated messages is another request and can have a different body.

The runner uses fresh homes, the lean tool defaults, no registered MCP servers, disabled capture and CLI-native effort selection. It points `AGENT_PROVIDER_URL` at the loopback meter and sets `AGENT_PROVIDER_MODEL` to the served ID for all three clients. Claude Code uses Messages, Codex uses Responses and Grok Build uses Chat Completions. The original December measurements predate the unified launcher and used equivalent native provider configurations in the harness for Codex and Grok.

No configuration is written into an existing account. The model, chat template, native client, protocol, sampling behavior, hardware, concurrent work and prefix-cache state all contribute to the results. The harness does not flush a shared cache. Small samples are useful for finding failure modes and measuring token budgets. They cannot establish production reliability.
