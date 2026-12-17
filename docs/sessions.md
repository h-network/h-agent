# Conversation history

A regular `h-agent run` starts a fresh vendor process, prints its answer and exits.
No h-agent session is created. For continuity, choose **one** source of history.

| Source | Who reads and writes | How to select it |
| --- | --- | --- |
| Local file | h-agent on this host | `run --session NAME` |
| REST conversation | h-agent in the authenticated scope | `conversation_id` in `POST /api/runs` |
| External history | The calling application | `run --input-format json -` with `history` |

Each path uses the same history limits and text formatting. A native TUI such
as `h-agent claude` retains its own resume and fork behavior. Changing the
vendor login, profile, model or working directory does not change a named
local conversation. Use distinct names or separate OS users for data that
must stay apart. Any vendor you select can see the history you include.

## Continue across vendors

```sh
h-agent run claude --session research "Investigate the failing import"
h-agent run codex --session research "Implement the fix you just described"
h-agent run agy --session research --history-turns 5 --history-age 2h --history-bytes 16K "Review the fix"
h-agent run grok --session research --history-turns 0 "Give an independent assessment"
h-agent session list
h-agent session list --json
```

The first successful run creates `~/.h-agent/sessions/research.jsonl`. Each
line stores `run_id`, UTC `completed_at`, the original `prompt` and final
`response`. The file stays local and contains plain text. The stored prompt
excludes injected history. Tool events, drafts and usage are separate from
the transcript. A command or a model response can still contain sensitive
information. The `--log` command reads the separate hook capture log.

Run `h-agent session forget research` to delete that local conversation.
Files remain until explicitly removed. Forgetting a session leaves vendor
transcripts, app logs, retained HTTP results and backups alone. There is no
automatic migration between local files, office history and native sessions.

## Limit the context

| Option | Profile, JSON input and REST field | Default | Behavior |
| --- | --- | --- | --- |
| `--history-turns 5` | `history_turns` | 3 | Number of complete user/assistant exchanges, 0–64 |
| `--history-age 2h` | `history_age` | No age cutoff | Positive duration in minutes, hours or days, e.g. `30m`, `2h`, `7d` |
| `--history-bytes 16K` | `history_budget_bytes` | 30 KiB | 0–1,048,576 bytes of rendered UTF-8. CLI suffixes K and M use powers of 1024. JSON takes an integer. |

Resolve each option separately, starting with explicit CLI flags, then JSON
request values, [profile settings](accounts-and-profiles.md#history-limits)
and defaults. The HTTP operator can also [cap these limits](middleware.md#history-limits).
Setting a count or byte budget of zero suppresses recall for that request.
A successful named session still saves the new exchange. Changing limits
never deletes older data.

The age cutoff is inclusive and uses the exchange completion time. Select
the newest eligible pairs up to the count limit, then fit them newest first
into the byte allowance. Stop when the next pair cannot fit. A newest pair
larger than the entire allowance leaves no history. The size includes labels,
headings, quoting and separators. The current question stays intact outside
the budget. The vendor receives the selected exchanges in chronological
order, followed by the current question exactly once.

The final JSON result and the terminal stream event report
`history_turns_included` and `history_truncated`. For example, selecting two
of four available pairs yields `2` and `true`. Empty history yields `0` and
`false`. h-agent can only report omissions from history supplied to it.

## Bring history from another application

```sh
h-agent run codex --input-format json --json - <<'REQUEST'
{
  "prompt": "What codeword did I ask you to remember?",
  "history": [
    {"role": "user", "content": "Remember the codeword zulu9."},
    {"role": "assistant", "content": "Noted.", "completed_at": "2026-12-16T10:00:00Z"}
  ],
  "history_budget_bytes": 16384
}
REQUEST
```

Plain stdin remains text even if the first character is `{`. JSON input is
explicit and stdin-only. Choose the output independently with `--json`,
`--stream` or the default final text. Supply a nonblank string `prompt`
and optional history limits. If present, `history` must be an oldest-first
array of complete user/assistant pairs with string `content`. An assistant
message can include `completed_at` in UTC, formatted as `YYYY-MM-DDTHH:MM:SSZ`
with an optional fraction of one to six digits before `Z`. An age filter
requires it on every pair.
Duplicate JSON keys, unknown fields, mixed sources (even `--session` plus
`history: []`) and invalid roles or limits fail before a CLI starts.

The example above sends this dialogue as the vendor prompt. No transport
JSON, timestamp, identity or token metadata is included.

```text
Prior conversation (quoted history)
[user] Remember the codeword zulu9.
[assistant] Noted.

Current user message
What codeword did I ask you to remember?
```

History line breaks, including Unicode line and paragraph separators, become
a newline followed by `> `. The byte budget counts this rendered text.
The current prompt keeps its original line breaks. If no pair qualifies,
only the original prompt is sent. Quoted text remains user-supplied input.

The calling application is the only writer for external history. For
example, h-mesh resolves agent identity, workspace and authorized context,
reads recent pairs from its own Redis store and passes them on stdin. The
caller correlates the run with its request and commits only the original
question and successful reply. It owns ordering, retries, expiry and
deletion. It should never prepend a second transcript or use native resume
with this request. This interface works without an HTTP service.

## File behavior

- Names are opaque, nonblank strings. Control characters, `.` and `..` are
  rejected. The URL-encoded name is limited to 225 bytes. Slashes and percent
  signs are encoded. A name cannot select a filesystem path.
- Use a private local filesystem with POSIX file locks and atomic rename.
  Session directories use mode 0700 and files use 0600. The store rejects
  symlinks, shared files and unsafe permissions. REST scopes and local
  names have separate directories.
- A per-session lock covers reading, inference and commit. Independent
  conversations proceed concurrently. Forget fails if another process owns
  the lock. A small lock file remains so all processes keep using the same
  lock. Stop submitting work before deleting a conversation.
- Each commit copies the existing file to a private temporary file, adds one
  pair, syncs it and atomically replaces the transcript. Allow space for a
  second copy. Read and write work grows with retained history. A crash can
  leave a private scratch file, which the next locked access removes.
- A missing name starts fresh. Unreadable or malformed history fails with
  `history_unavailable` before execution. Repair or move the file before
  retrying. Failed and cancelled turns add no pair. If inference succeeds
  but persistence cannot be confirmed, `storage_failed` preserves
  `vendor_status`, the answer and reported usage in the JSON result. Check
  the session before retrying any operation with side effects.

## Reading saved history in bounded pages

Applications can read committed exchanges from an existing session without
migrating the JSONL transcript (`sessions.history_page`). Display pagination is
independent of model recall limits (`history_turns`, `history_age`,
`history_budget_bytes`) and never exposes injected history prompts, streaming
drafts, tool payloads or usage records.

- **Committed fields only**: each returned item contains `run_id`, `prompt`,
  `response` and UTC `completed_at` in chronological (oldest-first) order
  within the page.
- **Bounds**: default `limit` is `20` (allowed `1`–`100`) and default
  `max_bytes` is `262,144` bytes (`256 KiB`, allowed `1`–`1,048,576` bytes).
  A single exchange larger than `max_bytes` (up to the `4 MiB` single-row
  limit) is returned alone as a one-item page so pagination always makes
  forward progress instead of stalling. A selected single exchange exceeding
  `4 MiB` raises `ExchangeTooLargeError` (HTTP `413 exchange_too_large`), while
  newer pages that fit before it remain readable.
- **Keyset cursors**: when older exchanges exist (`has_more: true`),
  `next_cursor` is an opaque base64url keyset token bound to the scope,
  session name, transcript's first committed line and the oldest returned
  exchange. Cursors stay valid across new appends and service restarts, and
  become stale if the session is forgotten and recreated or if used against a
  different session or scope.
- **Concurrent reads and errors**: reads open an immutable file snapshot
  without taking the per-session write lock, retrying automatically if a
  concurrent atomic commit replaces the file inode. Missing sessions raise
  `FileNotFoundError` (`404 not_found`), invalid or stale cursors raise
  `InvalidCursorError` (`400 invalid_cursor`, with `.stale`), invalid arguments
  raise `ValueError` (`400 invalid_request`), a selected row above `4 MiB`
  raises `ExchangeTooLargeError` (`413 exchange_too_large`), and unsafe files,
  corrupt JSONL or rows exceeding the `9 MiB` storage ceiling raise
  `PermissionError` or `HistoryUnavailableError` (`503 history_unavailable`).
