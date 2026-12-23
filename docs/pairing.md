# Pair a native device

Use this flow for a native app. The [local web UI](serve.md#local-web-ui)
uses a one-time browser link and [Telegram](serve.md#pair-and-launch) uses
bot setup.

1. Start an [HTTPS listener](serve.md#https-and-persistent-credentials)
   for session `ospf`.
2. In a second terminal on the same host, use the same OS user and
   configuration directory. For a specific LAN bind address, run
   `h-agent pair ospf`. To advertise a different address, use the command below.
3. Scan the QR or enter the displayed details within two minutes.

```sh
h-agent pair ospf --url https://agent.lan:8765
```

Use the published **client-facing HTTPS origin**. The host can infer it from
a specific bind address and port. A wildcard bind requires `--url`. For a
container run the command inside the container with a TTY, giving the host
address and published port. Use TCP forwarding so the app sees the same
certificate. TLS termination with a different certificate breaks the pin.

Install `qrencode` on the host for terminal rendering. The operator can also
enter the displayed URL, certificate fingerprint and code manually. Keep
the display private. A scan grants access to the agent's prompts, tools,
history and session operations, including deletion. Only pair trusted
devices. Management groups stay disabled for devices, even when enabled
for the operator. Agent tools can still act as your OS user. Use a separate
OS account for each trust boundary.

## Manage devices

With the service running, list devices with `h-agent pair ospf --devices`.
To remove one, use its ID in `h-agent pair ospf --revoke ID`. Revocation
closes this device's streams immediately and rejects future requests.
Running jobs continue. Other devices stay connected. A restart discards
unused invitations and preserves paired devices. Primary token rotation
does not revoke device tokens.

The service stores up to 128 device names, IDs and SHA-256 digests of
random tokens in a private `0600` file under
`${XDG_CONFIG_HOME:-~/.config}/h-agent/serve/pair/SESSION/devices.json`.
It accepts operator commands over a local Unix socket in the same private
directory. One running HTTPS process per session can own device access.
If private storage is unsafe or already in use, the launcher warns and
keeps ordinary bearer access available.

## Wire contract v1

The QR contains one UTF-8 JSON object. This example uses a synthetic pin
and code.

```json
{"v":1,"url":"https://agent.lan:8765","cert_sha256":"0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef","code":"ABCD2345EF"}
```

* Require integer version 1 and all four fields. Ignore additional keys in
  a v1 QR. Reject unsupported versions and duplicate keys.
* The URL is an HTTPS origin with a DNS name or IPv4 address and optional
  port. Reject userinfo, paths, query strings, fragments and redirects.
  Before transmitting any secret, verify the SHA-256 digest of the DER leaf
  certificate against the 64 lowercase hex characters in the QR. For manual
  pairing verify the pin independently on the host. A code alone cannot
  establish server identity. Recheck the pin on every connection, including
  SSE. Fail closed if it changes.
* Codes use ten random characters from `ABCDEFGHJKLMNPQRSTUVWXYZ23456789`.
  Accept ASCII lowercase. The manual display groups five characters, a
  hyphen and five more. The API accepts either spelling. Never put secrets
  in URLs, analytics, screenshots or request logs.
* One pending invitation per running instance. Issuing another invalidates
  the previous invitation. A code expires after 120 seconds, at first use,
  on restart or after five failed guesses. An invitation is bound to the
  listener and its loaded certificate.

Send `POST /api/v1/pair` on the **primary HTTPS listener**. No Authorization
header is needed. Use `Content-Type: application/json` and exactly these keys. The body limit is 1024 bytes.

```json
{"code":"ABCD2345EF","name":"Halil-iPhone"}
```

`name` is 1–64 printable ASCII characters without leading or trailing spaces.
The server resolves case-insensitive duplicates with ` (2)`, ` (3)`, etc.,
truncating the base to fit. Display the returned name and use the stable ID
for revocation. A successful response is HTTP 201 with `Cache-Control: no-store`.

```json
{"device_id":"0123456789abcdef","name":"Halil-iPhone","token":"example-only-never-a-real-token"}
```

Treat the bearer as opaque. Store it in the device keychain with the pin,
origin and device ID. Send `Authorization: Bearer <token>` for ordinary REST
and SSE. The server returns the token only once. If the response is lost,
inspect the device list, revoke an orphaned device and issue a new invitation.

| Status | Error code under `error.code` | Action |
| --- | --- | --- |
| 400 | `invalid_request` | Check name, JSON fields and code format. |
| 401 | `invalid_code` | Check the code. Same response even if no invitation exists. |
| 404 | `not_found` | Connect to the primary HTTPS listener. |
| 410 | `code_spent` | A recently used, replaced or expired code matched. Ask for a new one. |
| 413 | `body_too_large` | Keep the encoded request within 1024 bytes. |
| 415 | `expected_json` | Send a JSON object with `Content-Type: application/json`. |
| 429 | `pairing_throttled` | Stop guessing. Wait for the cooldown and obtain a fresh code. |
| 503 | `pairing_unavailable` | Check private storage, the running listener and the 128-device limit. Issue a new invitation after fixing the problem. |

Spent codes are remembered briefly in memory. An older code may return 401.
Five misses in 60 seconds trigger a listener-wide 60-second cooldown.
The service never distinguishes a guess against a live code from a guess
when none is pending. Do not retry POST automatically. Existing manual
connections and managed Telegram and web credentials are independent.

## Local client fixture

Run `python3 docs/examples/pair_mock.py` with OpenSSL on PATH. It starts a
disposable loopback HTTPS fixture, prints the QR payload and serves the
exchange plus a minimal authenticated capabilities response. Use a local
simulator. The fixture has no agent, transcript, cloud or persistent state.
Use `--scenario expired`, `--scenario used` or `--scenario throttled` for
fixed errors. Stop with Ctrl+C. The fixture intentionally displays a test
invitation. Never feed it real credentials.
