# h-agent TypeScript SDK

Use the [v1 HTTP service](../docs/middleware.md) from Node.js 20+ or a
modern browser with fetch, readable streams and async iterators. The client
has no runtime dependencies. The CLI and service run independently of Node.

## Build and run

From this directory, run `npm ci` and `npm run build`. The output is an ESM
module tree with TypeScript declarations. For a separate Node project, run
`npm pack` here and install the resulting local tarball with `npm install`.
This package is private and unpublished.

Start the service in an isolated workspace with fake or provisioned CLIs.
**A submission can run commands as the service user.** Set `H_AGENT_URL`
to the trusted server root, for example `http://127.0.0.1:8765`, and supply
`H_AGENT_TOKEN` through the process environment. The example uses these
variables and prints the final answer once.

```sh
node examples/run.mjs research claude "What does this project do?"
node examples/run.mjs research codex "Where is the entry point you mentioned?"
```

For browsers, serve all of `dist/` under `/sdk/` on the same origin as the
API. Import from `/sdk/index.js` and pass `baseUrl: ""` for the origin root.
A relative base path also works. See the [local example](../examples/web/).
Keep the token in memory and render untrusted text with `textContent`.
The SDK uses the Authorization header for all requests, including SSE,
omits cookies, refuses redirects and does not persist credentials.

## One conversation

```ts
import { HAgent } from "@h-network/h-agent"

const client = new HAgent({ baseUrl, token })
const session = client.session("research")
const run = await session.run({
  provider: "claude",
  prompt: "Review this change.",
  idempotencyKey: crypto.randomUUID()
})

let draft = ""
for await (const event of run.stream()) {
  if (event.type === "assistant.delta") draft += event.text
  if (event.type === "assistant.message") draft = event.text
  if (event.type === "gap") draft = ""
}

const result = await run.result()
if (result.status === "completed") {
  draft = result.response
  console.log(result.usage)
} else {
  draft = ""
  if (result.status === "failed") console.error(result.error.code)
}
```

The service owns history. Send only the new question, even when changing
providers. A session handle makes no request and creates no transcript.
Successful turns commit the original question and final response together.

| Operation | Return value |
| --- | --- |
| `await client.capabilities()` | Effective providers, choices, stream granularity and limits |
| `await client.list()` | Conversation names in the caller's scope |
| `await session.history({ limit: 20, before })` | Chronological `exchanges`, `has_more` and `next_cursor`. Omit `before` for the newest page, then use the returned cursor for older pages |
| `await session.forget()` | Resolves after deletion. Busy conversations can return `session_busy` |
| `await client.submit({ conversation_id, provider, prompt })` | A run handle with `runId`, like `session.run()` |
| `client.run(runId)` | Attach locally without submitting anything |
| `await run.status()` | Current snapshot with optional terminal `result` |
| `run.stream({ after: sequence })` | Async iterator after the last accepted sequence, default 0 |
| `await run.result()` | Terminal event from the handle or status polling |
| `await run.cancel()` | Explicit server cancellation request. Await `result()` for the outcome, since an in-progress commit may finish first |

Turn options include `model`, `effort`, `account`, `profile`, `history_turns`,
`history_age`, `history_budget_bytes` and `idempotencyKey`. Zero history
limits and empty effort are preserved. Omit model for a fixed local provider.
The service enforces grants. Pass `{ signal }` as a second argument to
`submit` and `session.run`, or in the options of any read or cancellation.
Aborting a wait or breaking out of a stream leaves the job running.
Aborting a POST cannot undo work already accepted by the server.

## Recovery

Keep the run ID and the last accepted sequence. Each new iterator starts
at its supplied cursor. Within it, the SDK drops duplicate sequences and
ignores heartbeats. A new progress type with a valid envelope and matching
SSE ID advances the reconnect cursor without exposing its payload. Visible
sequence numbers can therefore skip ahead without a gap. Malformed frames,
unknown `run.*` types and unknown types carrying `status` raise
`invalid_response`. Interrupted reads check status and reconnect with
bounded delays of 250, 500, 1000 and 2000 ms. A replay gap yields
`{ type: "gap", run_id, after }` and recovers the outcome via status. The
gap has no sequence. The terminal response replaces all drafts. Preserve
`usage` and `usage_is_incomplete` as supplied, including absent fields.
See the [event contract](../api/v1/events.md).

Request failures throw `HAgentError`. Inspect `code` and optional HTTP
`status`, for example `unauthorized`, `key_conflict`, `invalid_cursor`,
`busy`, `selector_not_granted` or `not_found`. Client errors include
`aborted`, `transport`, `invalid_configuration` and `invalid_response`.
Job failure and cancellation resolve to terminal values with status
`failed` or `cancelled`. A `storage_failed` result can include the generated
response. Check history before treating it as saved.

A 404 for a known run yields `run_lost`. A fresh attachment to an unknown
ID yields `not_found`. Run state, replay and idempotency keys expire and
can disappear on restart. A lost POST response is also uncertain. The SDK
never retries submissions or cancellation. Check committed history and
possible side effects before deciding whether to submit again.

## Verification

Run `npm test` after `npm ci`. The tests use shared wire fixtures and
compile and execute a clean consumer of the packed artifact offline.
Set `SDK_FIXTURES` to an absolute fixture directory if the shared files
are staged outside the checkout.

The optional Chromium tests use Playwright Core as a test tool. Install it
separately, for example with `npm install --prefix "$scratch" playwright-core@1.51.1`
in a disposable directory. Set `NODE_PATH="$scratch/node_modules"` and
`CHROMIUM_PATH` to a local Chromium executable in the environment.

- `npm run test:browser` exercises the shared SSE fixture over loopback
  with split UTF-8, browser network inspection and storage checks.
- `npm run test:installed` needs Python 3.10+, Make, jq, Bash, the
  [fake vendor harness](../h-app/test/rest-v1/) and the web example.
  Set `H_AGENT_CHECKOUT` to an absolute combined checkout if needed.
  It stages a temporary installation and exercises both clients through
  the same-origin front, including a browser outage, replay overflow,
  cancellation, history pagination and service restart. It checks vendor
  launch counts without real accounts or inference.
