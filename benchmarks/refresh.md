# Refresh the local CLI comparison

Use the [collection instructions](README.md#reproduce-the-measurements) on
an isolated host. Keep each endpoint's four JSON Lines files together in a
private directory outside the checkout. Use the same CLI versions, revision,
request limit and repetition count for every endpoint in a comparison.

For example, after a rerun on 18 December with two endpoints, place
`shell.jsonl`, `inline.jsonl`, `history.jsonl` and `outputs.jsonl` in each
of `~/measurements/small` and `~/measurements/large`. From the repository
root, supply the actual run date, measured Git revision, three CLI versions
and public display labels.

```sh
python3 benchmarks/publish.py \
  --date 2026-12-18 --revision "$(git rev-parse HEAD)" --reps 3 \
  --claude 2.1.311 --codex 0.166.0 --grok 1.0.112 \
  --source 'Small 8B' "$HOME/measurements/small" \
  --source 'Large 35B' "$HOME/measurements/large"
```

Use one `--source` for a single endpoint. Repetitions default to three.
The publisher runs offline on Linux. It never starts a CLI, contacts the
server, stages files in Git or pushes changes.

## Check the result

- The [results index](results/README.md) updates its comparison table from
  the newest snapshot. CI recomputes that table from the saved measurements.
  Adding an older run preserves the latest table.
- Open `benchmarks/results/2026-12-18/README.md` and follow the links to
  `tables.md`, the run records and listing counts. The numbered files follow
  the order of the sources. The [index](results/README.md) includes the
  [original comparison](results/2026-12-17/README.md) and each new snapshot.
- Review labels and versions before sharing. They are public metadata. Use
  distinct labels of up to 64 ASCII letters, digits, spaces, underscores,
  hyphens or parentheses starting with a letter or digit. Keep hostnames,
  private identifiers and credentials out of these arguments.
- The publisher replaces model IDs and selects counters, public command
  names, statuses, grade counts and evidence flags. It omits free text,
  including grade explanations, error details, prompts and responses.
  Native CLI and server usage objects must pass a field and value check and
  are retained unchanged. If a new usage schema is rejected, review it and
  update the allowed fields before publishing. Keep the originals privately.
- To regenerate the tables, run
  `python3 benchmarks/report.py --reps 3 benchmarks/results/2026-12-18/runs-*.jsonl`.
  Use the repetition count recorded in the snapshot.

The publisher checks the full matrix for each source and the combined
comparison. It checks listing fixtures and commands against the archived
December suite. Missing trials, duplicate samples, mixed models within one
source, mixed budgets and incomplete listings stop publication. Fix the
source data and retry. Each date is reserved for one comparison. Include
all endpoints together because the publisher refuses to replace an existing
snapshot. A later publication adds any missing dated links to the index and
keeps existing notes.
