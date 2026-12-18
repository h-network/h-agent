# Service policy and capability discovery

`h-agent serve` can let a client choose a logical account, a tuning profile,
a model or an effort for one job. The operator decides what each token scope
may choose. With no grants the service behaves as before: it uses its own
environment, accepts the existing `model` and `effort` fields and refuses
`account` and `profile`. Nothing here starts a CLI, reads a login file or
makes an inference request.

## Grants

Set **one** of these before starting the service. Both together stop it. The
document holds names only, never credentials.

| Variable | Value |
| --- | --- |
| `H_AGENT_SERVE_GRANTS` | The JSON document. |
| `H_AGENT_SERVE_GRANTS_FILE` | Path to a file with the document (at most 64 KiB). |

```json
{"scopes": {
  "demo": {
    "claude": {"accounts": ["work"], "profiles": ["quick"],
               "models": ["sonnet", "opus"], "efforts": ["low", "high"]},
    "grok": {"accounts": ["default"]}
  },
  "*": {"codex": {"profiles": ["quick"]}}
}}
```

- A scope is a name from `H_AGENT_SERVE_TOKENS`. `"*"` applies to a scope
  that has no entry of its own. A scope with an entry, even an empty `{}`,
  does not also inherit `"*"`: an empty entry means no named grants.
- Under each provider (`claude`, `codex`, `agy`, `grok`), `accounts` and
  `profiles` list the logical names a client may select. Absent or empty
  means none. Name `default` must be listed to be selectable. agy supports
  only `default`.
- `models` and `efforts` are optional allow-lists. Absent keeps today's
  behavior (any well-formed model, any effort the provider supports). An empty
  string in `efforts` is the vendor default and must be listed explicitly.
- Unknown keys, duplicates, bad names and efforts the provider does not
  support stop the service at startup.
- The grants variables are removed from each job's environment.

Account names accept letters, digits, `.`, `_` and `-` (1 to 64 characters,
not `.` and without `..`). Profile names start with a letter, digit or
underscore. They name the same things as `AGENT_ACCOUNT` and `AGENT_PROFILE`
in [accounts and profiles](accounts-and-profiles.md). An account label never
authorizes access to a conversation.

Grants control explicit selectors. They do not disable providers. For
example, configuring Claude alone leaves the other providers available
with their usual model and effort settings. An empty effort is an explicit
selection and receives 403 if the list omits the empty string. Omitting
the field uses the operator's defaults. Both route families apply the
same restrictions to explicit model and effort choices.

## How a job is resolved

Each job gets its own copy of the service environment. A selected account or
profile is set there as `AGENT_ACCOUNT` or `AGENT_PROFILE` and nowhere else,
so simultaneous jobs never share configuration and the service process is
never modified. Unselected choices keep the operator's values. The launcher's
usual precedence then applies: an operator-set `AGENT_MODEL` or `AGENT_EFFORT`
still overrides what a profile prefers.

The selected profile also supplies history defaults (`history_turns`,
`history_age`, `history_budget_bytes`). A request value beats the profile.
Operator caps (`H_AGENT_HISTORY_TURNS`, `H_AGENT_HISTORY_BYTES`,
`H_AGENT_HISTORY_AGE`) beat both.

The worker checks the grants again just before launching, so a request that
bypassed the route still needs approval.

## Rejections

All happen before any vendor starts. Bodies contain only the code.

| Status | Code | Meaning |
| --- | --- | --- |
| 403 | `selector_not_granted` | The account, profile, model or effort is not approved for this scope and provider. The answer is the same whether or not the name exists. |
| 409 | `selector_unavailable` | The vendor CLI is not installed (versioned routes), the granted account home is not prepared, or the granted profile is missing or invalid in the operator's profile file. |
| 409 | `selector_conflict` | A `model` or named `account` while the service uses local inference. The operator owns the local model and endpoint. |
| 409 | `provider_unavailable` | agy while local inference is configured. |
| 503 | `service_misconfigured` | `AGENT_PROVIDER_URL` is set without a usable `AGENT_PROVIDER_MODEL`. Discovery and versioned jobs return this fixed error. The service refuses to start in that state. Discovery also returns this error if the operator's default profile becomes unavailable. |

The unversioned `/api` routes never accept `account` or `profile`. They keep
reporting a local agy job or a local `model` override as a failed job. Model
and effort allow-lists apply to them as well.

## Discovery

`policy.capabilities(scope)` returns what that scope may use. It checks that
executables exist on `PATH`, that account home directories exist and which
profiles the operator's file defines. It never runs a CLI, reads a login file
or contacts a model, and it shows nothing about other scopes.

```json
{"mode": "hosted",
 "limits": {"prompt_bytes": 65536, "history": {
   "turns": {"default": 3, "max": 64},
   "budget_bytes": {"default": 30720, "max": 1048576},
   "age_seconds": {"default": null, "max": null}}},
 "providers": {"claude": {
   "installed": true, "available": true, "streaming": "delta+message",
   "efforts": ["low", "high"],
   "model": {"allowed": ["sonnet", "opus"], "entitlement": "unverified",
             "preferences": [{"model": "sonnet", "effort": "high"}]},
   "accounts": [{"name": "work", "state": "prepared"}],
   "profiles": [{"name": "quick",
                 "history": {"turns": 1, "budget_bytes": 16384, "age_seconds": 7200}}]}}}
```

- `mode` is `local` when the service has `AGENT_PROVIDER_URL`. Then `model` is
  `{"fixed": "<id>"}`, `accounts` is empty and agy reports
  `"available": false, "reason": "local_unsupported"`. The endpoint stays
  private. A missing CLI reports `"reason": "not_installed"`.
- `streaming` states what the adapter emits: `delta+message` (Claude, Grok),
  `delta` (agy) or `message` (Codex).
- `preferences` come from the profile file's top-level `vendors` entry, cut
  down to pairs whose model is well formed, whose effort (when present) is
  one this provider supports, and that this scope could select. If the
  profile file is invalid, discovery omits all preferences and profiles
  from that file. Selecting a granted profile then returns 409 before a
  job is queued. Run `h-agent profile check` to validate the file.
  `entitlement` is always `unverified`.
  Whether the vendor allows a model for the login is not checked.
- Profile `history` values are the effective defaults for that profile after
  operator caps. A request can still raise them up to `limits.history.*.max`.
  `age_seconds` is `null` for no age limit. A granted profile that is missing
  or invalid is not listed.
- `accounts[].state` is `prepared` when the home directory exists and
  `missing` otherwise. Symlinked named homes count as missing. This is not a
  login check: a stale login still shows `prepared`. agy has one login and
  always shows `prepared` for `default`.
- Paths, endpoint URLs, tokens, MCP registrations, other scopes' grants and
  environment values are never included.

## Limits

- The launcher still rejects an account when a conflicting vendor variable is
  set in the service environment (for example `CLAUDE_CONFIG_DIR`). That job
  fails after launch. Keep such variables out of the service environment.
- Grants are read at startup. Change them by restarting the service. The
  profile file and account directories are read live.
- Account selection is not a security boundary. Named homes share the OS user.
