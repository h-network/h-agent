# Clean installation and offline tests

No VM is required. Run these commands from a checkout.

```sh
h-app/test/clean-container/run.sh            # auto-detect Docker or Podman
h-app/test/clean-container/run.sh --docker   # require a running daemon
h-app/test/clean-container/run.sh --host     # use a temporary home and prefix
```

The container builds from `debian:stable-slim`. The build downloads system
packages. The test itself runs as a non-root user with `--network none`.
The host fallback needs Bash 4+, Make, jq, install and Python 3.10+.
It uses host packages and cannot detect an undeclared package already present
there. `KEEP_TMP=1` keeps the host test directory for inspection.

Both paths run `make install` into a temporary prefix. Fake native CLIs
receive the installed launcher's arguments. The checks cover direct launches,
unknown and missing vendors, text, JSON, ordered events, model and effort
selection, native usage, failure exits, missing terminal records, local session
handoff, external history and list/forget commands. They also cover the
installed local provider helpers and rejection of local agy requests.

The [REST check](../h-app/test/clean-container/rest-session-check) starts
the installed service on loopback with two temporary scopes. It follows a
conversation from Claude through a restart to Codex and Grok, checks the
history count and inspects the dialogue sent to the fake CLI. It also checks
zero recall, authentication, scoped list and forget operations and isolation
from local CLI sessions. Cleanup stops the service even on failure.

The harness checks that no Redis command ran. It needs no login, model,
Redis instance or SDK. Run `make test` for the rest of the offline suite.

`make test` includes the [HTTP restart and handoff tests](../h-app/test/test_handoff.py).
These run real service processes with private temporary homes and fake CLIs. See also
[the checks with real CLI binaries](verification.md).

## Real vLLM and Ollama checks

Use the [live smoke test](../benchmarks/README.md#check-a-live-endpoint)
for Claude Code, Codex and Grok Build. Supply `--launcher /path/to/h-agent`
to check an installed build. See [live results](verification.md#local-inference-through-the-shared-launcher).

### Single Claude check

Use an offline Anthropic-compatible endpoint that you operate and the exact
model ID it serves. Install Claude Code and put it on `PATH`. If the endpoint
needs a token, supply `AGENT_PROVIDER_TOKEN` through the environment.
Run this separately from CI.

```sh
H_AGENT="$PWD/h-app/h-agent" \
AGENT_PROVIDER_URL=http://127.0.0.1:8000 \
AGENT_PROVIDER_MODEL=served-model-id \
h-app/test/clean-container/vllm-smoke
```

The script runs the real `h-agent run claude --json` in a temporary home
and workspace. It drops unrelated environment settings, turns off capture,
MCP and built-in tools, caps output at 1,024 tokens and sends the fixed
prompt `Reply with the single word: pong`.
It checks for a completed Claude result containing just `pong` with optional
punctuation. It prints a length and usage keys, never the token. Native stderr
is withheld unless you set `VLLM_SMOKE_STDERR=1`. Review diagnostics locally
before sharing them. This is a connectivity check. Use representative tasks
for quality and token comparisons.
