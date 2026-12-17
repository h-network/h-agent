# REST v1 acceptance checks (installed service)

Independent checks for h-agent #9. They run `make install` into a temporary prefix, start the
installed `h-agent serve` on a random loopback port with a private HOME, three generated tokens in two
scopes (`a1`, `a2` in `alpha`, `b1` in `beta`) and fake native CLIs (`fixtures/fake-vendor`). No real
vendor, account, network, Redis or Node is needed. Python 3.10+ standard library only.

```sh
cd h-app/test/rest-v1
REST_V1_REQUIRED=1 python3 -m unittest -v test_legacy test_v1     # required check: a missing /api/v1 FAILS
python3 -m unittest -v test_legacy test_v1                        # local: v1 classes skip if /api/v1 is absent
H_AGENT_CHECKOUT=/path/to/checkout REST_V1_REQUIRED=1 python3 -m unittest -v test_v1   # another checkout
```

Needs `make`, `python3` 3.10+ and a checkout. `test_v1` re-runs the legacy lifecycle checks against
`/api/v1` (so both surfaces must agree) and adds capabilities, history, grants, accounts and profiles.

`test_legacy.py` (the unversioned `/api`) pins the unversioned `/api` behaviour that v1 must keep: auth, scope isolation,
no CLI launched for a rejected request, SSE ids and resume, replay gaps, cancellation of queued and
running jobs, raw usage, failure shapes, cross-vendor ordered recall, restart and forget.
No test is an expected failure. Where the two surfaces differ on purpose, the same helper is asserted
twice: legacy keeps its documented behaviour (for example, forgetting a conversation while a job for it
is still queued returns 200 and the job recreates the session) and v1 refuses it with 409 `session_busy`.

Fake vendor directives (in the current prompt): `[[say=W]] [[slow=S]] [[deltas=N]] [[big=BYTES]]
[[utf8]] [[tool]] [[fail]] [[crash]] [[noterm]] [[incomplete]] [[nousage]]`. Each launch is logged to
`$FAKE_VENDOR_LOG`, so tests can prove how many CLIs started and what each received.
