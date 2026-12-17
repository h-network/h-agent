# Local HTTP jobs

`h-agent serve` exposes the [one-shot adapters](run.md) through a loopback
REST API. Each successful job adds one exchange to a scoped
[local conversation](sessions.md). The service uses Python 3.10+ and its
standard library on POSIX. No external database, message bus or vendor SDK
is required. The selected vendor must be installed and authenticated.

## Execution boundary

Use a dedicated sandbox or container, a restricted account, a clean home
and a workspace and network policy suitable for the prompts you accept.
**Every authorized client can ask an agent to run shell commands.** A working
directory provides no filesystem confinement. All jobs use the same OS
permissions and operator environment, including vendor settings, approved MCP
tools and any persistent approval defaults. Use separate isolated deployments
for mutually untrusted clients. Keep unrelated credentials out of the service.
The server sets `AGENT_SKIP_PERMISSIONS=0` unless the operator explicitly
selects `1`. Review persistent vendor configuration separately.

Configure `H_AGENT_SERVE_TOKENS` through the operator's secret manager.
It is a nonempty JSON object mapping distinct random bearer tokens (use at
least 32 random bytes encoded as hex) to scope names (1–64 ASCII letters,
digits, underscores or hyphens). The service removes this mapping from its
environment before starting workers. Tokens in one scope share access to
that scope's conversations, including listing and deletion. Only the
submitting token can access an individual job and its replay.

## Start the service

For a single local test client in an isolated shell, generate a temporary
token and launch the service.

```sh
export TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export H_AGENT_SERVE_TOKENS="$(python3 -c 'import os,json; print(json.dumps({os.environ["TOKEN"]: "demo"}))')"
env -u TOKEN h-agent serve --workspace "$PWD" --allow-launch --port 8765 &
```

Both `--workspace` and `--allow-launch` are mandatory. The listener is fixed
to `127.0.0.1` and defaults to port 8765. Keep this plaintext HTTP service
on loopback. Only `GET /healthz` is public. It checks liveness.

## Discover and submit a run

Use [`/api/v1`](../api/v1/README.md) for new clients. The unversioned `/api` routes still share the
same workers, retained jobs, keys and conversations. Discovery and paginated
history require v1. Keep the bearer in the Authorization header. The
[stream reference](../api/v1/events.md) includes sample packets.

```sh
api=http://127.0.0.1:8765/api/v1
agent_request() {
  printf 'Authorization: Bearer %s\n' "$TOKEN" | curl -sS -H @- "$@"
}
agent_request "$api/capabilities"
agent_request "$api/runs" -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-1' \
  -d '{"provider":"codex","conversation_id":"research","prompt":"Explain the README.","history_turns":3}'
# Substitute the returned run_id.
id=REPLACE_ME
agent_request "$api/runs/$id"
agent_request -N "$api/runs/$id/events?after=0"
# To stop a job before it finishes
agent_request -X POST "$api/runs/$id/cancel"
```

Submission returns 202 with `run_id` and `status`. Use a string
`conversation_id` and nonblank `prompt` up to 64 KiB of UTF-8 without NUL.
The JSON body requires Content-Length and fits in 128 KiB. Providers are
`claude`, `codex`, `agy` and `grok`. Optional model IDs start with an ASCII
letter or digit and allow letters, digits, dot, underscore, colon and
hyphen up to 128 characters. Effort accepts low, medium, high, xhigh, max
or an empty string for native defaults. Codex, agy and Grok also accept
none, Codex and Grok accept minimal, and Codex accepts ultra. Model-specific
support depends on the worker and CLI. Omit unused options. V1 rejects null
values. Both interfaces reject duplicate and unknown fields, including
explicit history, scope, workspace, credentials and native flags.

Discovery reports provider availability, streaming behavior, configured
choices and history limits for the caller. It makes no inference request.
Only v1 accepts optional `account` and `profile` names. Both require explicit
[grants](service-policy.md) in the authenticated scope for the chosen provider. For example,
the operator can set `H_AGENT_SERVE_GRANTS` to
`{"scopes":{"demo":{"codex":{"accounts":["work"],"profiles":["quick"]}}}}`
or supply a file via `H_AGENT_SERVE_GRANTS_FILE`. Choose one source. Explicit
model and effort restrictions apply to both API versions. Discovery cannot
guarantee access to a vendor model.

For [local inference](../README.md#local-inference-with-vllm-or-ollama),
set `AGENT_PROVIDER_URL`, `AGENT_PROVIDER_MODEL` and an optional
`AGENT_PROVIDER_TOKEN` on the service process. Clients select `claude`,
`codex` or `grok` and omit `model`. The service keeps the endpoint and
its credentials out of the request body. A local agy job or a conflicting
model override fails before any vendor CLI runs.

An optional `Idempotency-Key` (1–128 visible ASCII characters without spaces)
reuses a retained run for the same token and equivalent parameters. Changed
parameters, including account, profile, effort or history limits, return 409. Omit the key for intentional
repeats. **After eviction or restart the same key can launch a new job.**
Confirm the outcome before retrying side effects. Run IDs unknown to this
caller or expired return 404. Treat a 404 for a previously accepted run as
a lost outcome. Check history before deciding whether to submit new work.

## Status, cancellation and streaming

Status progresses from queued or running to completed, failed or cancelled.
Terminal status includes the worker event in `result`. Cancellation before
dispatch immediately returns 200. Running cancellation returns 202 and
`cancelling` until the worker resolves the race with completion. A commit
already in progress can win a late cancellation. Repeat cancellation returns
the known state. Poll status or read events to learn the outcome. Status
and terminal cancellation return HTTP 200. Only the submitting token can
inspect, follow or cancel the run, including through the legacy routes.

Each SSE data field contains one JSON event. Its ID is the sequence number.
Reconnect with `after=N` or Last-Event-ID to receive sequences greater than N.
The query takes precedence. Disconnecting leaves work running. A future cursor
returns 400. A stale cursor returns 410, or a gap event if a live viewer falls
behind. Fetch status for the final result even if the terminal event alone
exceeds the replay window. For monitoring, consume that terminal record
once per `run_id`. Preserve the vendor’s `usage` object and keep prompts and
response text out of usage reports.

Request errors have a stable code, for example `{"error":"key_conflict"}`.
A failed job instead carries `result.error.code` and a safe
`result.error.message` in its terminal status. An unexpected worker exit
without a terminal record produces `internal_error`.

| HTTP | Request errors |
| --- | --- |
| 400 | `invalid_request`, `invalid_cursor` |
| 401 | `unauthorized` |
| 403 | `selector_not_granted` |
| 404 | `not_found` |
| 409 | `key_conflict`, `session_busy`, `selector_unavailable`, `selector_conflict`, `provider_unavailable` |
| 410 | `replay_gap` |
| 413 | `body_too_large`, `prompt_too_large`, `exchange_too_large` |
| 415 | `expected_json` |
| 429 | `busy` |
| 503 | `unavailable`, `history_unavailable`, `service_misconfigured` |

## Conversation storage

Use the same `conversation_id` and authorized scope for a follow-up, even
after a restart or vendor change. Different authorized scopes and the
standalone CLI have separate files. The service writes under
`~/.h-agent/sessions/http/<scope digest>/`. Keep this private directory on
a persistent local volume when running in a container.

```sh
agent_request "$api/sessions"
agent_request "$api/sessions/research/history?limit=20"
# When has_more is true, use next_cursor to fetch the preceding page.
agent_request "$api/sessions/research/history?limit=20&before=REPLACE_WITH_CURSOR"
# After all work on research has finished, delete the conversation.
agent_request -X DELETE "$api/sessions/research"
```

Listing returns `{"sessions":["research"]}`. It can run during commits and
may include names deleted concurrently or omit newly created names.
URL-encode the name as one path segment for reading and deletion.

History returns `conversation_id`, `exchanges`, `has_more` and `next_cursor`.
The newest page comes first, with committed exchanges in chronological
order within each page. Each exchange includes `run_id`, `prompt`,
`response` and `completed_at`. A read during a write sees a complete
snapshot. The limit defaults to 20 and ranges from 1 to 100. Pages target
256 KiB of serialized exchanges. A single larger exchange up to 4 MiB can
appear alone. Above that the request returns 413. Use the opaque cursor
until it is null. It survives appends and restarts. An invalid or stale
cursor returns 400. These display limits do not change model recall.

Forgetting returns `{"forgotten":"research"}`, 404 for a missing name or
409 when the session lock is held. V1 also returns 409 while a local job
for that conversation is queued, running or cancelling. Stop submissions
and drain queues on all instances before deletion. Existing job results
and event replay have separate lifetimes.

Missing storage access yields `history_unavailable` before inference.
A `storage_failed` result includes `vendor_status: "completed"`, the response
and any reported usage for recovery while the job remains available.
A response containing NUL cannot be stored as dialogue. It yields
`storage_failed` and leaves the previous transcript intact.
Check storage before resubmitting. For retry and crash behavior see
[file behavior](sessions.md#file-behavior).

## History limits

Optional `history_turns`, `history_age` and `history_budget_bytes` follow the
[shared selection rules](sessions.md#limit-the-context). For example,
`{"history_turns":5,"history_age":"2h","history_budget_bytes":16384}`
selects up to five recent exchanges within 16 KiB. A zero count skips
recall and preserves the new exchange. The terminal result reports
`history_turns_included` and `history_truncated`.

The operator can set `AGENT_PROFILE` for defaults and
`H_AGENT_HISTORY_TURNS`, `H_AGENT_HISTORY_AGE` and `H_AGENT_HISTORY_BYTES`
for upper bounds. The smaller of each request limit and operator cap applies.
The older `H_AGENT_HISTORY_MESSAGES` setting is accepted as a turn cap
rounded down to complete pairs if `H_AGENT_HISTORY_TURNS` is absent.

**Upgrading from the earlier draft.** Replace integer `chat_id` with a string
`conversation_id`. The earlier Redis store and completion stream are no
longer used. There is no automatic import. Retain any old records you need
separately. An application that owns history can supply it directly to
[`run --input-format json`](sessions.md#bring-history-from-another-application).

## Process limits

Four workers run distinct scope/conversation pairs concurrently. Same-session
turns queue in submission order locally. At most 32 jobs may be active
including waiters. Up to 24 event streams share 32 HTTP connection slots.
Excess jobs or viewers receive 429. Excess connections close. Socket I/O
times out after 15 seconds.

The process keeps at most 128 runs and the newest 512 events within 1 MiB per
run. It evicts completed runs under count pressure and trims toward 64 MiB of
serialized replay and results at completion, preserving active jobs and the
just-finished result. Jobs, replay and retry keys are process-local. Route
retries to the same instance. Restart loses these records and interrupts
in-flight work. Committed conversation files have separate retention.
