# Headless HTTP API v1

Use the [service setup and curl examples](../../docs/middleware.md) to start
a loopback service in an isolated workspace. A bearer can authorize **real
command execution** as the service user. The endpoint, workspace, login
configuration, permissions and process environment stay under operator
control.

| For this task | Start here |
| --- | --- |
| Build an HTTP client | [OpenAPI 3.1](openapi.yaml), [request errors](../../docs/middleware.md#status-cancellation-and-streaming) and [example packets](fixtures/examples.json) |
| Follow or resume a run | [Event reference and wire fixtures](events.md) |
| Configure available choices | [Operator grants and discovery](../../docs/service-policy.md) |
| Use an existing client | [Browser and Node.js SDK](../../sdk/README.md) and [local demo](../../examples/web/README.md) |
| Run inside h-mesh | [Stateless CLI and external history](../../docs/sessions.md#bring-history-from-another-application) |

## One turn

Use the server root as the SDK base URL. Direct clients send a bearer
header on every request except the public `GET /healthz` liveness check.

1. Read `GET /api/v1/capabilities` to decide which choices to offer. A
   prepared account directory and an installed binary do not prove model
   access. Discovery performs no inference.
2. Submit `POST /api/v1/runs` with a provider, conversation ID and the new
   prompt. The response is a 202 job snapshot. Save its `run_id`. Include
   an `Idempotency-Key` for retries you explicitly choose to make while the
   job is retained. A conflicting request under that key returns 409.
3. Follow `GET /api/v1/runs/{run_id}/events`. For status or recovery, read
   `GET /api/v1/runs/{run_id}`. Stop work with `POST /api/v1/runs/{run_id}/cancel`.
   Inspect the terminal event before assuming a cancellation took effect.
4. Send only the next prompt with the same conversation ID, even if changing
   providers. Successful commits store the original question and final
   reply once. The service selects prior turns under the configured limits.
5. For display, list `GET /api/v1/sessions` and fetch
   `GET /api/v1/sessions/{id}/history?limit=20`. An uncommitted name has
   no file and returns 404. Fetch older pages with `before=next_cursor`
   until `has_more` is false. Encode the entire ID as one path segment,
   including any slash. Page size has no effect on model recall.
6. Use `DELETE /api/v1/sessions/{id}` after draining outstanding jobs.
   Other instances can queue work independently. Coordinate submissions
   across instances before deleting shared files.

## Migrating from the unversioned service

Existing clients can keep using `/api`. No transcript migration is needed.
Both route families share the same service, job registry and per-scope files.

| Area | Existing `/api` | `/api/v1` |
| --- | --- | --- |
| Execution | Submit, inspect, stream, cancel | Same operations and job envelopes |
| Model and effort | Null or omitted inherits defaults | Omit for inheritance. Explicit null is invalid. An empty effort requests native defaults if allowed. |
| Account and tuning profile | Set by the operator | Optional independent logical choices under explicit grants |
| Missing executable or incompatible local selection | Job can fail after acceptance | Request fails before submission with 409 |
| Conversation access | List and delete | Also read bounded pages of committed exchanges |
| Deletion while queued | Can succeed before the worker takes its file lock. A queued job may recreate the conversation. | Returns 409 while a job in this process is pending or active, or another writer holds the file lock |
| Discovery | Unavailable | Lists effective choices in the caller's scope |

The same token owns its job across both paths. Other tokens in the same scope
can see the committed conversation. Job state, events and idempotency keys
are process-local. A service restart loses them. Check for committed work
and possible side effects before retrying. A replay gap never requires a
second inference.

Within v1, preserve route names, required fields and terminal meanings.
Clients should tolerate additional response fields and additive progress
events. The service rejects unknown request fields. Breaking changes require
a new versioned path. The current CLI, local files and structured stdin
work independently of HTTP, TypeScript, Node.js and the demo.

## Check the contract

In a disposable Python environment with Make and jq available, run these
commands from the repository root. The validation libraries are test-only.

```sh
python3 -m pip install openapi-spec-validator==0.9.0
python3 -B api/v1/test_contract.py
REST_V1_REQUIRED=1 python3 -B -m unittest discover -s h-app/test/rest-v1
```

The checks validate the specification, published examples and responses from
a temporary installation using all four fixture CLIs. The [SDK tests](../../sdk/README.md#verification)
also exercise reconnects, browser rendering and service restarts.
