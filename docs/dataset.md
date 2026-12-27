# Review a synthetic conversation for training

The dataset lab demonstrates a local review, export and withdrawal cycle using
seven generated exchanges. The output is for offline validation only. It never
starts a vendor, trains a model, uploads data or searches existing conversations.
Use Linux with Python 3.8+ and a libc and filesystem supporting
`renameat2(RENAME_NOREPLACE)`. Publication fails closed elsewhere.

## Try it

Run from the checkout. For an installed copy, replace `h-app/h-agent` with
`h-agent`. Each `init` creates a fresh owner-only directory under `/tmp` and
prints its path. Every other command requires that path. The lab has its own
session directory, registry and exports. It ignores HOME and XDG settings.

```bash
agent=h-app/h-agent
lab=$("$agent" dataset init)
"$agent" dataset enroll --lab "$lab" --session demo
review=$("$agent" dataset review --lab "$lab" --session demo --purpose train)
```

Enrollment permits local preview. Check the displayed user and assistant
messages in each pair. Enter `y` or `yes` only if you approve the exact sanitized
text, have permission to use it and consider it correct and self-contained.
Other answers, including an empty line or EOF, withhold the
pair. Approve at least one pair to obtain a review ID. Prompts go to stderr.

The four candidates include a Unicode example, a redacted example and two
different runs of the same question. The lab withholds a secret, an attachment
wrapper and an answer that requires previous context before preview. The lab uses
a closed fixture catalog. It cannot detect secrets in arbitrary conversations.
The catalog checks the original bytes of every row including the run ID and
timestamp. Unknown examples and altered records cannot be reviewed.

```bash
"$agent" dataset build --lab "$lab" --review "$review" --out v1
"$agent" dataset verify --lab "$lab" v1
"$agent" dataset build --lab "$lab" --review "$review" --out v2
cmp "$lab/exports/v1/messages.jsonl" "$lab/exports/v2/messages.jsonl"
cmp "$lab/exports/v1/manifest.json" "$lab/exports/v2/manifest.json"
"$agent" dataset withdraw --lab "$lab" --review "$review"
if "$agent" dataset verify --lab "$lab" v1; then
    echo "Unexpected acceptance after withdrawal" >&2
    exit 1
fi
"$agent" dataset audit --lab "$lab"
```

The two builds should match byte for byte. `--out` accepts a fresh session-style
name inside the lab's `exports` directory. Each line of `messages.jsonl` contains
one approved user message and one final assistant reply. The private manifest
records row digests, opaque origins, source revision, branch, family anchor,
review decision, format and policy versions, output digest and reason counts.
Redacted rows count toward included rows. A committed pair provides dialogue
only. The original model, provider, usage and exact model input remain unknown.

Withdrawal invalidates both versions immediately. The failed verification is
expected. Audit moves matching withdrawn exports into hidden quarantine
directories inside the lab and reports files that require manual cleanup.
If a session is locked, audit reports `busy` for that version and continues
checking the others. Run audit again after the lock is released.
If a resource or device error prevents verification, audit reports `retry`
for that version, preserves its approval and exits with status 1. Resolve the
error and rerun audit. Missing files, unsafe permissions and confirmed
corruption still invalidate the affected version.

Audit also reports recovery failures per stage or version and continues
unrelated cleanup. A failed storage operation returns `retry`. Unexpected
files or changed identities require manual cleanup. Either result gives
exit status 1. Audit retains the recovery record and leaves foreign files
alone. Resolve the cause and rerun audit, even if some staged files have
already been removed. Only a confirmed missing path counts as absent.
Withdrawal stays in effect throughout recovery.

For a cross-fork withdrawal use `dataset withdraw --lab "$lab" --origin ID`
with an origin from the manifest. That origin stays ineligible in this lab.
Withdrawing one review leaves other independent reviews intact.

After inspection remove the entire disposable lab, including quarantined files.
For example, in the same shell after checking the printed lab path, run
`case "$lab" in /tmp/h-agent-dataset-????????) rm -r -- "$lab" ;; esac`.

## Safety and recovery

- The lab uses the normal private four-field session reader and lock. Source
  snapshots and registry files are bounded to 1 MiB each. Denied or corrupt
  input produces no partial preview. The lab's private registry under
  `.local/state/h-agent/datasets` holds decisions and digests without prompt
  or response text. Directory modes are 0700 and file modes are 0600.
- Explicit enrollment creates a fresh `.NAME.enrollment` generation. It
  invalidates earlier grants for that name. Managed forget, rename, first
  creation and fork destinations invalidate stale enrollment under the session
  lock. A fork keeps its copied origins. A byte-identical recreation still
  needs new permission. Appending requires a new review for future builds.
  A previously issued export can verify against its unchanged approved prefix.
  Ordinary session commands never open the registry.
- Human review holds no locks. Final checks acquire the session lock before
  the registry lock. Withdrawal takes just the registry lock. It either prevents
  issuance or invalidates a version issued first. Withdrawal flags are reserved
  up front. A full registry cannot consume their space.
- Each builder registers its private stage before writing content, then
  records a pending version before atomic rename. Only a verified, issued
  version is usable. After interruption run `dataset audit --lab "$lab"`
  and rebuild with a fresh name. Audit skips live stages, removes abandoned
  staged files after ownership checks and never promotes pending versions.
- On a setup or registration error, the builder checks directory and file
  identities before removing its empty stage. A `SIGKILL` before registration
  can leave an untracked `.stage-*` directory containing only empty files.
  Audit leaves untracked paths alone. Dispose of the entire lab as described
  above to remove them.
- This is a cooperating-writer experiment. File permissions do not protect
  against another process acting as the same OS user. Restoring a registry
  and session files together can roll back local withdrawal information.
  Discard such a lab. Withdrawal cannot retract external copies. Only
  generated fixtures are supported. Evaluation splits, real data, automatic
  capture and publication are outside the experiment.

Run `python3 -I -B tests/ci/dataset_test.py` from the checkout with GNU Make
available to exercise the installed CLI, process ordering and crash recovery.
