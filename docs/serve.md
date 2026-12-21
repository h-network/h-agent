# Single-session server

Run `h-agent serve [--port N] SESSION` in the working directory for one
conversation. The server binds only to `127.0.0.1`. Port 0 (the default)
selects an available port. Set `AGENT_CLI` (default `claude`), `AGENT_ACCOUNT`
and `AGENT_LAUNCH_PROFILE` at startup. Each turn invokes
`h-agent run <cli> --session SESSION --stream -` with the prompt on stdin.

**Treat the bearer as permission to run the agent in this directory.**
The usual tool and approval settings apply. Keep the token private and
the service on loopback. The launcher prints the address and, if it
generated a token, the path to its private token file. Alternatively set
`H_AGENT_SERVE_TOKEN` to at least 16 visible ASCII characters. The runner
receives neither the server bearer nor the optional Telegram bot settings.

## HTTP API

`GET /healthz` returns `{"ok":true}` for liveness only. All routes below
start with `/api/v1` and require `Authorization: Bearer TOKEN`. There is no
CORS support. Send UTF-8 JSON with `Content-Type: application/json` to
create a run.

| Method and path | Response |
| --- | --- |
| `GET /capabilities` | 200 `{"session":"demo","provider":"claude"}` |
| `POST /runs` | Send only `{"prompt":"Hello"}`. Returns 202 `{"run_id":"…","status":"running"}` after the runner starts. |
| `GET /runs/ID` | 200 with `run_id` and `status`. Once finished, `result` contains the exact terminal event. |
| `GET /runs/ID/events?after=N` | 200 SSE replay of sequence numbers greater than N (default 0), followed by live events until the terminal event. |
| `POST /runs/ID/cancel` | Empty body. 202 requests cancellation. A finished run returns 409. Read the terminal event for the outcome. |

Each SSE frame has an `id` equal to the event's `sequence` and a JSON
`data` line in the [run stream format](../README.md#output-and-conversation-history). Ignore comment
lines. Terminal statuses are `completed` (with `response`), `failed` (with
`error`) and `cancelled`. A successful local commit uses the same `run_id`
in `~/.h-agent/sessions/SESSION.jsonl`. A late cancellation can arrive
after the commit starts.

HTTP errors have the form `{"error":{"code":"busy"}}`. Expect 400 for a
blank prompt, extra fields or malformed JSON, 401 for missing or invalid
auth, 413 above 64 KiB, 415 for the wrong content type and 409 while
another turn is active. If startup takes over 10 seconds, for example
while another process holds the session lock, the server signals the
runner to stop and returns 503.

Disconnecting does not cancel a turn. Reconnect with `after` set to the
last sequence received. The server keeps the latest four runs in memory,
up to 512 events or 4 MiB per run, always retaining the newest event.
If replay has expired (410) or a slow stream closes early, poll the run
for its result. Unknown or evicted IDs return 404. Restarting loses run
lookups and replay but preserves committed conversation history. There is
no deduplication or run listing. If a submission response is lost, its
outcome is uncertain. Avoid automatic resubmission.
