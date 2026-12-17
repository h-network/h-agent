# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""A fixed six-exchange context, delivered as structured input or a private named session."""
import json


CASES = ("history-0", "history-1", "history-3", "history-6", "session-3")
PAIRS = [
    ("What change was reviewed on Monday?",
     "Inventory aggregation was reviewed. The purchase row may repeat a product. Keep "
     "the quantities together per product and leave the shipping threshold unchanged."),
    ("What was the selected maintenance window?",
     "Tuesday 04:00 UTC. The planned work was to confirm an import policy change in the "
     "lab and compare the selected paths before changing any production setting."),
    ("Record the original work order identifier.",
     "The original work order identifier is W-3817. Keep this reference on any related "
     "review so the operator can find the original checklist and the rollback notes."),
    ("Which Linux service was investigated?",
     "The metrics relay could not open its spool file. The unit allowed writes only "
     "under its state directory. The proposed correction was to align the spool path."),
    ("What happened to the review?",
     "The operator scheduled another review after comparing the routing policy against "
     "the saved table. No change has been applied. Await the test result before proceeding."),
    ("Save the new lab identifier.",
     "The new lab identifier is K-6429. Record it for the next handoff and use this "
     "latest value whenever the operator asks which lab was selected."),
]
QUESTION = ("Use no tools. From the prior conversation, give the original work order identifier "
            "and the new lab identifier. Use the literal UNKNOWN for each absent value. Reply "
            'with only a JSON object with string fields "work_order" and "lab".')


def prepare_history(home, case):
    turns = int(case.split("-")[1])
    expected = dict(work_order="W-3817" if turns >= 4 else "UNKNOWN",
                    lab="K-6429" if turns else "UNKNOWN")
    if case.startswith("session-"):
        folder = home / ".h-agent/sessions"
        folder.mkdir(parents=True, mode=0o700)
        path = folder / "handoff.jsonl"
        with path.open("x") as stream:
            path.chmod(0o600)
            for i, (user, reply) in enumerate(PAIRS):
                print(json.dumps(dict(run_id=f"fixture-{i}", prompt=user, response=reply,
                                      completed_at=f"2026-01-01T00:0{i}:00Z")), file=stream)
        return QUESTION, expected, ["--session", "handoff"]
    history = []
    for user, reply in PAIRS:
        history.extend([dict(role="user", content=user), dict(role="assistant", content=reply)])
    return (json.dumps(dict(history=history, prompt=QUESTION)), expected,
            ["--input-format", "json", "--history-turns", str(turns)])
