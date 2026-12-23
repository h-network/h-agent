# Run against a local model

[Home](../README.md) · [Probe and save](#probe-a-local-provider) · [Routes](#local-inference) · [Authentication](#local-authentication-and-network-access) · [Capacity](#model-capacity-and-compaction)

## Probe a local provider

Run `h-agent probeProvider` (alias `probe-provider`) to check a local server
on demand. It uses `curl` and `jq` to list models through `/v1/models` or
Ollama's `/api/tags`, then sends a short inference request for each
eligible API. No native CLI is required. Normal launches skip this probe.

```sh
# Check one API for a model listed by the endpoint.
h-agent probeProvider --cli codex http://localhost:8000 my-model

# Choose a model interactively and save a named launch profile.
h-agent probeProvider http://localhost:8000 --save-profile local-35b

# Recheck the saved endpoint and model without changing the file.
h-agent --profile local-35b probeProvider

# Use the profile for one launch after checking the Codex result.
h-agent --profile local-35b run codex "Summarize this repository"
```

With a URL, omit the model ID to check the first listed model. When
saving from a list of several models, choose one at the terminal or pass
its exact ID after the URL. Noninteractive saves require the ID if several
models are listed. Without a URL, select a saved endpoint and model with
`--profile NAME` before `probeProvider` or set `AGENT_LAUNCH_PROFILE`.
This form is read-only.

**Check the result for your CLI.** One passing route is enough to save,
even if another fails. Use `--cli claude`, `--cli codex` or `--cli grok`
to require a specific API. Grok is skipped if a token is supplied or
discovery used Ollama's tags. agy does not support local routing. A passing
[API check](#local-inference) confirms that a request using the chosen
model ID returned the expected response shape. It cannot independently
verify which model served the request. Tool support, full CLI operation
and model capacity remain untested.

Only `--save-profile NAME` writes a [launch profile](profiles.md#launch-profiles).
It saves the normalized `provider_url` and `model`. If `/v1/models` reports
a valid `max_model_len`, enter `y` or `yes` at the terminal to save it as
`context_window`. Enter `n` or press Enter to save without a window.
EOF at the prompt cancels the save. Noninteractive saves and models with
no advertised size omit the window. [CLI limits](#model-capacity-and-compaction)
still apply.

The file is private (mode `0600`). Replacement requires explicit confirmation
at a terminal and discards **all previous preferences**, including permission
settings. Omitted preferences return to built-in defaults. Saving leaves native
settings and `AGENT_LAUNCH_PROFILE` unchanged. The name `default` applies
to subsequent launches with no selector, so choose another name for opt-in use.

Discovery allows 10 seconds per listing. `PROBE_TIMEOUT` sets the timeout
per API check (default 90 seconds). Supply `AGENT_PROVIDER_TOKEN` through
the environment for authenticated Claude or Codex endpoints. After a
passing check the probe prints shell exports for the endpoint and model
only. It never prints or saves the token.

Exit status is 0 when a route passes and any requested save succeeds,
1 for failed checks or a refused or failed save, and 2 for invalid usage.

## Local inference

Interactive sessions and `h-agent run` (including `--json` and `--stream`)
use the same local route. Choose a server that supports the CLI's native
protocol. The launcher performs no protocol conversion or model discovery
and rejects local routes before starting agy.

| CLI | Required local routes |
| --- | --- |
| Claude Code | Anthropic Messages at `/v1/messages` |
| Codex | OpenAI Responses at `/v1/responses` |
| Grok (token-free endpoints only) | Model catalog at `/v1/models` and Chat Completions at `/v1/chat/completions` |

Save the endpoint and its exact model ID together. Replace the example
values with your server's details.

```sh
profiles="${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/profiles"
mkdir -p "$profiles"
cat >"$profiles/lab.json" <<'JSON'
{
  "provider_url": "http://127.0.0.1:8000",
  "model": "your-model-id",
  "skip_permissions": false
}
JSON
h-agent --profile lab codex
h-agent --profile lab run codex --json "Summarize this repository"
```

To serve that model through [the local API](serve.md#first-turn), use
`AGENT_CLI=codex h-agent --profile lab serve research`. Here `lab` chooses
the endpoint and model, and `research` names the conversation.

Use an HTTP or HTTPS base URL with an optional port and path. Omit
credentials, query strings and fragments. A trailing `/v1` is accepted.

A nonempty `AGENT_PROVIDER_URL` requires `AGENT_PROVIDER_MODEL`. Together
they override the profile's endpoint and model without inheriting its
model capacity. Explicit native model selections still take precedence.
Codex rejects conflicting provider, profile or remote options, including
`--oss`, `--local-provider`, `--profile`, `--remote` and equivalent provider
or base URL settings passed through `-c`.

### Local authentication and network access

The same rules apply whether a profile or the environment selects the
endpoint. The launcher prints the endpoint and model on stderr.

- **Claude Code and Codex** accept `AGENT_PROVIDER_TOKEN` from the environment.
  Set it only for the intended endpoint. Without it, Claude uses a placeholder
  and Codex omits authorization. For local Claude launches, h-agent clears
  conflicting Bedrock, Vertex, Foundry and OAuth settings in the child process.
- **Grok requires an endpoint that accepts requests without a secret.** A
  nonempty `AGENT_PROVIDER_TOKEN` stops the launcher with exit 3 before Grok
  starts. With `run --json` or `run --stream`, the runner exits 1 and reports
  `error.exit_code` of 3. Unset the variable for Grok. If the endpoint
  requires a token, use Claude or Codex. The launcher sets a fixed, nonsecret
  `XAI_API_KEY` placeholder in the Grok child and clears
  `GROK_AUTH_PROVIDER_COMMAND`. In tests, Grok 1.0.112 left saved credentials
  unchanged and created no new authentication file.

Local routing applies to primary inference. Grok also sent session title
requests for `grok-4.6` to the local `/v1/responses` route. Both Grok and
Codex attempted auxiliary connections to hosted services in testing.
The test proxy blocked those connections before any payload was observed.
Use network controls if you need to restrict outbound traffic.

### Model capacity and compaction

Set `context_window` only if you know the local model's capacity in tokens.
Omit it to keep the CLI's native window. Hosted launches always leave
capacity to the vendor.

**Claude Code** receives `context_window` through
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` unless already set. With automatic
compaction enabled, this applies to unrecognized model IDs without the
`[1m]` suffix. Claude's separate `--autocompact` window includes a
33000-token reserve above the target.

**Grok 1.0.112** reported a 256K window and an 85% auto-compaction
threshold for the local catalog model in testing.
It has no per-launch window override for this route. h-agent warns when
a local profile supplies `context_window` and leaves Grok's native window
and compaction settings in place.

**Codex** receives an explicit local `context_window` as
`-c model_context_window=N` unless you set it natively. h-agent preserves
the native catalog and model instructions and imposes no cap of its own.

In offline tests with Codex 0.166.0 and the uncatalogued local model ID
`qwen4-35b-a3b-obliterated`, Codex reported 95% of the requested window
as usable, up to 258400 tokens. This limit applies to the tested setup.

| Requested window | Usable tokens reported by Codex |
| --- | ---: |
| 128000 | 121600 |
| 200000 | 190000 |
| 272000, 300000 or 1048576 | 258400 |
| Omitted | 258400 |

`auto_compact` sets a separate target for summarizing history, defaulting
to 600000 tokens where supported. The CLI may compact earlier. A successful
launch with this target does not verify that the model can accept that many
tokens. Codex uses `model_auto_compact_token_limit` for this setting.
See [automatic compaction](profiles.md#automatic-compaction) for Claude's
opt-out and the other providers' limits.
