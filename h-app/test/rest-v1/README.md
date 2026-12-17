# REST v1 acceptance checks (installed service)

Independent checks for h-agent #9. They run `make install` into a temporary prefix, start the
installed `h-agent serve` on a random loopback port with a private HOME, three generated tokens in two
scopes (`a1`, `a2` in `alpha`, `b1` in `beta`) and fake native CLIs (`fixtures/fake-vendor`). No real
vendor, account, network, Redis or Node is needed. Python 3.10+ standard library only.

```sh
python3 -m unittest discover -s h-app/test/rest-v1 -v     # needs make, python3, and a checkout
H_AGENT_CHECKOUT=/path/to/checkout python3 -m unittest -v test_legacy   # from this directory
```

`test_legacy.py` pins the unversioned `/api` behaviour that v1 must keep: auth, scope isolation,
no CLI launched for a rejected request, SSE ids and resume, replay gaps, cancellation of queued and
running jobs, raw usage, failure shapes, cross-vendor ordered recall, restart and forget.
Known gaps are `expectedFailure` tests that state the contract the team agreed.

Fake vendor directives (in the current prompt): `[[say=W]] [[slow=S]] [[deltas=N]] [[big=BYTES]]
[[utf8]] [[tool]] [[fail]] [[crash]] [[noterm]] [[incomplete]] [[nousage]]`. Each launch is logged to
`$FAKE_VENDOR_LOG`, so tests can prove how many CLIs started and what each received.
