# h-agent web demo

One optional page that shows the public TypeScript SDK (`sdk/`) against a local
`h-agent serve`. It lists and opens conversations, offers provider, model and
effort choices from the service's capabilities, sends a prompt, shows streamed
text or whole messages, tool status, stop, errors and the vendor's usage as
reported, and continues a conversation with another provider. Every agent
operation is an SDK call. The page has no backend, database, token store or
inference route of its own.

## Run it locally

The service listens on `127.0.0.1` only and answers no CORS requests, so the
page must share its origin. `serve.py` (Python 3.10+, standard library) serves
the page and the built SDK and forwards `/api/` and `/healthz` to the service.
It holds no token, logs no requests and changes nothing about the service.

```sh
# 1. Build the SDK (see sdk/README for the exact commands).
(cd sdk && npm ci && npm run build)

# 2. Start the service in a disposable workspace (see docs/middleware.md).
export TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
export H_AGENT_SERVE_TOKENS="$(python3 -c 'import os,json; print(json.dumps({os.environ["TOKEN"]: "demo"}))')"
mkdir -p /tmp/h-agent-demo
env -u TOKEN h-agent serve --workspace /tmp/h-agent-demo --allow-launch --port 8765 &

# 3. Serve the demo on the same origin.
python3 examples/web/serve.py --service 127.0.0.1:8765 --sdk sdk/dist
```

Open `http://127.0.0.1:8080/` and paste the token. It is held in page memory
and cleared from the field on connect; reloading forgets it. Print it with
`printf %s "$TOKEN"` in the shell that started the service.

The service can run commands as your OS user. Use a disposable workspace and
outside isolation. `serve.py` binds `127.0.0.1`, accepts only that host name
and its own origin, forwards only `/api/` and `/healthz`, passes through only the
`Authorization`, `Content-Type`, `Idempotency-Key`, `Last-Event-ID` and `Accept`
headers, and only talks to a loopback service. Do not put another reverse proxy
or a public listener in front of it.

## What it shows

| Control | SDK call |
|---|---|
| Choices (provider, fixed or allowed model, effort, streaming mode) | `client.capabilities()` |
| Conversation list, New | `client.list()`, `client.session(id)` |
| Open / Older | `session.history({limit, before})` |
| Send | `session.run({provider, prompt, model?, effort?})`, `run.stream()` |
| Stop | `run.cancel()` (the server job; the page does not abort the stream itself) |
| Gap or lost stream | the SDK reconnects and falls back to `run.result()` |

Model and tool text is rendered with `textContent` only. Tool rows show the
tool name and state, never arguments or output. Usage is the vendor's object,
printed unchanged.

## Checks

```sh
python3 -m unittest discover -s examples/web -p 'test_*.py'
```

`test_serve.py` covers the same-origin host (static files, path escapes, header
filtering, unbuffered SSE, refused hosts and origins, loopback-only upstream).
`test_static.py` keeps the page SDK-only: no `fetch`, storage, `innerHTML`,
inline scripts or remote resources. Neither starts a CLI or calls a model.

Repeatable browser check (needs Node 20+, `playwright-core` and a Chromium;
no service, vendor or model): `check/fake_service.py` is a small in-memory fake
of the v1 service, and `check/browser_check.mjs` drives the page through a
prior conversation, a fresh one, Stop with switching locked, labels and a 320px
layout.

```sh
python3 examples/web/check/fake_service.py 18821 "$TOKEN" &
python3 examples/web/serve.py --service 127.0.0.1:18821 --port 18822 --sdk sdk/dist &
CHROMIUM_PATH=/path/to/chromium node examples/web/check/browser_check.mjs http://127.0.0.1:18822/ "$TOKEN"
```

For CI, start both servers, keep their PIDs and stop only those. The script exits
nonzero on any failure.

Browser checklist for QA (needs the built SDK and a service):

1. Wrong token shows an `auth`-style error and the page stays on the connect form.
2. New conversation `research`, provider `claude`, send; text appears as it
   streams, tool rows appear without arguments, usage matches the terminal event.
3. Reload, paste the token, open `research`: both sides of the exchange are shown.
4. Switch provider to `codex`, send a follow-up that depends on the first answer.
5. Send, press Stop: terminal status is `cancelled` and reopening the
   conversation shows no partial answer.
6. Disconnect the network mid-stream (DevTools offline, then online): the same
   answer completes without a second run.
7. A prompt containing `<img src=x onerror=alert(1)>` and `</script>` appears as text.
8. Devtools: no token in URLs, storage or the console; requests go only to the page's origin.

## Limits

The demo does not offer account or profile selection, forget, reattaching to a
run after a reload, or any history controls beyond the latest page and Older.
The SDK exposes those; adding them would widen a one-page demonstration.
The browser checklist above was run in headless Chromium against SDK 0543be0
and service 48382e9 (fake vendor CLI, disposable home) and against a fake v1
service; no live model was used.
