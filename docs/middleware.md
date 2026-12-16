# Local HTTP jobs

`h-agent serve` runs the same [one-shot adapters](run.md) as the CLI.
An authenticated conversation keeps its recent dialogue across vendor changes
and service restarts. `h-agent serve --help` works without Redis.

## Install the optional dependencies

Use Python 3.10+ in a virtual environment and a dedicated Redis instance with
JSON and Search enabled. The service uses a single Redis primary, including
for atomic multi-key writes. The h-sessions packages come from
[h-cli-dev](https://github.com/h-network/h-cli-dev/tree/d4dba0ffc2a986272b6879a89365ed44b41b53fb/modules).
The following assumes an authorized checkout of that revision alongside
h-agent. This uses the library directly and requires no message bus service.

```sh
python3 -m venv .venv
. .venv/bin/activate
python3 -m pip install ../h-cli-dev/modules/h-logging ../h-cli-dev/modules/h-bus ../h-cli-dev/modules/h-sessions
make install PREFIX="$VIRTUAL_ENV"
export H_AGENT_REDIS_URL=redis://127.0.0.1:6379/0
```

Use the virtual environment's `python3` on `PATH`. The launcher runs Python
in isolated mode and ignores `PYTHONPATH` and user site packages.
Supply a private Redis URL through your deployment environment. No default
URL is inferred. The worker needs JSON writes, Search index creation and
queries, leases, scripting and stream writes. Configure Redis persistence
and backups separately if host restarts must retain conversations.

## Execution boundary

Use a dedicated sandbox or container, a restricted account, a clean home,
and a workspace and network policy suitable for the prompts you accept.
**Every authorized client can ask an agent to run shell commands.** A working
directory provides no filesystem confinement. All jobs use the same OS
permissions and operator environment, including vendor settings, approved MCP
tools and any persistent approval defaults. Use separate isolated deployments
for mutually untrusted clients. Keep unrelated credentials out of the service.
The server sets `AGENT_SKIP_PERMISSIONS=0` unless the operator explicitly
selects `1`. Review persistent vendor configuration separately.

Configure `H_AGENT_REDIS_URL` and `H_AGENT_SERVE_TOKENS` through the operator's
secret manager. The latter is a nonempty JSON object mapping distinct random
bearer tokens (use at least 32 random bytes encoded as hex) to scope names
(1–64 ASCII letters, digits, underscores or hyphens). The service removes
this mapping from its environment before starting workers. Tokens in one
scope share conversation history for each chat ID. Only the submitting token
can access its job. Anyone with a token may use any chat ID in its scope.

For a single local test client in an isolated shell with Redis configured,
generate a temporary token and launch the service.

```sh
export TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export H_AGENT_SERVE_TOKENS="$(python3 -c 'import os,json; print(json.dumps({os.environ["TOKEN"]: "demo"}))')"
env -u TOKEN h-agent serve --workspace "$PWD" --allow-launch --port 8765 &
```

Both flags `--workspace` and `--allow-launch` are mandatory. The listener is
fixed to 127.0.0.1 and defaults to port 8765. Keep this plaintext HTTP
service on loopback. Do not expose it directly to the internet.

## Client example

Only `GET /healthz` is public. It checks liveness. A new job also requires
worker readiness and receives HTTP 503 when unavailable.

```sh
api=http://127.0.0.1:8765/api/runs
client() {
  printf 'Authorization: Bearer %s\n' "$TOKEN" | curl -sS -H @- "$@"
}
client "$api" -H 'Content-Type: application/json' -H 'Idempotency-Key: demo-1' \
  -d '{"provider":"codex","chat_id":42,"prompt":"Explain the README."}'
# Substitute the returned run_id.
id=REPLACE_ME
client "$api/$id"
client -N "$api/$id/events?after=0"
client -X POST "$api/$id/cancel"
```

Submission returns 202 with `run_id` and `status`. Use a signed 64-bit integer
chat ID and a nonblank prompt up to 64 KiB UTF-8 without NUL. The JSON body
requires Content-Length and fits in 128 KiB. Providers are `claude`, `codex`,
`agy` and `grok`. Optional model IDs start with an ASCII letter or digit and
allow letters, digits, dot, underscore, colon and hyphen up to 128 characters.
Effort accepts low, medium, high, xhigh, max or an empty string for native
defaults. Codex, agy and Grok also accept none, Codex and Grok accept minimal,
and Codex accepts ultra. Model-specific support depends on the worker and CLI.
Other fields are rejected, including workspace, credentials and native flags.

An optional `Idempotency-Key` (1–128 visible ASCII characters without spaces)
reuses a retained run for the same token and equivalent parameters. Changed
parameters return 409. Omit the key for intentional repeats. **After eviction
or restart the same key can launch a new job.** Confirm the outcome before
retrying side effects. Run IDs unknown to this caller or expired return 404.

Status progresses from queued or running to completed, failed or cancelled.
Terminal status includes the worker event in `result`. Cancellation before
dispatch immediately returns 200. Running cancellation returns 202 and
`cancelling` until the worker resolves the race with completion. Poll status or
read events to learn the outcome. Repeat cancellation returns the known state.

Each SSE data field contains one JSON event. Its ID is the sequence number.
Reconnect with `after=N` or Last-Event-ID to receive sequences greater than N.
The query takes precedence. Disconnecting leaves work running. A future cursor
returns 400. A stale cursor returns 410, or a gap event if a live viewer falls
behind. Fetch status for the final result even if the terminal event alone
exceeds the replay window.

## Process limits

Four workers run distinct scope/chat pairs concurrently. Same-chat turns
queue in submission order locally. At most 32 jobs may be active including
waiters. Up to 24 event streams share 32 HTTP connection slots. Excess jobs
or viewers receive 429. Excess connections close. Socket I/O times out after
15 seconds. The worker handles execution cancellation and storage ordering.

The process keeps at most 128 runs and the newest 512 events within 1 MiB per
run. It evicts completed runs in submission order under count pressure and
trims toward 64 MiB of serialized replay and results at completion, preserving
active jobs and the just-finished result. These are retention budgets, not a
process memory ceiling. Jobs, replay and retry keys are process-local. Route
retries to the same instance. Restart loses these records and interrupts
in-flight work. Committed conversation history has separate Redis retention.

## Conversation history

The authenticated scope determines the h-bus VAB. Its pod is `h-agent` and
its agent ID is the first 48 hex digits of SHA-256 of the UTF-8 scope.
Changing credentials while keeping the same scope preserves that scope's
conversations. A signed integer `chat_id` selects one conversation there.
After a turn finishes, send another request with the same chat ID, for
example using `claude` after `codex`. No vendor session ID is needed.

Each worker holds a renewable 30-second Redis lease for the scope and chat
through recall, execution and commit. Other processes sharing the database
wait for that lease. Different conversations can progress independently.
Lease ownership is checked again inside the commit. If renewal fails, the
worker requests cancellation and refuses to write the exchange.

The default recall is the newest six complete messages within 30 KiB of
rendered UTF-8 history. Change `H_AGENT_HISTORY_MESSAGES` (0–128) and
`H_AGENT_HISTORY_BYTES` (0–1048576). Zero disables recall and leaves
writes enabled. The worker stops at the first older message that cannot
fit, orders selected messages chronologically, labels the roles and quotes
continuation lines. The current question is outside this budget.
`history_truncated: true` indicates omitted messages. The history is text
provided to the model and carries no additional authority.

On success the original question and final response are written as one
`JSON.MSET` pair using h-sessions hot keys and the library's `HOT_TTL_SEC`
(26,624 seconds at the tested revision). Each pair expires independently.
The service reads the hot index only. It does not refresh older keys, run
the h-sessions archiver, enforce its single-turn writer's byte cap or
perform vector search. Size the Redis instance for accepted traffic.
No drafts, event envelopes, usage objects or rendered history are appended.

An unavailable store before admission yields HTTP 503. If recall fails
after admission, the run fails with `history_unavailable` before launch.
After inference the worker retries an uncertain commit up to twice using
the same run ID and a Redis marker. It never repeats inference for a
storage retry. A final `storage_failed` result includes `vendor_status:
"completed"`, the response and any reported usage for recovery while the
job remains available. Check storage before resubmitting. A late cancellation
can lose the race with a commit that has already started.

## Monitoring

Completed worker attempts publish a best-effort Redis Stream entry under
`pod:agent:h-agent:<scope digest>:h-agent:completions`. Its `record` field
contains JSON with `run_id`, `provider`, `status`, `duration_ms` and optional
`agent_name`, `requested_model`, `model`, `usage` and `usage_is_incomplete`.
The stream excludes prompts, responses and tool payloads. An approximate
10,000-entry limit applies per scope. Use `run_id` to deduplicate observations.
Jobs cancelled before a worker starts and failures before the store is
available may only have an HTTP result. Telemetry failure leaves committed
conversation data intact.

## Test against disposable Redis

The integration test writes random test scopes, Search indexes and streams.
Use a throwaway instance. Tests never flush the database. With the optional
packages installed, run the following from the repository root.

```sh
H_AGENT_TEST_REDIS_URL=redis://127.0.0.1:6380/0 \
  python3 -B h-app/test/integration/redis_handoff.py
```

The test starts real service processes with isolated fake vendors, checks
all 16 ordered handoffs after restart, replays events, checks isolation and
inspects the stored role pairs. It also exercises two simultaneous services,
lost lease ownership and a duplicate commit.
