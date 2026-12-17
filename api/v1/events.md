# Following a headless run

Use an authenticated streaming HTTP client such as browser `fetch`. Supply
the bearer in the Authorization header. Native browser EventSource cannot
set that header. Do not put credentials in the URL or in browser storage.

```http
GET /api/v1/runs/11111111111111111111111111111111/events?after=3 HTTP/1.1
Accept: text/event-stream
Authorization: Bearer <token>
```

The service sends UTF-8 SSE records separated by a blank line. The first
record in a new run has sequence 1. Each data record's decimal `id` equals
its JSON `sequence`. A read may return part of a character, part of a frame
or multiple frames. Decode incrementally, recognize LF and CRLF, and ignore
comments including idle `: heartbeat` lines (roughly every ten seconds).
A comment does not advance the cursor.

## Rendering

All run events carry `type`, `run_id`, `provider` and `sequence`. Optional
`agent_name` and `requested_model` describe the launch. Render text as
untrusted plain text. One job has one authoritative terminal outcome.

| Type | Client action |
| --- | --- |
| `run.started` | Mark the worker active. A queued cancellation can skip this event. |
| `assistant.delta` | Append `text` to a draft. |
| `assistant.message` | Show the complete message. It can repeat the draft. Never concatenate both representations. |
| `tool.started`, `tool.completed` | Show activity with `tool` and `call_id` when supplied. Tool arguments and output stay private. |
| `run.completed` | Replace the draft with `response`. This is the committed answer. |
| `run.failed` | Show the safe `error`. For `storage_failed`, preserve the generated `response` separately and check history before retrying. |
| `run.cancelled` | Discard the draft. A queued cancellation can consist of this event alone. |

Claude and Grok can send both draft and whole messages. Codex reports
whole messages. agy can stream deltas. A terminal event may be the first
source of answer text. Never simulate token events from a whole answer.

Terminal fields are flat in SSE. The status route wraps the same event in
`result`. Read `model`, `vendor_session_id`, `duration_ms`, `history_turns_included`,
`history_truncated`, `usage` and `usage_is_incomplete` only when present.
Keep vendor usage keys and values unchanged, including on failure or
cancellation. Deduplicate monitoring by run ID.

## Recovery

1. Save the last accepted sequence per run. Disconnecting or aborting a
   reader leaves the job active. Use the cancel operation to stop work.
2. Reopen the same URL with `after=N` or `Last-Event-ID: N`. The query
   wins. The default is zero. Ignore already accepted IDs. A cursor past
   the current end returns 400. A terminal cursor can yield an empty stream.
3. HTTP 410 before streaming or the idless [gap frame](fixtures/gap.sse)
   during streaming indicates missing events. A discontinuity in sequence
   also means the draft is incomplete. Surface the gap and poll the same
   run's status for its terminal result. A terminal event over the replay
   byte budget can still be read through status.
4. A 404 hides ownership and covers eviction and restart. For a run the
   client previously submitted, surface a lost outcome. Check committed
   session history before deciding what to do. Never resubmit the prompt
   automatically, even with the original idempotency key.

The [Claude stream](fixtures/claude.sse) contains tool activity, a heartbeat,
split text and a repeated message. Resume at 3 to receive only 4 through 7.
The [Codex stream](fixtures/codex.sse) continues that conversation with a
whole message. Compare the [saved dialogue and status](fixtures/examples.json)
with [uncertain storage](fixtures/storage-failed.sse) and [queued
cancellation](fixtures/cancelled.sse). All examples use synthetic data.

## Extending progress

For a well-formed progress event with a new type, consume its sequence and
ignore the unknown payload. This keeps the next known event contiguous and
allows replay to resume without displaying unfamiliar data. Types starting
with `run.` and the `status` field are reserved for the defined lifecycle.
The client treats invalid envelopes, mismatched IDs, malformed known events
and unrecognized lifecycle outcomes as protocol errors.
