# Benchmark-Only `agy` Loopback Gateway (`benchmarks/agy_lab.py`)

`benchmarks/agy_lab.py` provides a **benchmark-only** loopback Gemini-to-OpenAI
`/v1/chat/completions` translator so real `agy` binaries can be compared
against the same local `benchmarks.meter` / vLLM models used by Claude Code,
Codex, and Grok Build.

This module is strictly for controlled offline/lab benchmarks. It makes no
production changes and does not claim direct vendor support for OpenAI
endpoints.

## Usage

```python
from benchmarks import agy_lab

with agy_lab.gateway(meter.url, model="served-model-id") as env_overrides:
    # Merge env_overrides into a clean disposable agy HOME environment.
    ...
```

## Security and translation boundaries

- Accepts HTTP calls only on an ephemeral `127.0.0.1` loopback port.
- Validates `meter_url` is a plain loopback `http://` URL (`127.0.0.1`,
  `localhost`, or `::1`) and forwards **only** `POST /v1/chat/completions` via
  `http.client.HTTPConnection` (no proxies, no redirects, no auxiliary model
  discovery forwarding).
- Translates `systemInstruction`, `contents` (text, `functionCall`,
  `functionResponse`), `tools` (normalizing Gemini uppercase JSON Schema types
  to lowercase), `generationConfig`, OpenAI SSE/JSON responses, `tool_calls`,
  and `usage` (`prompt_tokens` → `promptTokenCount`, `completion_tokens` minus
  reasoning → `candidatesTokenCount`, `total_tokens` → `totalTokenCount`,
  `prompt_tokens_details.cached_tokens` → `cachedContentTokenCount`,
  `completion_tokens_details.reasoning_tokens` → `thoughtsTokenCount`).
- Never executes tools itself; `agy` runs tools and `benchmarks.meter` enforces
  the single permitted shell command policy.
