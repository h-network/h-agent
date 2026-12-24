# Run h-agent over REST and server-sent events

One `h-agent serve` process runs in one working directory. It can switch
CLIs between turns and keep several conversations. **The primary bearer grants
access to the entire served agent.** It can submit prompts, read and delete
conversations and use any enabled management operations. Use a separate
OS account and workspace for each trust boundary.

[First turn](#first-turn) · [Networking](#listening-address-and-port) · [Web UI](#local-web-ui) · [Telegram](#telegram-setup) · [Native pairing](pairing.md) · [API feature index](#cli-coverage) · [Events](#read-the-stream) ·
[History](#control-history) · [Management](#management) ·
[Recovery](#errors-and-recovery) · [OpenAPI 3.1](../api/v1/openapi.yaml)

## First turn

[Install h-agent](install.md#install) and [sign in](profiles.md#vendor-accounts)
to a provider. The examples below use Codex. Replace `codex` with `claude`,
`grok` or `agy` to choose another. The inline `AGENT_CLI` setting lasts for
one launch. The final argument, `research`, names the conversation.

In the first terminal, start in a trusted Git repository. This example
disables command capture and omits the launcher's unattended flags.
[Check the vendor's permissions](cli.md#permissions) too. The seeded
Codex configuration grants full access.

```bash
AGENT_CLI=codex AGENT_SKIP_PERMISSIONS=0 AGENT_CAPTURE=0 h-agent serve --port 8765 research
```

On a fresh setup, read the address and temporary token file path from
stderr. If you already ran `h-agent setup serve research`, use the
[saved file](#https-and-persistent-credentials) instead. If port 8765 is
busy, omit `--port 8765` and update `base` below to the printed address.
In a second terminal on the same host or inside the same container,
use Bash, curl and jq. Enter the file path at the prompt. Keep shell tracing off.

```bash
base=http://127.0.0.1:8765
read -r -p 'Token file path: ' token_file
agent_api() {
  local path=$1
  shift
  curl -q --noproxy '*' -fsS -H "@-" "$@" "$base/api/v1$path" <<EOF
Authorization: Bearer $(cat "$token_file")
EOF
}
curl -q --noproxy '*' -fsS "$base/healthz"
agent_api /capabilities | jq .
job=$(agent_api /runs -H 'Content-Type: application/json' \
  --data '{"prompt":"What is OSPF?"}') &&
  id=$(jq -er '.run_id' <<<"$job") &&
  agent_api "/runs/$id/events" -N &&
  agent_api "/runs/$id" | jq .result
```

`GET /healthz` returns `{"ok":true}` without authentication. It says
nothing about provider availability. Other paths below start at `/api/v1`.
Except for [device pairing](pairing.md), send exactly one `Authorization: Bearer TOKEN` header. The function reads
it through stdin and disables curl's config and proxies. Use `--data-binary
@request.json` for a larger body. Stdin is already in use for the header.
For an error body, replace `-fsS` with `-sS -i` and check the status before
parsing JSON. Never follow redirects with credentials.

The generated file is mode 0600 and removed on orderly shutdown. To supply
a token instead, inject `H_AGENT_SERVE_TOKEN` through a private environment
at startup (at least 16 visible ASCII characters). Do not put credentials
in a URL, command argument, prompt, screenshot or debug trace. Stop with
Ctrl-C or SIGTERM. A running job receives cancellation. Restarting clears
the job cache. Committed conversations persist.

## Listening address and port

The default address is `127.0.0.1`. Each launch tries ports **8765 through
8799** in order and keeps the first successful bind. Start two agents on
an idle host and they use 8765 and 8766. Stop the first and the next
launch can reuse 8765. Session names do not reserve ports.

| Command | What it does |
| --- | --- |
| `h-agent serve ospf` | Select the first free port on loopback. |
| `h-agent serve --port 9001 ospf` | Require port 9001. A conflict stops startup. |
| `h-agent serve --port 0 ospf` | Let the OS assign an ephemeral port. |

Omitting `--port` skips only busy ports. An unavailable address, permission
error or exhausted range stops startup. The launcher prints the actual
address and port on stderr. Existing scripts that need the former ephemeral
default can pass `--port 0`.

### HTTPS and persistent credentials

Every address outside IPv4 loopback requires **both** a certificate and
a persistent bearer. Startup fails before binding if either is missing.
For a host, replace the example address with the interface to serve on.
Use a certificate covering the host name or IP your clients will use.

```sh
h-agent setup serve ospf &&
  AGENT_CLI=codex h-agent serve --bind 192.168.1.10 --port 8765 \
    --tls-cert /run/secrets/fullchain.pem --tls-key /run/secrets/privkey.pem ospf
```

- Setup creates `${XDG_CONFIG_HOME:-~/.config}/h-agent/serve/ospf.token`
  once and prints only its path. Keep the directory mode 0700 and file
  mode 0600. Repeating setup keeps the token. Use
  `h-agent setup serve ospf --rotate`, update clients securely and restart
  the service. Until restart, the old token still works.
- A nonempty `H_AGENT_SERVE_TOKEN` overrides the file, including after
  rotation. Without either source the standalone loopback API generates a
  temporary bearer. An unsafe or malformed saved file stops startup.
- Supply a PEM certificate chain (leaf first) and matching unencrypted
  PEM key. Keep the key private. TLS 1.2 or newer is required. Restart
  after renewing. The printed SHA-256 fingerprint covers the leaf
  certificate in DER form. Verify it out of band when pairing a pinned client.
- Use `https://` for REST and SSE. For a private CA, set
  `base=https://agent.example:8765` in the first-turn example, use the saved
  token file on the client and add `--cacert /path/to/ca.pem` to both curl
  commands. Never disable certificate verification.
- `--bind 0.0.0.0` listens on all IPv4 interfaces. Connect to a reachable
  address. Restrict ingress to trusted clients. Health checks are public.
  The primary bearer includes enabled management operations. The service
  has no browser CORS support or general request rate limit.

### Pair a native device

For the specific IP above, run `h-agent pair ospf` in a second terminal
while HTTPS is running. For a wildcard bind or a published port, supply
the reachable origin with `--url https://agent.example:8765`.
Scan the QR or enter the certificate
fingerprint, URL and one-time code manually. Only the pairing exchange
has a built-in attempt limit. [Device pairing](pairing.md) covers the
wire format, permissions, device listing and immediate revocation.

### Containers and managed clients

In one network namespace, keep the default loopback binding. With Docker
port publishing, select a fixed container port ahead of time. For example,
use an image with h-agent on PATH and mount a private configuration root
containing `h-agent/serve/ospf.token` owned by the container user. This
example publishes the API on the Docker host's loopback at port 9001.

```sh
docker run --rm -p 127.0.0.1:9001:8765 -e AGENT_CLI=codex \
  -v "$PWD/agent-config:/config" -e XDG_CONFIG_HOME=/config \
  -v "$PWD/tls:/run/tls:ro" IMAGE \
  h-agent serve --bind 0.0.0.0 --port 8765 \
    --tls-cert /run/tls/fullchain.pem --tls-key /run/tls/privkey.pem ospf
```

For LAN access, publish on the host's LAN address. Other containers on
the same Docker network may also be able to reach port 8765. A second
container can reuse 8765 internally with a different published port and
its own configuration.

Managed clients connect over HTTP on `127.0.0.1` with a fresh random
bearer for each launch. The default local client mode uses just that
credential and ignores any saved API token. An HTTPS listener, another bind address or an
explicit environment bearer causes the launcher to start a second,
ephemeral loopback listener for the client. The two listeners reject each
other's credentials and share conversations, jobs, streams and the busy
limit. Only the API port needs publishing. The launcher passes the private
URL and token in the child's environment. Processes running under the
same OS user can still read that user's files.

## Local web UI

Use Python 3.10+ and [install the web package](install.md#choose-an-interface)
once. With a checkout and existing vendor CLIs, you can also install from
the repository root with this command.

```sh
H_AGENT_INSTALL_URL="file://$PWD/h-app/h-agent" H_AGENT_INSTALL_CLIS=0 \
  H_AGENT_INSTALL_UI=web bash ./install.sh
```

In the workspace you want the agent to use, start the browser gateway.

```bash
AGENT_CLI=codex h-agent serve --client web ospf
```

The web install includes Telegram and three browser assets from the
same h-ui commit. It has a separate `<revision>-web/` directory, so a
later Telegram-only install keeps the web client available. For offline
installation, use the [snapshot below](#install-the-client). An absolute
`H_AGENT_UI_PATH` overrides installed packages for either client.

The gateway listens on `127.0.0.1:8787`. To choose another fixed browser
port, use `--web-bind 127.0.0.1:8788` or `--web-bind '[::1]:8788'`.
`--client webui` is an alias for `--client web`. Pick one client per launch.
The gateway stays on loopback even when you enable external HTTPS for
API consumers. The API's `--bind` and `--port` are independent of this
browser address. An occupied web port stops startup.

Once the gateway reports ready, h-agent prints the path to a private
mode-0600 file. Open the **URL inside that file** in a browser on the
same host. The link can be used once within 120 seconds. It gives the
browser a session with the gateway. Neither API bearer goes to the
browser. Keep the link out of logs, screenshots and shared terminals.
The file is removed after two minutes or when the service stops. Restart
to get another link. Client state lives in
`${XDG_STATE_HOME:-~/.local/state}/h-agent/web/SESSION`.

## Telegram setup

Use Python 3.10+ and a dedicated bot from [BotFather](https://t.me/BotFather).
**Only authorize a chat you trust to use the agent's tools and workspace.**
Use a separate OS account for each trust boundary. Telegram receives chat
messages even when inference runs locally.

### Install the client

A normal [online install](install.md#choose-an-interface) tries to install
h-ui. Skip this step if you already have Telegram or the web package.
With a checkout and existing vendor CLIs, run this from the repository root.

```sh
H_AGENT_INSTALL_URL="file://$PWD/h-app/h-agent" H_AGENT_INSTALL_CLIS=0 \
  H_AGENT_INSTALL_UI=1 bash ./install.sh
```

Online installs of `main` and `develop` follow the matching h-ui branch over
HTTPS. The installer stores the resolved package under
`$PREFIX/lib/h-agent/h-ui/<revision>/` and records the local selection in
`telegram.ref`. The default prefix is `~/.local`. Restart the client after
an upgrade. Set `H_AGENT_INSTALL_UI=1` to require success or `0` to skip it.
File-based installs, staging with `DESTDIR` and `H_AGENT_INSTALL_CLIS=0`
skip the optional download by default.

For an offline install, set `H_AGENT_UI_ARCHIVE` to a local `.tar.gz` of
[h-ui at 07563db](https://github.com/h-network/h-ui/tree/07563db20fd78baef672858fb25f1e47b26e7f97).
This installer checks the package contents against its fixed SHA-256 digest
for local archives and h-agent refs other than `main` or `develop`. An explicit
archive must pass verification unless UI installation is disabled.

`make install` installs h-agent only. At launch, a trusted absolute checkout
in `H_AGENT_UI_PATH` takes precedence over the bundled version. Without either,
the isolated Python interpreter uses its installed packages. The launcher
runs [`h_ui.surfaces.telegram`](https://github.com/h-network/h-ui/blob/07563db20fd78baef672858fb25f1e47b26e7f97/docs/TELEGRAM.md).
Existing bot pairings and h-agent session history continue to work after upgrading.

### Pair and launch

Stop other pollers for this bot first. From the directory where you want
the agent to run, configure a bot called `work` and start the `ospf` session.

```sh
h-agent setup telegram work &&
  AGENT_CLI=codex h-agent serve --client telegram:work ospf
```

1. Enter the token at the hidden terminal prompt. Setup verifies the bot
   with Telegram and displays its username.
2. Press Enter for automatic pairing. Open the one-time link in Telegram and
   press Start, or send the exact displayed `/start` command in the private
   chat within two minutes. Setup accepts only the matching private sender.
   [Polling](https://core.telegram.org/bots/api#getupdates) acknowledges
   pending updates through the pairing message. Disable any webhook before
   using polling. If you already know the chat ID, enter it instead to
   verify the private chat without polling.
3. Check the displayed bot and numeric chat ID. Answer `y` to save.
   Repeating setup asks before replacing an existing configuration.
   A failed check, cancellation or blank confirmation leaves it unchanged.

On subsequent launches, run just `AGENT_CLI=codex h-agent serve --client telegram:work ospf`.
Each bot has one allowed private chat. A saved file contains `bot_token`
and `allowed_chat_id` in plaintext at
`${XDG_CONFIG_HOME:-$HOME/.config}/h-agent/clients/telegram/NAME.json`.
Keep it private. Files require mode `0600` and the `clients` and
`telegram` directories require `0700`. Names are 1–128 ASCII letters,
digits, underscores, dots or hyphens. Start with a letter, digit or
underscore and avoid `..`. Omitting the name saves `default.json`.

| Selector | Source |
| --- | --- |
| `--client telegram:work` | Only `work.json`. A missing or unsafe file stops startup. |
| `--client telegram:default` | Only `default.json`, even with environment credentials. |
| `--client telegram` | Both `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_CHAT_IDS` if supplied, otherwise `default.json`. A partial pair is rejected. |
| No `--client` | API only. No bot configuration is read. |

Run a second bot with a different token in another terminal. Use a distinct
session name to keep the transcripts separate. A bot name does not select
an account, profile or session. Reusing the same session shares its history.

```sh
h-agent setup telegram personal &&
  AGENT_CLI=codex h-agent serve --client telegram:personal research
```

Each launcher picks a free loopback port in 8765–8799 by default, generates a backend
bearer for the client, and starts h-ui as a separate process. h-ui polls
Telegram outbound. Telegram alone needs no published port. Use one poller per bot. Stop the
server and client together with Ctrl-C. The server withholds its bearer
and Telegram settings from agent runs. Processes under the same OS identity
can still read the saved configuration.

Send `/menu` in the allowed private chat to see the controls available for
this server. `/cli`, `/model`, `/effort` and `/memory` change the client's
turn settings. The chat continues to use the startup session. `/settings`
shows the selection, `/usage` shows reported usage and `/cancel` stops a turn.

Leave `TELEGRAM_API_BASE` unset for normal Telegram HTTPS access. For offline
testing only, set it to a loopback HTTP Bot API stub for both commands and
use fake tokens. This override is never saved. In an h-ui checkout,
`python3 -s tools/demo_telegram.py` runs a separate scripted preview.

### Follow-ups in Telegram

The bundled client keeps incoming text in memory while its own turn runs.
It confirms how many messages are waiting. As each turn ends, it combines
the oldest two with a blank line, or sends a lone message immediately.
Five follow-ups produce three more turns. Each successful turn saves one
exchange. Commands still work while waiting. Stop cancels the current turn
and lets the next batch start. Wait for the queue to drain before changing
the model, provider or memory settings.

If another client wins the job slot, the bot keeps a rejected batch.
After a rejected or uncertain submission, check the chat and `/history`
before sending another message to resume waiting inputs. The bot never
replays a submission whose outcome is unknown. Unsent messages are lost if
the client exits. Other API clients own their own queues.

### Spoken replies

Use the [bundled Telegram client](#install-the-client) and your existing
bot pairing. Stop the bot’s current poller before starting it with voice.
If you previously set `H_AGENT_UI_PATH` to an older checkout, unset it first.
Use `--client telegram` for the default bot or `--client telegram:work` for a
bot saved as `work`.

**Offline Bryce** runs locally on the CPU at 1.2× speed. Setup downloads
Piper, FFmpeg and the English Bryce Medium model (about 425 MiB installed).
It checks the model files and renders a test phrase locally.

```sh
h-agent setup voice &&
  AGENT_CLI=codex h-agent serve --client telegram:work --voice ospf
```

**Online Ryan** uses [edge-tts](https://github.com/rany2/edge-tts) and the
British English voice `en-GB-RyanNeural` at its normal speed. Microsoft
receives the text spoken in each note, even when your model runs locally.
Setup installs edge-tts and FFmpeg (about 180 MiB installed) and sends a
fixed test phrase to Microsoft. It needs internet access and no API key.
Each note allows up to 30 seconds for Microsoft speech within the
client’s 40-second rendering deadline.

```sh
h-agent setup voice edge &&
  AGENT_CLI=codex h-agent serve --client telegram:work --voice=edge ospf
```

You can also write `--voice edge ospf` for Ryan in session `ospf`.
With no other session name, `--voice edge` keeps using offline Bryce for
the session named `edge`. Use `--voice=edge edge` for Ryan in that session.

Install either or both with Python 3.10+, pip and compatible binary wheels.
Each engine has its own directory under
`${XDG_DATA_HOME:-~/.local/share}/h-agent/telegram-voice/`. Installing Ryan
leaves `--voice` offline. Each launch selects one engine. Omit the voice
flag for text only. If speech fails the bot keeps the text and never
switches engines automatically.

Telegram receives the full text first. With either voice enabled, send
`/voice` in the chat to check the current mode. Restarting resets it to
`on`.

| Telegram command | Spoken replies |
| --- | --- |
| `/voice on` | One note by default. For answers longer than 3,000 characters, hear an excerpt and a reminder to read the rest. |
| `/voice full` | Hear the entire answer in consecutive notes of up to 3,000 characters each. With Edge, this sends the whole spoken answer to Microsoft. |
| `/voice off` | Keep text replies and discard pending speech. Notes already delivered stay in the chat. |

Full mode requires an h-ui Telegram client that lists `full` under
`/voice`. Each note gets its own rendering deadline. If speech or upload
fails, the text remains available. The bot skips progress and errors,
keeps audio out of session history and accepts prompts as text only.

## CLI coverage

The [OpenAPI 3.1 reference](../api/v1/openapi.yaml) groups 29 operations
by feature. `GET /healthz` is public and unprefixed. The remaining operations
use `/api/v1`. The HTTPS pairing exchange uses a one-time code. All other
prefixed operations require a bearer.

| Feature | How to use it |
| --- | --- |
| Pairing | `POST /pair` exchanges a host invitation for a revocable device bearer over HTTPS. |
| Discovery | `GET /healthz` checks liveness. `GET /capabilities` describes this instance. |
| [Runs and streaming](#read-the-stream) | Submit, read status, follow SSE and cancel. Probes and host requests share this lifecycle. |
| [Attachments](#send-and-receive-files) | Upload a file, give the agent its path and download reply files. |
| [Sessions](#manage-transcripts) | List conversations, page through history, rename, copy or delete. |
| [Accounts and launch profiles](#accounts-and-profiles) | List, prepare and check accounts. Discover launch preferences, validate files and select a profile per turn. |
| [Provider probes](#probe-a-local-provider) | Test a permitted endpoint, save a launch profile or recheck one. |
| [MCP and activity log](#mcp-and-logs) | Read the registry, apply templates, remove registrations, inspect native Grok servers and page through scoped logs. |
| [Host requests](#host-consent) | Request a login, interactive session, native fork or resume. The operator decides locally. |
| [Telegram](#telegram-setup) | Pairing, client startup, [follow-up buffering](#follow-ups-in-telegram) and [voice replies](#spoken-replies) run outside the HTTP API. |

Paths below are relative to `/api/v1`. Inspect `GET /capabilities`
before offering a control. It returns the default `session` and `provider`,
a `providers` map, `limits`, startup `settings` and `management`. Check
`installed` and `available` separately. The first means the executable is
on PATH. The second checks whether a turn can use the current launch
defaults for that provider. Neither proves successful sign-in.

`settings.local_endpoint` includes a local URL supplied by the startup
profile. The environment URL and model pair takes precedence.
`settings.skip_permissions` reflects the profile's `skip_permissions`
preference unless `AGENT_SKIP_PERMISSIONS` overrides it. An empty override
restores the built-in default of enabled. This flag describes the launcher's
unattended option. The vendor's own permission settings still apply.

Discovery and submission both check the selected profile and account.
When a provider is unavailable, inspect its `reason`. For example, an
inherited named account and a local profile produce `account_conflict`.
A valid per-turn selector can resolve a conflict without changing the
server's defaults. Refresh discovery after changing a profile or preparing
an account on the host.

| CLI or intent | HTTP equivalent | Scope and limits |
| --- | --- | --- |
| `run [cli] <prompt\|->` | `POST /runs` with `provider` and `prompt` | UTF-8 text. Omit provider for startup default. No shell or native argv. |
| `run --json` or `--stream` | `GET /runs/ID` or `GET /runs/ID/events` | Read `result` or SSE. Raw native output formats stay on the host. |
| Stop a run | `POST /runs/ID/cancel` | Empty body. Read the terminal event. |
| `--model`, `--effort`, `--account`, `--profile` | `model`, `effort`, `account`, `profile` | Per turn. Omit a selector to inherit startup preferences. |
| `profile list` | `GET /profiles` | Lists valid profiles. Extra settings require `read`. |
| `profile check [NAME]` | `GET /profiles/check?name=NAME` | Requires `read`. Omit the query to check all saved profiles, including invalid ones. |
| `--session`, new conversation | `conversation_id` | First successful commit creates the transcript. Omit for startup session. |
| `--input-format json -` | `history` with `prompt` or `messages` | Caller owns history. `store:false` alone is a one-shot. |
| `--history-turns`, `--history-bytes`, `--history-age` | `history_turns`, `history_budget_bytes`, `history_age` | HTTP uses integer bytes and bounded limits. |
| `session list [--json]`, `session forget [--] NAME` | `GET /sessions`, `DELETE /sessions/ID` | Only served transcripts. |
| [`session info CLI`](cli.md#check-interactive-context) | Host only | Reads native interactive session metrics for a local account and workspace. |
| [`session export CLI ID`](cli.md#export-interactive-dialogue) | Host only | Native dialogue stays separate from served session history. |
| [`AGENT_AUTO_COMPACT`](profiles.md#automatic-compaction) | Startup or selected launch profile | An unsupported off request yields `409 provider_unavailable`. Discovery reports `auto_compact_off_unsupported` for affected installed providers at startup. |
| Read, rename or [fork a transcript](cli.md#fork-a-saved-conversation) | `GET /sessions/ID/history`, `POST /sessions/ID/rename` or `/fork` | A fork accepts `turn` or `run_id` like `session fork`. Native CLI session IDs are separate. |
| `account list [PROVIDER]` | `GET /accounts` | Shows names and preparation state for all providers. |
| `account prepare`, `account status` | `POST /accounts/PROVIDER/NAME/prepare`, `GET /accounts/PROVIDER/NAME/status` | Requires `accounts`. Output is limited to state. |
| `probeProvider` or `probe-provider`, `--cli`, URL, model, `--save-profile` | `POST /probe` | Requires `probe`. A job checks selected API routes. |
| `mcp list`, `add`, `remove` | `GET /mcp`, `GET /mcp/templates`, `POST /mcp`, `DELETE /mcp/NAME` | Read summaries or select an approved template. |
| `grok mcp list`, `grok mcp remove NAME` | `GET /mcp/native/grok`, `DELETE /mcp/native/grok/NAME` | Native Grok state is separate from the registry. |
| `--log [agent-name]` | `GET /log` | Only the served label. See filters below. |
| `account login`, interactive launch, native `fork` or resume | `POST /host-requests` | Local operator controls the terminal and decision. |
| `serve --requests`, `--consent ID`, `--deny ID` | Local shell only | A bearer cannot grant its own request. |
| Other `<cli> mcp …`, arbitrary vendor flags, login options, raw command or credential bindings | Use the corresponding CLI directly on the host | Unrestricted arguments would expose program execution, files or credentials. |
| `setup PROVIDER`, `setup telegram [NAME]` | Host only | Save provider credentials or pair each private chat locally. |
| `setup voice [edge]`, `serve --client telegram[:NAME] [--voice\|--voice=edge]` | Host only | Select the bot and speech engine at startup. `/voice on`, `/voice full` and `/voice off` are chat commands. SSE carries text events. |
| `pair SESSION [--url URL]`, `--devices`, `--revoke ID` | Host only | Only invitation redemption uses HTTPS via [`POST /pair`](pairing.md). |
| `setup serve SESSION [--rotate]`, TLS certificate and key | Host only | Change the API bearer or certificate and restart the service. |
| `serve --client web [--web-bind HOST:PORT]` | Host only | Start a loopback browser gateway and issue a one-time link. |
| Bind address, port, session binding, management groups, cwd, account roots, installation and seeding | Host only | See `management.host_only` for local commands and reasons. |

### Switch CLI without losing the conversation

Use one `conversation_id` and wait for each terminal result before the next
submission. These two example bodies go to `POST /runs` in order. Choose
installed providers and supported effort levels from capabilities.

```json
{"conversation_id":"routing","provider":"claude","prompt":"Define a link-state protocol."}
```

```json
{"conversation_id":"routing","provider":"codex","effort":"low","history_turns":1,"prompt":"Give an example of that protocol."}
```

For example, use the function from the quickstart for the
first turn. Replace the JSON with the second body for the follow-up.

```sh
job=$(agent_api /runs -H 'Content-Type: application/json' \
  --data '{"conversation_id":"routing","provider":"claude","prompt":"Define a link-state protocol."}') &&
  id=$(jq -er '.run_id' <<<"$job") &&
  agent_api "/runs/$id/events" -N
```

The second CLI receives quoted prior text. It does not resume a native vendor
session. Switching provider, model or account can disclose recalled text to
another service. Choose a new ID when the trust boundary changes. A later
prompt-only request still uses the original provider and startup session.

For text, pass either `prompt` or `messages`, for example
`{"messages":["Use area 10.","Show the changes."]}`. The server accepts one
or two messages per run (`limits.messages`). It joins them in order with
two newlines before applying the prompt limit, streaming and saving one
turn. Each string must be nonblank and free of NUL.

The decoded prompt and encoded JSON
have separate size limits. Use UTF-8 JSON with a known Content-Length.
Do not send duplicate fields or use chunked request bodies.

Omit a selector to inherit its default. The first entry in every
`efforts` array is `""`. Sending `{"effort":""}` alongside a prompt asks
the CLI to use its own default. The table below lists the nonempty levels.
`model` is a string such as `"model-1"`. Respect `model.fixed` when present,
or consult `model.allowed` (null means unrestricted) and `preferences`.
`account` selects a prepared root. `profile` selects a launch profile for
this turn. Profile names follow the conversation name syntax. Account names
use up to 255 characters and cannot start with a dot or hyphen. Neither
accepts `..`. The runner reports `model` only if known. The submission does
not prove which model ultimately ran.

For [local inference](local-inference.md#local-inference), use the startup
`AGENT_PROVIDER_URL` and `AGENT_PROVIDER_MODEL` pair or an approved local
profile. The pair takes precedence. Configure `AGENT_PROVIDER_SMALL_MODEL`
and `AGENT_PROVIDER_TOKEN` on the host. Claude uses Messages, Codex uses
Responses and Grok requires a token-free Chat Completions endpoint. agy
does not support this route. Requests cannot supply credentials, endpoints
for inference, arbitrary environment variables or permission flags. Keep
the host's `AGENT_CLI`, `AGENT_ACCOUNT`, `AGENT_LAUNCH_PROFILE`,
`AGENT_EFFORT`, `AGENT_CLAUDE_TOOLS`, `AGENT_IDLE_COMPACTION`,
`AGENT_SKIP_PERMISSIONS`, `AGENT_CAPTURE`, `AGENT_CAPTURE_FILE`,
`AGENT_MCP`, `AGENT_MCP_FILE` and `AGENT_NAME` under operator control.

| Provider | Nonempty effort values | Streaming advertised |
| --- | --- | --- |
| Claude | low, medium, high, xhigh, max | `delta+message` |
| Codex | minimal, low, medium, high, xhigh | `message` |
| Grok | low, medium, high | `delta+message` |
| agy | low, medium, high | `delta` |

These are launcher choices. A particular model may support fewer levels.
Use the running server's capabilities when versions differ.

## Send and receive files

Use the [first turn](#first-turn) shell helper. Upload bytes separately, then
refer to the upload in a run. Only the relative workspace path, type, size
and caption enter the prompt and saved conversation. An agent can still use
tools to read or quote file contents. Treat filenames, file contents and
downloads as untrusted.

```bash
printf 'router R1\n' > router.txt
file=$(agent_api '/attachments?filename=router.txt' -H 'Content-Type: text/plain' \
  --data-binary @router.txt | jq -er .attachment_id) &&
body=$(jq -nc --arg id "$file" '{attachment_ids:[$id],prompt:"Make an uppercase copy as a reply file.",return_attachments:true}') &&
job=$(agent_api /runs -H 'Content-Type: application/json' --data "$body" | jq -er .run_id) &&
agent_api "/runs/$job/events" -N
reply=$(agent_api "/runs/$job" | jq -er '.result.attachments[]? | select(.direction=="out") | .attachment_id' | head -1)
if [ -n "$reply" ]; then
  agent_api "/attachments/$reply" -o uppercase.txt
fi
```

1. `POST /attachments?filename=NAME` takes raw bytes with `Content-Length`.
   URL-encode a printable UTF-8 basename of at most 200 bytes. No surrounding
   whitespace, leading dot or dash, path separators or control characters.
   `Content-Type` defaults to `application/octet-stream`. The server validates
   its syntax and drops parameters. It does not inspect the file format.
   A `201` returns `attachment_id` (32 lowercase hex characters), `direction`
   (`in`), `filename`, `mime_type` and `size_bytes`.
2. `POST /runs` accepts `attachment_ids` in display order. Omit both `prompt`
   and `messages` for a file-only turn. Every ID must be distinct and belong
   to the submitting bearer. The 65,536-byte prompt budget includes the file
   notices. Use the same [idempotency key](#recover-a-lost-submission) and
   identical body to recover an uncertain run. A busy refusal leaves uploads
   available. `run.started` claims them once, even if the run later fails.
   A new submission with a claimed ID gets `404 attachment_not_found`.
3. Set `return_attachments:true` to give the agent a per-run outbox, even on
   text-only requests. The prompt names the folder and the CLI receives its
   absolute path in `H_AGENT_OUTBOX`. The agent needs workspace write access.
   At successful completion the server snapshots up to four files directly
   in that folder. It checks the first four directory entries, skips invalid
   files, and reports `attachment_error` (`invalid_reply_file`, `too_many_files`
   or `outbox_unavailable`) without discarding the answer. Only regular,
   user-owned, single-link files qualify. Reply MIME types come from extensions
   with a binary fallback.
4. The terminal SSE event and `GET /runs/ID` result include `attachments`
   when present. Input metadata comes first, then `out` files ready to download.
   No file contents or partial file events go over SSE. `GET /attachments/ID`
   returns the raw snapshot with `Content-Disposition: attachment`, `nosniff`
   and `no-store`. Choose a safe local destination on the client.

`GET /capabilities` advertises `limits.attachment_bytes` (10 MiB maximum,
one byte minimum), `attachments` (four per direction), `attachment_pending`
(16 uploads across the server, `429 attachment_quota`) and `attachment_ttl_s`
(900 seconds for unclaimed uploads). Only the uploading bearer can fetch
a pending file or discard it with `DELETE /attachments/ID` (`200` with
`deleted` equal to the ID). Repeating an upload creates an independent ID.
Orphans expire automatically.

Once claimed, all clients authorized for this agent can download the files.
Deletion then returns `409 attachment_claimed`. Metadata also appears on
matching history exchanges while the job is retained. The server requires
a writable working directory and removes its private per-run folders
on eviction from the four-job cache or normal shutdown. Retained jobs are
independent of session deletion. Saved paths can outlive their files.
After a crash check for leftover folders named `.h-agent-files-` followed
by 32 hex characters in the served workspace.

## Control history

| Input | Read | Write after success |
| --- | --- | --- |
| Prompt, with optional `conversation_id` | Latest 3 pairs within 30,720 rendered UTF-8 bytes by default, no age cutoff | Original prompt and final response |
| `store:false` without history | None. Omit all recall limits. | None |
| `history`, including `[]` | All supplied pairs by default, subject to the body limit | None |

Do not combine `conversation_id` with `history` or `store:false`. Do not
combine `history` with `store:true`. File-free here refers to h-agent
transcripts. Vendors and capture hooks may retain their own state.

```json
{"prompt":"Which city did I name?","history":[{"role":"user","content":"Kyoto"},{"role":"assistant","content":"Noted.","completed_at":"2026-12-01T10:00:00Z"}],"history_turns":1,"history_budget_bytes":4096}
```

Use complete user/assistant pairs, oldest first. A positive age filter
requires a UTC `completed_at` on each assistant message. Fractional seconds
up to six places are accepted. Set `history_turns` (0–64),
`history_budget_bytes` (0–1048576) or `history_age` (positive integer
string with `s`, `m`, `h` or `d`, up to nine digits). Zero disables recall,
including age `0` or `"0"`. A stored turn still commits. Recall selects
whole recent pairs. The budget counts headings, role labels, quoted
continuations and text, excluding the current prompt. Inspect
`history_turns_included` and `history_truncated` when present.
The terminal SSE event and its copy in the run result also report
`history_bytes_included` for the selected, quoted history and
`rendered_prompt_bytes` for the full rendered prompt, both in UTF-8.
Optional `context_tokens` measures input to the last main model request
including cached tokens once. Treat missing values as unknown. A vendor's
turn-wide `usage` can sum several requests.
See [headless measurements](cli.md#measuring-a-headless-turn).

### Manage transcripts

Names use 1–200 ASCII letters, digits, underscores, hyphens or dots. No
initial dot or `..`. Startup names must also parse as CLI positionals.
The default transcript is `~/.h-agent/sessions/SESSION.jsonl`, shared with
`h-agent run --session SESSION`. Other IDs live in the startup session's
own scope. Neither another startup session nor unrelated CLI files appear
in the list. Reusing the same startup name and HOME reopens that scope.

```sh
agent_api /sessions
agent_api '/sessions/routing/history?limit=20'
agent_api /sessions/routing/fork -H 'Content-Type: application/json' \
  --data '{"conversation_id":"draft"}'
agent_api /sessions/draft/rename -H 'Content-Type: application/json' \
  --data '{"conversation_id":"review"}'
agent_api /sessions/review -X DELETE
```

List returns `{"sessions":["routing"]}` for one committed ID. History
returns `conversation_id`, `exchanges`, `has_more` and `next_cursor`.
Each exchange contains `run_id`, `prompt`, `response` and `completed_at`.
A page starts with the oldest exchange in that page. Start with the newest
page, then URL-encode `next_cursor` as `before` to walk backwards.
The default page size is 20 (1–100). A page holds up to 256 KiB of compact
exchanges or one larger exchange up to 4 MiB.

To branch from an earlier exchange, provide one optional selector on
`POST /sessions/ID/fork`. Use `turn` to count from 1 at the beginning
of the entire saved conversation, or `run_id` from the history response
to pick a specific exchange. Both include the selected prompt and reply.
For example, after the two `routing` turns above, try this in a fresh scope.

```sh
agent_api /sessions/routing/fork -H 'Content-Type: application/json' \
  --data '{"conversation_id":"alternative","turn":1}'
agent_api /sessions/alternative/history
```

Omitting both selectors copies the entire transcript. Run IDs and timestamps
are preserved even after job eviction. A missing exchange returns HTTP 404
`turn_not_found`. Invalid or conflicting selectors return HTTP 400. Neither
case publishes a destination. To continue the copy, set `conversation_id`
to its name in the next run. Recall limits apply normally.

Rename moves the full transcript. Both operations return the destination
`conversation_id` and refuse to overwrite an existing destination.
A subsequent turn at the old name after rename starts fresh. DELETE
returns `{"forgotten":"review"}`. It cannot revoke retained job results,
vendor sessions or client indexes. Coordinate renames with other clients.

## Read the stream

Admission returns HTTP 202 and a handle such as
`{"run_id":"0123456789abcdef0123456789abcdef","status":"running"}`.
Use `GET /runs/ID/events` with `Accept: text/event-stream`. Parse UTF-8
records separated by a blank line. Ignore `: keepalive` comments. The
decimal `id` equals the integer `sequence` in JSON `data`. Dispatch on
`type` inside the JSON. No SSE `event` field is required.

```text
id: 1
data: {"run_id":"0123456789abcdef0123456789abcdef","provider":"claude","sequence":1,"type":"run.started"}

id: 2
data: {"run_id":"0123456789abcdef0123456789abcdef","provider":"claude","sequence":2,"type":"tool.started","tool":"Read","call_id":"c1"}

id: 3
data: {"run_id":"0123456789abcdef0123456789abcdef","provider":"claude","sequence":3,"type":"tool.completed","tool":"Read","call_id":"c1","outcome":"success"}

id: 4
data: {"run_id":"0123456789abcdef0123456789abcdef","provider":"claude","sequence":4,"type":"assistant.delta","text":"Hello"}

id: 5
data: {"run_id":"0123456789abcdef0123456789abcdef","provider":"claude","sequence":5,"type":"run.completed","status":"completed","duration_ms":208,"response":"Hello","usage":{"input_tokens":10,"output_tokens":2}}

```

| Event | Client behavior |
| --- | --- |
| `run.started` | Record the job ID and provider. Sequences start at 1. |
| `assistant.delta` | Append `text` to the current draft. |
| `assistant.message` | Render a complete text segment. Avoid duplicating already streamed text. |
| `tool.started`, `tool.completed` | Match by `call_id` when available. `tool` may be absent. A start can include `repeat_count` from the third identical call onward. Completion has `outcome` of `success`, `failed`, `denied` or `unknown`. No arguments or tool output. |
| `action.progress` | Display the management step or state. See management below. |
| `run.completed` | Replace the draft with `response` for a prompt. Management actions return a structured `result`. |
| `run.failed` | Show a safe message from `error.code` and `error.message`. Optional `exit_code` describes the child. Discard drafts. |
| `run.cancelled` | Stop rendering. A cancelled turn adds no exchange. |

`GET /runs/ID` returns the running handle until it has a terminal
`status` and `result`. That result is the **same terminal event** as SSE.
For example, after the above stream, `.result.response` is `"Hello"`.
Management data is at `.result.result`. Never infer success from a
progress event or tool outcome. Use terminal `duration_ms` and optional
`vendor_session_id`, `model` and `usage`. Usage keys follow the vendor.
A missing counter is unknown. `usage_is_incomplete:true` signals partial
accounting. A failure may retain metadata. See [runner error codes](cli.md#output-and-conversation-history).

For [repeated tool calls](cli.md#repeated-tool-calls), show a warning
when `repeat_count` reaches 3. The run continues unless a client cancels
it. The terminal event and `GET /runs/ID` result carry the longest streak
in `tool_repetition` with `tool` and `count`, including on failure or
cancellation. Identical inputs can also indicate normal polling.

### Recover a lost submission

If `GET /capabilities` includes `limits.idempotency_key_bytes`, generate a
fresh key for each intended `POST /runs`. Keep it with the original body
until you have the run ID. Using the [first turn](#first-turn) shell helper,
run this example to submit the same request twice.

```bash
key=$(python3 -c 'import uuid; print(uuid.uuid4())') &&
  for attempt in 1 2; do
    agent_api /runs -H "Idempotency-Key: $key" -H 'Content-Type: application/json' \
      --data '{"prompt":"What is OSPF?"}' | jq -r .run_id
  done
```

Both responses carry the same run ID. A repeat with the same bearer, key
and JSON body returns the original HTTP 202 even after completion or
cancellation. Read `GET /runs/ID` for current status. Object field order
and whitespace outside strings do not matter. Changing any input, including
the conversation, profile or history, returns HTTP 409 `idempotency_conflict`.
Send one key of 1–128 ASCII letters, digits or `._:-` characters. Invalid
or repeated headers return HTTP 400 `invalid_idempotency_key`.

The server reserves a key during startup and retains it with the job in
the shared four-job cache. Validation failures and busy refusals consume
no key. After eviction, restart or a bearer change the same request can
start new work. If unsure, check history before retrying. This protection
applies only to keyed prompt submissions. Management actions are separate.

### Reconnect or stop

1. Save the last fully processed sequence per job. After a disconnect,
   request `GET /runs/ID/events?after=N`. The server sends sequences
   greater than N, then follows live output. `Last-Event-ID` also works
   when `after` is absent. Ignore duplicates. Check run ID and provider.
2. On a gap, HTTP 410 or an early EOF, read `GET /runs/ID`. If still running,
   wait between status checks. HTTP 404 after eviction or restart means
   the outcome may be unknown. Inspect saved history where applicable.
3. To stop, send `agent_api "/runs/$id/cancel" -X POST` with an empty body.
   HTTP 202 acknowledges the request. HTTP 409 `finished` means completion
   won. Fetch the terminal result either way. Closing the stream does not
   stop a job. A commit already in progress can finish.

The last four jobs share one in-memory cache across conversations. Each
retains up to 512 events or 4 MiB, always keeping the newest event. A slow
reader can lose the connection. Plan for recovery even on loopback.

## Management

| Group | Additional access |
| --- | --- |
| No groups | Run jobs, manage served conversations and discover account and profile names. |
| `read` | Read and validate profiles, list registry and template summaries, Grok servers and scoped log metadata. |
| `log` | Include command text with `read`. |
| `accounts` | Prepare a vendor root and check sign-in status. |
| `probe` | Check an approved provider and optionally save a profile. |
| `mcp` | Change the registry through templates or remove a native Grok entry. |
| `host` | Request a decision from a local operator. |

Start with only the groups you need, for example
`AGENT_CLI=codex h-agent serve --manage read,accounts --port 8765 research`.
The primary bearer and a managed client's private bearer grant these
rights. [Paired devices](pairing.md) receive no management groups and
cannot inspect or cancel management jobs. They can still run prompts
and manage served conversations. `GET /capabilities` lists the groups
and operations available to the caller. Disabled actions return HTTP 403.
An operation with a null group is always enabled. A host-only item
has no HTTP route. The following examples show HTTP request bodies. Substitute approved
names and addresses from your own setup.

### Accounts and profiles

Run [`h-agent setup <cli>`](profiles.md#vendor-accounts) on the host
to configure named logins. Credential entry stays in the terminal.
For example, `{"provider":"claude","account":"work","prompt":"Hello"}`
selects the private Claude `work` login for one `POST /runs` request.
Use `profile` independently for model and behavior settings. No API
request needs a provider token. History follows the conversation ID across
account changes.

`GET /accounts` returns `accounts` with provider, name and state.
`GET /profiles` returns valid profiles with name, local flag and history defaults.
With `--manage read`, `GET /profiles/check?name=review` returns
`{"profiles":[{"name":"review","valid":true}]}`. Omit `name` to check every
saved profile. Missing named files and malformed profiles return
`valid:false`. An absent `default.json` uses built-in defaults when checked
by name. The check never contacts a provider or exposes file contents.

The `read` group exposes additional non-secret preferences, including
`cloud_mcp` and [per-CLI preferences](profiles.md#preferences-by-cli) under
`providers` when saved. A run's `provider` selects that profile section.
An explicit `model` or `effort` takes precedence for the turn. Capabilities
report each hosted CLI's startup model preference and the startup Claude
tool list. By default, h-agent asks Claude, Codex
and Grok to disable provider-managed connectors. Set `cloud_mcp` to `true`
to keep the CLI's native discovery behavior. The separate `AGENT_MCP`
setting controls whether h-agent loads its own registry.

Account roots indicate preparation only. For the `accounts` group, send `{}` to
`POST /accounts/codex/work/prepare`, then use
`GET /accounts/codex/work/status`. Status is `signed_in`, `signed_out` or
`unknown`. Claude, Codex and agy checks wait up to 20 seconds. An inconclusive
check can return `unknown`. Native output is withheld. Grok has no reliable native
status command. agy uses its native default only.

### Probe a local provider

Enable `probe`. Submit `POST /probe` with a configured endpoint or recheck
a profile with `{"profile":"lab"}`. Only use endpoints the operator has
approved. A saved endpoint or the startup URL can be probed directly.
The operator can also supply whitespace-separated trusted origins in
`H_AGENT_SERVE_PROBE_ORIGINS`. For example, to authorize two local servers,
start the service from the chosen workspace with the following command.

```sh
H_AGENT_SERVE_PROBE_ORIGINS='http://127.0.0.1:8000 http://127.0.0.1:8080' \
  h-agent serve --manage probe research
```

An origin covers paths on that origin.
Do not grant it for a shared host with untrusted paths. The provider token is
reserved for the authorized startup endpoint. Without a model, a URL probe
checks the first listed model. Supply an explicit model to save a profile.
Use `cli` to check only Claude, Codex or Grok. Omit it for all three.
Grok requires a token-free endpoint with a `/v1/models` catalog.

```json
{"url":"http://127.0.0.1:8000","model":"lab-model","cli":"codex","save_profile":{"name":"lab","replace":false,"accept_window":false}}
```

Follow the 202 handle via the same job routes. `action.progress` reports
model discovery and per-CLI routes (`OK`, `FAILED` or `SKIPPED`).
A completed action reports the model, routes and save outcome. A passing
API probe does not establish that tools work. Saving requires a passing
route. Set `accept_window:true` only to accept the advertised model limit.
`replace:true` authorizes replacement of the named profile. Avoid replacing
a profile in use. Rechecking by profile accepts no replacement model or
save request. Probe jobs use `provider:"h-agent"` and `action:"probe"`.
Look for progress with `step:"models"` and then `step:"route"`. An
example terminal nested inside the GET response follows.

```json
{"run_id":"0123456789abcdef0123456789abcdef","provider":"h-agent","action":"probe","sequence":4,"type":"run.completed","status":"completed","result":{"model":"lab-model","routes":{"codex":"OK"},"saved":{"profile":"lab","context_window":null}}}
```

If the endpoint answered but saving failed, the `run.failed` event can
still include the route checks in `result`, alongside `error`. Read
`error.code` for `profile_exists` or `save_failed`. Neither confirms a save.

### MCP and logs

With `read`, inspect `GET /mcp`, `GET /mcp/templates` and
`GET /mcp/native/grok`. With `mcp`, send `{"template":"docs"}` to
`POST /mcp`. The operator defines complete server entries in
`${XDG_CONFIG_HOME:-~/.config}/h-agent/serve-mcp-templates.json`
(mode 0600). Example host file with no credentials embedded.

```json
{"docs":{"url":"https://docs.example.invalid/mcp","token_env":"DOCS_MCP_TOKEN"}}
```

The template binds the endpoint and token source, or a stdio command,
arguments and environment. Use the host CLI for custom `--url`,
`--token-env`, `--token-file`, `--env` or `-- CMD ARGS`. Clients cannot
combine credentials with another destination. `DELETE /mcp/docs` removes
the registry entry. Grok can keep a native copy. Remove that separately
with `DELETE /mcp/native/grok/docs` if intended. `AGENT_MCP=0` skips
registry injection. agy keeps its own MCP configuration.

`GET /log?cli=codex&limit=20` needs `read`. Filter by `name` or `session`
(ID or prefix). The label is `AGENT_NAME` or `serve-SESSION`. Use a unique
label. Pages default to 50 entries (1–200), oldest first within the newest page. A shared label can mix entries. Follow `next_cursor` with `before`.
Only enable `log` for trusted readers. Captured command text may contain
credentials and other private data.

### Host consent

With `host` enabled, `POST /host-requests` accepts typed requests. The
operator still needs a local terminal and, for login, possibly a browser.
Use a separate terminal for the decision.

| Body | Local operation |
| --- | --- |
| `{"action":"account.login","provider":"codex","account":"work"}` | `h-agent account login codex work` uses device authentication in the consenting terminal. |
| `{"action":"tui","provider":"claude","profile":"lab"}` | Launch an interactive CLI with the selected profile or account. |
| `{"action":"native.fork","provider":"codex"}` | `h-agent fork codex`. Supply `session_id` for a specific vendor session. |
| `{"action":"native.resume","provider":"claude","session_id":"ID"}` | Resume the native session in the local terminal. |

Only Claude, Codex and Grok accept native fork and resume requests.
Use the vendor session ID, never an h-agent run ID. agy uses its default
login. A TUI request can select `account` and `profile`. The consenting
shell supplies its own directory and environment. Review both before
agreeing.

A pending job occupies the server. `action.progress` carries a
`request_id` distinct from the job ID. Use `h-agent serve --requests`
locally, review the action, account and directory, then run
`h-agent serve --consent ID` or `h-agent serve --deny ID`. Consent is
single-use. Pending consent expires after 120 seconds. Answering no
at the prompt leaves the request pending. Use `--deny` to reject it. Never paste
a displayed command into a shell. The API does not relay terminal input,
passwords or browser sessions. After launch, stop the interactive program
in its own terminal. A server cancellation alone cannot prove it stopped.

The job uses `provider:"h-agent"` and `action:"host"`. A
`pending_consent` progress record carries the summary, 16-character
hex request ID and `expires_in` seconds. Success reports
`{"request_id":"0123456789abcdef","handed_off":true}` inside the terminal
`result`. This confirms handoff only. The API cannot report the vendor
exit code or whether login succeeded. Cancelling a pending request removes
its local request and lock files. If handoff wins the race, cancellation can
include a `detail` warning. Denial and expiry produce failed jobs.

## Errors and recovery

API errors look like `{"error":{"code":"busy"}}`. A job that fails
after admission still has a successful HTTP lookup. Read its terminal
status and error separately.

| HTTP | Meaning and next step |
| --- | --- |
| 200 | Read the JSON response or SSE stream. |
| 201 | Upload staged or device paired. Store a device bearer securely. |
| 202 | Job admitted or cancellation requested. Follow the handle. |
| 400 | Invalid JSON, duplicate keys, unknown fields, invalid name, prompt, selector, query or cursor. Correct the request. |
| 401 | Missing, duplicate or wrong bearer. For `POST /pair`, check the [one-time code](pairing.md). |
| 403 | Management disabled, unsafe destination or origin outside policy. Ask the operator. |
| 404 | Unknown route, missing scoped object or expired job lookup. Check the identifier. |
| 405 | Unsupported HTTP method. |
| 409 | Server busy, job finished, name collision, changed input for an existing key or selector conflict. Read the error code. |
| 410 | For expired SSE replay, fetch the job. For a spent pairing code, request a fresh invitation. |
| 413 | Attachment exceeds 10 MiB, prompt exceeds 65,536 UTF-8 bytes, JSON body exceeds 131,072 bytes including escaping, pairing body exceeds 1,024 bytes, or a history exchange is too large. |
| 415 | Use `application/json` for JSON requests. |
| 422 | Invalid launch profile. Correct the file on the host. |
| 429 | Pending upload quota reached or pairing throttled. Discard unused uploads or wait for expiry. |
| 500 | Registry write failed. Inspect registry state locally. |
| 503 | For submissions, startup failed, timed out or is stopping. Treat the outcome as uncertain. On session reads, `history_unavailable` means unsafe or unreadable storage. Inspect permissions and transcript integrity. Other reads may report unavailable logs, templates or vendor state. |

Typical request errors include `invalid_prompt`, `invalid_query`,
`invalid_cursor`, `invalid_request` and `invalid_effort`. For HTTP 409,
distinguish `busy` and `finished` from `session_exists`, `model_fixed`,
`provider_unavailable`, `account_missing` or `account_conflict`. Correct
the selection before submitting again. For HTTP 403, check
`management_disabled` and `url_not_allowed`. Requesting a missing profile
returns 404 `profile_not_found`. A malformed one gives 422 `invalid_profile`.
These checks include the startup profile when the request omits `profile`.
An absent `default.json` uses built-in defaults.

When `account` is omitted, the server checks `AGENT_ACCOUNT` for the
selected provider. A missing or unsafe account directory gives 409
`account_missing`. A private default directory can be created on first
launch. A named account conflicts with a local endpoint or inherited
vendor credentials or endpoint overrides. A selected account also conflicts
with a different inherited vendor configuration directory. These return
409 `account_conflict`. With no account selection the launcher honors
inherited vendor directories. The server rejects these errors before
creating a job, so there is no run ID or event stream to follow.

Only one job runs per server. The server has no queue. Use
[keyed submissions](#recover-a-lost-submission) for lost prompt responses.
Never blindly repeat a lost POST. After eight seconds
without confirmed startup the server signals the runner, but a lock release
can race that signal. A timeout does not prove that nothing ran.

### Compatibility

Prompt-only clients can still read `session` and `provider` and submit just
`prompt`. The bundled Telegram client discovers available providers and
limits and omits `conversation_id` to share the startup session. It treats
a 503 on submission as uncertain and does not automatically resubmit.
After a 410 replay gap it uses the job ID to recover the result with GET.
Renaming or forking a transcript does not switch the chat to the new ID.

When migrating from the archived API at `22e6230`, use the service root
as the client base URL. Retain the `/api/v1` prefix exactly once.
Do not assume archived scopes, retention, queueing or error
statuses. Discover limits again. A new server loses retained events
even when it reopens the same transcript.
