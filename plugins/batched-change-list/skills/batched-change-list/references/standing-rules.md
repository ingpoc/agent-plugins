# Standing rules

Load this when a rule is not in the loop table. Version-by-version notes live in the package `CHANGELOG.md`.

- The orchestrator writes no fix code, so the fix and its review stay separate.
- Codex routing lives in the `codex-cli` skill, so model and effort stay in one place.
- Only the orchestrator writes the tracker and commits, so the list and its history have one writer.
- Editing this skill? Read [principles.md](../principles.md) first.
- Every “already present” item needs its own named test.
- Show one fix total with no product/process split, so the gate count is the number the owner sees.
- A repo's viewer keeps its first port, so one bookmark shows the newest list; `bcl start` adopts the viewer already on that port, and any other taken port fails and never moves. Recovery: [viewer.md](viewer.md).
- Outcome syntax, evidence fields, and batch writes: [tracker.md](tracker.md). Hold versus ship, and a carried blocked finding: [gate.md](gate.md). `Closes` and the pre-push pair: [review.md](review.md).
