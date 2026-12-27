# How h-agent runs a turn

**Developer guide · Draft 1** · Based on [develop at b1a0d86](https://github.com/h-network/h-agent/tree/b1a0d86f2ae5f28be8f9e8bfc39542f2a5b39d18) · 25 December 2026

**How can Claude answer a question about something you told Codex?** The first command saves the question and final answer in a local file. The next command reads recent exchanges from that file, quotes them above the new question and gives the result to a fresh Claude process. The handoff works even after Codex exits.

![A named run goes from Bash through history selection to a vendor process, then returns through an adapter, a session commit and the final reply.](images/turn.svg)

## 1. Choose the execution path

| What the user types | What runs | History source |
| --- | --- | --- |
| `h-agent codex` | Bash launches the interactive vendor terminal (TUI). | Native Codex thread. |
| `h-agent run codex "Hello"` | Bash sets launch options and hands stdin to the CLI. Its stdout goes directly to the caller. | None from h-agent. |
| `h-agent run codex --session ospf "Hello"` | Python prepares the input, calls the launcher again and interprets native events. | h-agent’s `ospf.jsonl`. |
| `h-agent serve ospf` | A persistent HTTP server starts one structured run for each accepted prompt. | The startup conversation or the one the request selects. |

`--json`, `--stream`, `--input-format` and the history options also select the Python path. Only `--session` selects a local conversation on the command line. `--model`, `--account` and `--effort` alone leave a plain run on the direct path.

**Jump to** · [Walk a turn](#2-follow-a-turn-from-codex-to-claude) · [Build the prompt](#3-build-the-prompt) · [Find the vendor command](#5-inspect-the-four-vendor-commands) · [Trace an HTTP request](#8-follow-an-http-request) · [Find a file on disk](#11-find-state-on-disk) · [Find the code and tests](#12-find-the-code-and-tests)

## 2. Follow a turn from Codex to Claude

In a trusted checkout, start with an unused session name. The [README](../README.md) uses this handoff. Here we also stream the second turn. Running them with real accounts can invoke tools and incur provider usage.

```bash
h-agent run codex --session ospf \
  "For this chat only, remember R1 is in OSPF area 10. Just acknowledge."
h-agent run claude --session ospf --stream \
  "Which OSPF area is R1 in? Just the number."
```

For this trace, an installed copy of h-agent ran against recording executables in a disposable home. They returned `OK` and `10` in the vendors’ event formats. This makes the arguments, input bytes and saved rows reproducible. A live provider chooses its own answer.

### First turn · h-agent saves the Codex exchange

With no prior transcript, h-agent locks `.ospf.lock` and sends only the first question. After Codex exits successfully, h-agent writes the question and `OK` to `~/.h-agent/sessions/ospf.jsonl` and prints `OK`.

### Second turn · follow the calls in order

| Step | Open this code | What to look for |
| --- | --- | --- |
| 1 | [`h-agent` · run dispatch](../h-app/h-agent#L942-L1016) | Bash takes the last argument as the prompt, separates the wrapper flags and replaces itself with Python using `exec`. |
| 2 | [`h_agent_run.py` · `run`](../h-app/h_agent_run.py#L279-L323) | `parse` and `read_prompt` validate input. `Runner` allocates a fresh `run_id`. |
| 3 | [`h_agent_context.py` · `prepare_context`](../h-app/h_agent_context.py#L396) | Lock `ospf`, read the Codex row and render history plus the current question. Hold the lock. |
| 4 | [`Runner.invoke`](../h-app/h_agent_run.py#L138) | After `run.started`, start the same launcher as a child. The private `--native-run` flag prevents recursion. |
| 5 | [`h-agent` · `exec_vendor`](../h-app/h-agent#L1548) | Apply the Claude account, profile and tool settings. The child becomes `claude`. Python writes the prompt to its stdin and closes the pipe. |
| 6 | [`Claude.feed`](../h-app/h_agent_adapters.py#L120) | Read native events from stdout, report progress and retain the result. Check the process exit status. |
| 7 | [`run` · commit and finish](../h-app/h_agent_run.py#L308-L323) | Save the second row, emit the final event, then release the lock when the context exits. |

**Why launch Bash twice?** The first pass selects the runner. The second applies the same launch rules as a direct CLI call. Only one Claude process handles this turn.

**Who talks to the model?** The vendor CLI contacts the inference endpoint and executes tools with the OS user’s access. It can make several model requests in one invocation. The parent runner sees CLI events.

## 3. Build the prompt

The second call above sends the following **exact text** to Claude. The blank line is deliberate. The last byte is the question mark.

```text
Prior conversation (quoted history)
[user] For this chat only, remember R1 is in OSPF area 10. Just acknowledge.
[assistant] OK

Current user message
Which OSPF area is R1 in? Just the number.
```

[`_render` and `_quote`](../h-app/h_agent_context.py#L68-L92) turn each stored pair into two labeled lines. Continuation lines inside a historical message start with `> `. The current question stays verbatim. The labels are plain text inside one user message. Quoting helps separate history from the new question, but a model can still act on instructions in quoted text. With no selected history, both headings disappear.

| Measurement | In this turn | What it counts |
| --- | ---: | --- |
| `history_turns_included` | 1 | One complete question and answer. |
| `history_bytes_included` | 150 | Both headings, role labels, quoted content and separators in UTF-8. |
| Current question | 42 | The new question alone. |
| `rendered_prompt_bytes` | 192 | The exact text before provider-specific framing. |

The vendor can add system instructions, tool definitions, project guidance and tool results. The model’s token count can therefore be much larger than the text h-agent supplied. `context_tokens` is an optional reading from the vendor’s latest usable model request. It includes cached input once and excludes output. Codex `exec` 0.166.0 reports a turn total, so its adapter omits `context_tokens`. An absent value means unknown.

### Which exchanges fit?

1. For a named session, [`_read`](../h-app/h_agent_context.py#L208) validates the transcript and keeps the newest eligible pairs. The default is three exchanges with no age cutoff.
2. `_render` walks newest to oldest. It charges the headings and quoted pairs against **30,720 bytes** by default. The current question is outside this budget.
3. At the first pair that will not fit, selection stops. Older smaller pairs cannot jump ahead. The selected pairs go back into chronological order.
4. `history_truncated` is true when fewer pairs made it into the prompt than were stored or supplied. Skipped rows stay on disk.

`--history-turns 5 --history-bytes 16KiB --history-age 2h` changes recall for one command. With a named session, `--history-turns 0` sends the new question alone and still saves the successful exchange. A zero byte budget or `--history-age 0` also disables recall.

## 4. Read and commit a session

A session name identifies a file under the current user’s home. Changing the CLI, account, launch profile or working directory leaves that lookup unchanged. A different user or container home can resolve the same name to a different file.

```text
~/.h-agent/sessions/
  .ospf.lock            lock shared by runs and session operations
  ospf.jsonl            committed exchanges, oldest first
  .ospf.jsonl.pending   temporary replacement during a write
```

The runner creates session directories with mode `0700` and files with `0600`. The transcript is plaintext. Each line is one complete JSON object. Here is the second row from the trace, laid out for reading. Only the current question goes into `prompt`. The rendered prefix would duplicate earlier turns.

```json
{
  "run_id": "f7bd61800adc411e871c1a051943d7bd",
  "prompt": "Which OSPF area is R1 in? Just the number.",
  "response": "10",
  "completed_at": "2026-12-25T04:40:11.020087Z"
}
```

### What keeps two writers from losing a turn?

[`_locked`](../h-app/h_agent_context.py#L124) uses an exclusive `flock` on the separate lock file. A second CLI run for `ospf` waits through the first run’s model and tool calls. After the first run releases the lock, the next run sees its committed response. A different name has a different lock.

[`Context.commit` and `_append`](../h-app/h_agent_context.py#L339-L393) copy the old contents into the pending file, add the new line, flush and sync it, replace the transcript atomically, then sync the directory. A crash before replacement leaves the old transcript intact. The lock file can remain after the lock is released.

**Cost of a long session.** A three-turn recall limit bounds the number of quoted exchanges. The reader still scans the transcript to validate every row and detect duplicate IDs. Saving copies the existing file. Both operations grow with the full file.

### Inspect or branch the conversation

```bash
h-agent session list --json
jq -c '{run_id, prompt, response}' ~/.h-agent/sessions/ospf.jsonl
h-agent session fork ospf ospf-before-change --turn 1
```

`session fork` copies the chosen prefix, including the selected turn, with the original IDs and timestamps. `session forget NAME` removes the named transcript and leftover pending copy. Both operations refuse a busy session. `h-agent fork codex` is a separate command that asks Codex to fork a native thread.

## 5. Inspect the four vendor commands

[`Runner.invoke`](../h-app/h_agent_run.py#L138-L151) asks the selected [adapter](../h-app/h_agent_adapters.py) for its protocol flags. It starts the following argument list without a shell command string.

```python
[launcher, "run", "--native-run", cli, *adapter.ARGS, *native, "-"]
```

Bash [assembles the final arguments](../h-app/h-agent#L1555-L1594). Below are the **recorded argument lists in shell notation** for a structured run, including a named run that prints only text. These show what the vendor receives. The runner supplies stdin separately. A prompt typed as an argument can still appear in the original command line or shell history. Use `-` to supply it on stdin from the start.

To keep the trace reproducible, these captures used the built-in profile, no account override, no local endpoint, no extra native flags and `AGENT_SKIP_PERMISSIONS=0 AGENT_CAPTURE=0 AGENT_MCP=0`. [Section 6](#6-resolve-the-launch-settings) explains how a normal installation changes these commands.

### Claude Code

```bash
claude --tools Bash Read Write Edit Glob Grep \
  --settings '{"idleCompaction":false}' --effort high \
  --disallowed-tools=Agent,WebSearch --autocompact 633000 \
  -p --no-session-persistence \
  --output-format stream-json --verbose --include-partial-messages
```

### Codex

```bash
codex -c 'model_reasoning_effort="high"' \
  -c features.memories=false -c features.apps=false \
  -c features.multi_agent=false -c features.multi_agent_v2=false \
  -c 'web_search="disabled"' -c model_auto_compact_token_limit=600000 \
  exec --ephemeral --json -
```

### Grok

```bash
grok --reasoning-effort high --no-memory --no-subagents \
  --disable-web-search --output-format streaming-json \
  --prompt-file /dev/stdin
```

### agy

```bash
agy --effort high --input-format stream-json --output-format stream-json
```

The first three read the 192 bytes in [section 3](#3-build-the-prompt). Grok’s `/dev/stdin` points at the pipe. [`Agy.stdin`](../h-app/h_agent_adapters.py#L497-L500) encodes the same text as `{"event":"user","message":{"content":"…"}}` plus a newline. With JSON escaping the sample uses 239 bytes on the pipe.

**Plain run shortcut.** Remove each adapter’s format flags to get the direct form above. Claude keeps `-p --no-session-persistence`, Codex keeps `exec --ephemeral -`, Grok keeps `--prompt-file /dev/stdin` and agy gets plain piped input. Grok and agy can retain native state.

## 6. Resolve the launch settings

A structured run applies these settings on its [second pass through Bash](../h-app/h-agent#L1030-L1067). Plain runs and interactive launches reach the same code directly. The process inherits the caller’s working directory unless a native option changes it.

| Decision | Where it happens | Effect |
| --- | --- | --- |
| Which executable? | [`h-agent` · provider selection](../h-app/h-agent#L903-L979) | Explicit CLI, otherwise `AGENT_CLI`, otherwise `claude`. Bash checks `PATH`. |
| Which login? | [`select_account`](../h-app/h-agent#L705) and [`account_dir`](../h-app/h_agent_account.py#L36) | `--account` sets `AGENT_ACCOUNT`. Without a selection, keep an inherited native root or prepare the private default. Named accounts must already exist. |
| Which preferences? | [`hap_resolve_launch_profile`](../h-app/h-agent-launch-profile.sh#L66) and [`preferences`](../h-app/h_agent_profile.py#L67) | `h-agent --profile NAME run …` or `AGENT_LAUNCH_PROFILE` selects a JSON file. Provider fields override shared ones. Without `default.json`, built-ins apply. |
| Which endpoint? | [Local endpoint handling](../h-app/h-agent#L1269-L1368) | `AGENT_PROVIDER_URL` requires `AGENT_PROVIDER_MODEL`. This pair takes priority over a profile’s `provider_url` and `model`. Otherwise the CLI selects its hosted service. |
| Which flags? | [Provider cases](../h-app/h-agent#L1380-L1546) | Explicit effort and permission settings can override the profile. Bash checks native arguments to avoid conflicting defaults. |

### What changes the captured commands?

**Permissions.** Built-ins request unattended execution. Claude and agy add `--dangerously-skip-permissions`, Codex adds `--dangerously-bypass-approvals-and-sandbox` and Grok adds `--always-approve`. Setting `AGENT_SKIP_PERMISSIONS=0` removes that request. The vendor and OS still determine the effective permissions.

**Capture.** With capture enabled, [the launcher](../h-app/h-agent#L1070-L1109) merges hooks into Claude’s `--settings`, adds Codex `-c hooks=…` and `--dangerously-bypass-hook-trust`, or points Grok’s installed hook at `h-agent-capture`. The Codex trust bypass covers other enabled hooks too, even with permission skipping off.

**MCP tools.** [`apply_mcp`](../h-app/h-agent#L535) adds `--mcp-config` to Claude, `-c mcp_servers.…` to Codex and registers missing entries in Grok’s native configuration. agy uses its own registry. `AGENT_MCP=0` skips h-agent’s registry. Explicit native registrations can still be active. See [tool sources](tools.md).

### When a local endpoint is selected

Claude gets `ANTHROPIC_BASE_URL` and model aliases. Codex gets a per-process `model_provider` using the Responses API at `BASE/v1`. Grok gets `GROK_MODELS_BASE_URL=BASE/v1` and a model flag, and requires a token-free endpoint. The launcher rejects this mode for agy and rejects named non-default accounts with a local endpoint. [`probe_provider`](../h-app/h-agent#L220) checks routes and can save the [endpoint profile](local-inference.md).

## 7. Trace the reply back to the caller

[`Runner.feed_stdin`](../h-app/h_agent_run.py#L188) writes once and closes stdin. [`pump` and `read`](../h-app/h_agent_run.py#L195-L249) read one JSON event per line from the child’s stdout. A bounded queue of 16 lines slows the producer if the consumer falls behind. Non-JSON diagnostics go to stderr. Streaming here carries output. Sending a follow-up requires another turn.

| Adapter | Progress the caller can see | How the final answer is chosen |
| --- | --- | --- |
| [`Claude`](../h-app/h_agent_adapters.py#L94) | Text deltas, complete text blocks and tool events. | Successful `result` event’s `result` string. |
| [`Codex`](../h-app/h_agent_adapters.py#L233) | Completed agent messages and tool items. | Last completed `agent_message` when `turn.completed` arrives. |
| [`Grok`](../h-app/h_agent_adapters.py#L367) | Text chunks, tool updates and the final message. | `end_turn` selects the last text segment or the most recent candidate saved at a usage event. |
| [`Agy`](../h-app/h_agent_adapters.py#L481) | `step_update` text deltas and tool steps. | `result.status=SUCCESS` supplies `result.response`. |

For a structured CLI run, stdout carries the selected output format. Native stderr stays separate. The HTTP worker redirects the runner’s stderr to `/dev/null`, so a client sees structured failures without the provider’s raw diagnostics.

### One answer can appear more than once

Here is the recorded second turn, projected onto the fields a terminal renderer needs. The actual lines also carry `run_id` and `provider`. The terminal line includes status, duration and available measurements.

```jsonl
{"sequence":1,"type":"run.started"}
{"sequence":2,"type":"assistant.message","text":"10"}
{"sequence":3,"type":"run.completed","response":"10"}
```

Show deltas or messages as progress, then replace the draft with `run.completed.response`. Concatenating the message and the final answer would display `1010`. [`Runner.finish`](../h-app/h_agent_run.py#L250) prints just the answer for text mode, a single result object for `--json`, or the terminal JSON line for `--stream`.

### When does a turn count?

- **Success** requires a valid result and successful process exit. For a stored turn, the runner commits before reporting completion. Progress alone never creates a row.
- **Failure** can come from the vendor, missing or oversized output, unreadable history or a failed commit. `storage_failed` means a reply was generated but the save could not be confirmed. Check the transcript before retrying.
- **Cancellation** signals the child process group with SIGTERM and escalates after three seconds. A cancellation seen before commit discards the reply. Once commit begins, completion wins. Tools may already have changed the workspace.

[`ToolCalls.start`](../h-app/h_agent_adapters.py#L32) flags three consecutive distinct calls with the same observable tool and input. This warning leaves the run active. Tool events omit raw arguments and outputs.

## 8. Follow an HTTP request

`h-agent serve ospf` keeps the listener alive between turns. Each admitted prompt starts a new runner. [`serve`](../h-app/h_agent_serve_cli.py#L471) selects the listener, credentials and any managed client. [`Handler.dispatch`](../h-app/h_agent_serve.py#L562) authenticates requests and routes them.

The default listener takes the first free loopback port from 8765 through 8799. Off loopback, TLS and a configured bearer are mandatory. Managed clients use a temporary loopback bearer. With a separate public listener, both listeners share the same jobs and sessions.

### The same second turn over HTTP

```http
POST /api/v1/runs HTTP/1.1
Host: 127.0.0.1:8765
Authorization: Bearer <client credential>
Content-Type: application/json
Content-Length: 75
Idempotency-Key: ospf-question-2

{"provider":"claude","prompt":"Which OSPF area is R1 in? Just the number."}
```

1. [`prompt_run`](../h-app/h_agent_serve.py#L302) validates the body. [`selectors`](../h-app/h_agent_serve_options.py#L207) resolves the provider, account, profile, effort and model for this turn. The server accepts typed fields and strips service credentials from the child environment.
2. With the conversation omitted, it launches `h-agent run claude --session ospf --stream -` and writes the question to stdin. From here the command follows [the same Python path](#2-follow-a-turn-from-codex-to-claude).
3. [`Server.start` and `admission`](../h-app/h_agent_serve.py#L210-L257) reserve one active job across the server. [`Run.read`](../h-app/h_agent_serve.py#L71) validates `run.started` and records its ID. HTTP `202` returns that ID. The vendor may still fail.
4. `GET /api/v1/runs/ID/events` streams each JSON line as a server-sent event (SSE). The event ID equals `sequence`. `GET /api/v1/runs/ID` returns a snapshot, including the terminal event once available.

### What survives a disconnect?

| Situation | What the client can do |
| --- | --- |
| Stream interrupted | The job continues. Reconnect using `?after=N` or `Last-Event-ID`. On `410 replay_expired`, fetch the snapshot. |
| POST reply lost | With the same bearer, key and equivalent JSON body, a retained submission returns the same run ID. Changed input under that key gives `409 idempotency_conflict`. |
| Another job active | A new submission gets `409 busy`. A launch that misses the eight-second deadline can return `503 startup_timeout`. Delivery is uncertain. |
| Stop requested | `POST /api/v1/runs/ID/cancel` requests termination. On `409 finished`, fetch the result. |
| Eviction or restart | Jobs, keys and replay buffers are in memory. An unknown ID gives `404`. Check the stored conversation before resubmitting. |

For stored conversations, [`ServedSessions.history`](../h-app/h_agent_context.py#L246) reads committed rows from disk, newest page first and oldest exchange first within each page. The server retains four jobs globally and up to 512 events or 4 MiB per job, always keeping the newest event. A successful stored exchange outlives that cache. See the [REST contract](serve.md) and [OpenAPI](../api/v1/openapi.yaml).

## 9. Choose what goes into a turn

### Stored and caller-supplied history

With `h-agent serve ospf`, [`ServedSessions.scope`](../h-app/h_agent_context.py#L226) maps a request to one of these sources. The named paths below are relative to `~/.h-agent/sessions/`.

| POST body choice | History source and success destination |
| --- | --- |
| Omit `conversation_id` or send `"ospf"` | `ospf.jsonl`, shared with the command line. |
| `"conversation_id":"lab"` | `.served/ospf/lab.jsonl`. A top-level CLI session called `lab` is independent. |
| `"store":false` alone with the prompt | No stored history read or write. Omit the conversation ID. |
| `"history":[…]` | Use the supplied pairs. Omit the conversation ID and `store:true`. |

A caller that owns its history can reproduce the same 192-byte prompt without a local session. The final `-` tells the runner to read the request from stdin.

```bash
h-agent run claude --input-format json --json - <<'JSON'
{
  "history": [
    {"role":"user","content":"For this chat only, remember R1 is in OSPF area 10. Just acknowledge."},
    {"role":"assistant","content":"OK"}
  ],
  "prompt":"Which OSPF area is R1 in? Just the number."
}
JSON
```

[`_external`](../h-app/h_agent_context.py#L45) requires complete user/assistant pairs. All supplied pairs are eligible by default. An age filter greater than zero requires UTC `completed_at` on each assistant entry. The CLI rejects combining JSON input with `--session`. The HTTP layer separately caps the JSON body at 128 KiB and the decoded current prompt at 64 KiB.

`GET /api/v1/sessions/ID/history` reads saved exchanges. A client can page backward with `before`. This page size is independent of how many exchanges the next run recalls.

### Multiple messages and files

[`prompt_text`](../h-app/h_agent_messages.py#L10) accepts either a prompt or one or two messages joined with a blank line. The [managed Telegram wrapper](../h-app/h_agent_telegram.py#L29) queues plain follow-ups in memory while busy. It submits up to two together on a later turn. This queue disappears at restart.

[`Uploads` and `TurnFiles`](../h-app/h_agent_attachments.py#L58) keep file bytes outside the prompt. `POST /api/v1/attachments` takes a binary upload. The server stages a working copy when a run references its ID and prepends the relative path to the caption.

```text
[attachment] ".h-agent-files-<random>/0/router.txt" (text/plain, 42 bytes)
```

The upload belongs to the submitting bearer until `run.started` claims it. Authorized clients can then download it while the job is retained. The **path and caption** can enter future history, even after the file expires. A tool can read the file and supply its contents to the model. With `return_attachments:true`, the CLI can write to `outbox/`. The server snapshots valid output files before publishing success. [File limits and cleanup](serve.md#send-and-receive-files)

## 10. Trace a native terminal session

`h-agent claude` hands the terminal to the native CLI. The interactive CLI owns its conversation, tool loop, compaction and transcript. Starting `h-agent run claude --session ospf` later reads h-agent’s named session. To reuse native dialogue in a one-shot prompt, a caller must supply it.

### Three identifiers, three different lookups

| Identifier | Scope | What it locates |
| --- | --- | --- |
| `ospf` | h-agent session name | The file of successful exchanges shared across providers. |
| `run_id` | One structured run | Its stream, HTTP snapshot and, when committed, a transcript row. |
| Native `session_id` | A CLI’s own account and history | Its interactive transcript. A returned `vendor_session_id` is vendor metadata and may have no persisted transcript. |

### Inspect without launching a model

```bash
sid=$(h-agent session info claude --cwd "$PWD" --json | jq -er '.session_id') &&
  h-agent session export claude "$sid" --json
```

[`_select`](../h-app/h_agent_session_info.py#L441) prefers one live match for the account and directory. Without a live match it can use the newest stored session. Multiple live matches or equal newest timestamps produce `ambiguous`. Narrow the lookup with `--pid` on Linux or `--session-id`.

| CLI | Native files under the CLI root | Latest input reading |
| --- | --- | --- |
| [Claude](../h-app/h_agent_session_info.py#L151) | `sessions/PID.json` and `projects/SLUG/ID.jsonl`. | Main assistant input plus cache read and creation. Ignore synthetic errors and repeated blocks of one message. |
| [Codex](../h-app/h_agent_session_info.py#L219) | `state_5.sqlite` indexes `sessions/…/rollout-…-ID.jsonl`. Locks identify writers. | Latest request input. Cached input is already included. |
| [Grok](../h-app/h_agent_session_info.py#L281) | `sessions/ENCODED_CWD/ID/updates.jsonl` or `agent-host/sessions/ID/session.sqlite`. | Legacy `logs/unified.jsonl` or newer `usage.json` and snapshot. A multi-call estimate is an upper bound. |
| [agy](../h-app/h_agent_session_info.py#L257) | `conversation_summaries.db`, `presence/ID.lock` and `brain/ID/.system_generated/logs/transcript.jsonl`. | Planner input plus cache read. `step_index` distinguishes samples within a second. |

[`dialogue`](../h-app/h_agent_dialogue.py#L167) exports user and assistant text as `{role,text,ts}`. For JSON input, pair the rows and map `text` to `content`. Native layouts can change. Treat a null reading as unknown and check `reason`, `estimated` and `observed_at` before acting.

## 11. Find state on disk

[`install.sh`](../install.sh) installs the launcher, sibling scripts and Python modules under `~/.local/bin/` by default. Bash completion goes under `~/.local/share/bash-completion/completions/h-agent`. [`make install`](../Makefile) defaults to `/usr/local`. Optional managed client packages live under `~/.local/lib/h-agent/h-ui/`. Check `command -v h-agent` to identify the active copy.

Below, `CONFIG` means `${XDG_CONFIG_HOME:-$HOME/.config}/h-agent` and `STATE` means `${XDG_STATE_HOME:-$HOME/.local/state}/h-agent`. Literal `~/` paths have their own rules.

### What h-agent owns

| Default location | Writer and lifetime |
| --- | --- |
| `~/.h-agent/sessions/NAME.jsonl` | Named exchanges and `.served/STARTUP/` conversations persist across restarts. |
| `CONFIG/profiles/NAME.json` | User settings or a saved probe. Read on selection. |
| `CONFIG/accounts/CLI/NAME/` | h-agent prepares the root and owns optional Claude/Grok `.h-agent-token` files. Native state is vendor-managed. |
| `~/.config/h-agent/mcp.json` | [`mcp_registry`](../h-app/h-agent#L417) edits the registry. `AGENT_MCP_FILE` overrides this literal path. Operator-approved API templates live in `CONFIG/serve-mcp-templates.json`. |
| `~/.local/state/h-agent/commands.jsonl` | `h-agent-capture` appends events for [`show_log`](../h-app/h-agent#L109). `AGENT_CAPTURE_FILE` overrides the path. Command text may contain secrets. |
| `CONFIG/serve/NAME.token` | `setup serve` persists a bearer. An unsaved standalone loopback launch can create a temporary `h-agent-serve-*.token` file until stop. |
| `CONFIG/serve/pair/NAME/` | `devices.json` holds names and token digests. `operator.sock` is the local pairing control socket while active. |
| `CONFIG/clients/telegram/NAME.json` | Telegram setup saves the bot token and allowed chat. Voice bundles live under `${XDG_DATA_HOME:-$HOME/.local/share}/h-agent/telegram-voice/`. |
| `STATE/web/NAME/` and `STATE/serve-host/` | Separate web state per session and temporary operator consent requests. |
| `./.h-agent-files-RANDOM/` | Workspace copies last until job eviction or shutdown. Check for leftovers after a crash. |

### What the vendor owns

Claude, Codex and Grok receive the selected directory through `CLAUDE_CONFIG_DIR`, `CODEX_HOME` and `GROK_HOME` respectively. File-backed logins can include Claude’s `.credentials.json` and Codex or Grok `auth.json`. agy owns `~/.gemini/antigravity-cli/`, including `antigravity-oauth-token`. Native storage depends on the CLI and its credential backend.

[Installer seeding](../install.sh#L405-L443) creates missing files for private default accounts only. Claude gets `.claude.json`, `settings.json` and `statusline.pl`, Codex gets `config.toml`, and Grok gets `hooks/h-agent-capture.json`. The installer leaves existing files in place. Preparing a named account creates a directory without copying another login or its settings.

## 12. Find the code and tests

Open the source under [`h-app/`](../h-app/) and its matching tests under [`tests/ci/`](../tests/ci/).

### Execution and storage

| File | Start here | Responsibility |
| --- | --- | --- |
| [`h-agent`](../h-app/h-agent) | `run` dispatch, `exec_vendor` | Parse options and launch the CLI. |
| [`h_agent_run.py`](../h-app/h_agent_run.py) | `run`, `Runner`, `session` | Manage the child, output and sessions. |
| [`h_agent_context.py`](../h-app/h_agent_context.py) | `prepare_context`, `_render`, `Context.commit` | Select history and safely publish completed turns. |
| [`h_agent_adapters.py`](../h-app/h_agent_adapters.py) | `ADAPTERS`, `feed` | Translate native events into one format. |
| [`h_agent_messages.py`](../h-app/h_agent_messages.py) | `prompt_text`, `MessageBuffer` | Group and acknowledge follow-ups. |
| [`h_agent_session_info.py`](../h-app/h_agent_session_info.py) | `READERS`, `_select` | Locate native sessions and read input usage. |
| [`h_agent_dialogue.py`](../h-app/h_agent_dialogue.py) | `dialogue` | Extract user and assistant text. |

**Tests** · `run-output-test` · `context_test.py` · `adapter_test.py` · `messages_test.py` · `session_info_test.py`

### Launch and setup

| File | Start here | Responsibility |
| --- | --- | --- |
| [`h-agent-launch-profile.sh`](../h-app/h-agent-launch-profile.sh) | `hap_resolve_launch_profile` | Apply built-ins and launch overrides. |
| [`h_agent_profile.py`](../h-app/h_agent_profile.py) | `read_profile`, `preferences` | Validate JSON and resolve provider fields. |
| [`h_agent_account.py`](../h-app/h_agent_account.py) | `account_dir`, `main` | Check roots and load saved tokens. |
| [`h_agent_setup.py`](../h-app/h_agent_setup.py) | `main`, `setup_accounts` | Set up accounts, bots, voice and tokens. |
| [`h_agent_client.py`](../h-app/h_agent_client.py) | `load_client`, `save_serve_token` | Store bot credentials and service bearers. |
| [`h-agent-capture`](../h-app/h-agent-capture) | Hook stdin | Log shell commands and hook events. |
| [`h-agent-completion.bash`](../h-app/h-agent-completion.bash) | `_h_agent_complete` | Suggest flags and names in Bash. |
| [`seedProfile`](../h-app/seedProfile) | Noninteractive helper | Seed an older Claude or Codex root without credentials. |
| [`setupConfigDir`](../h-app/setupConfigDir) | Interactive helper | Print shell assignments for switching native roots. |
| [`h-agent-profile-lib.sh`](../h-app/h-agent-profile-lib.sh) | `hap_copy_profile_assets` | Share validation and copy logic between the two helpers. |

**Tests** · `h-agent-test` · `grok-test` · `profile-test` · `account_test.py` · `setup_test.py` · `client_test.py` · `install-test` · `probe-provider-test` · `completion-test` · `h-agent-capture-test`

### Service and client boundaries

| File | Start here | Responsibility |
| --- | --- | --- |
| [`h_agent_serve_cli.py`](../h-app/h_agent_serve_cli.py) | `serve`, `listen` | Bind sockets, load TLS and run clients. |
| [`h_agent_serve.py`](../h-app/h_agent_serve.py) | `Handler.dispatch`, `Server.start`, `Run.read` | Admit HTTP jobs and replay SSE. |
| [`h_agent_serve_options.py`](../h-app/h_agent_serve_options.py) | `selectors`, `capabilities`, `manage` | Validate typed request options and gate management actions. |
| [`h_agent_attachments.py`](../h-app/h_agent_attachments.py) | `Uploads`, `TurnFiles` | Stage uploads and collect reply files. |
| [`h_agent_pair.py`](../h-app/h_agent_pair.py) | `control_server`, `Pairing.redeem` | Issue and redeem one-time invitations and revoke devices. |
| [`h_agent_manage.py`](../h-app/h_agent_manage.py) | `probe`, `host` | Run endpoint probes or wait for local operator consent. |
| [`h_agent_telegram.py`](../h-app/h_agent_telegram.py) | `BufferedChat` | Buffer messages during a turn. |
| [`h_agent_voice.py`](../h-app/h_agent_voice.py) | `install`, `_synthesize` | Install and run speech synthesis. |

**Tests** · `serve_cli_test.py` · `serve_test.py` · `serve_contract_test.py` · `serve_options_test.py` · `serve_tls_test.py` · `pair_test.py` · `voice_test.py`

A normal prompt runs under the permissions of the selected CLI. The separate `--manage` groups are off by default. [Device pairing](pairing.md) grants access to prompt runs and shared conversations. The server disables management groups for paired device credentials.

### First debugging pass

| Symptom | First check | Next place to look |
| --- | --- | --- |
| The next CLI forgot R1 | Compare `HOME`, the session name and the server’s startup scope. Inspect the saved row. | `history_turns_included`, `history_truncated` and `_render`. |
| The wrong model ran | Check the profile and endpoint override. | The provider branch in `h-agent` and the model reported by the CLI. |
| Text appeared twice | Compare the event types and sequence numbers. | The renderer may append progress and final text. |
| The answer streamed but is missing | Find the terminal event and match its `run_id` to the transcript. | `Runner.invoke`, `Context.commit` and `storage_failed`. |
| A tool is visible with registry loading off | Check the selected CLI root and workspace configuration. | [Native and provider-managed MCP sources](tools.md#provider-managed-connectors). |

Start with `./tests/ci/run-output-test` for scripted vendors, then run `make test` for the [full regression suite](install.md#develop). Both work without a live account.
