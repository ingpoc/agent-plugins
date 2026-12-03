# Standing rules

Load this when a rule is not in the loop table. Version-by-version notes live in the package `CHANGELOG.md`.

- The orchestrator writes no fix code, so the fix and its review stay separate.
- Codex routing lives in the `codex-cli` skill, so model and effort stay in one place.
- Only the orchestrator writes the tracker and commits, so the list and its history have one writer.
- Editing this skill? Read [principles.md](../principles.md) first.
- Every “already present” item needs its own named test.
- Show one fix total with no product/process split, so the gate count is the number the owner sees.
- A repo's viewer keeps its first port, so one bookmark shows the newest list; `bcl start` adopts the viewer already on that port, and any other taken port fails and never moves.
- The change-list page pins the workflow strip with the stage tabs — Collect, Plan and fix, Review, Verify, Merge, Rollover — and highlights the current stage. The strip shows the stage, the round, and the fixes count, and stays compact on a narrow width. Issues sit under that pin. The plan stays in Workflow and plan.
- Record a verification outcome with `bcl record FINDING-ID --outcome verified, wont-fix, or blocked --note TEXT`. A finding that was never added exits non-zero, prints `finding-not-found`, and names `manage_findings.py add` as the step that adds it.
- A merged list with `rollover_pending` still accepts that `bcl record`, plus read-only `bcl status` and tracker `get`. Other stages stay blocked until `bcl rollover`.
- While verification is active, add a finding with `manage_findings.py add DATA ENTRY.json --render PAGE.html`. Without `--render` the command exits non-zero and prints that command.
- Pull request bodies carry `Closes: BCL-1, DO-2`. The repository check requires both that line and a filed finding. `bcl sync` marks those findings fixed from merged pull requests. A page load and the session hooks run it. See [viewer.md](viewer.md).
- `bcl status` prints the stage, the round, the gate counts, the open count, blocked ids, and lane id plus status. `bcl status --delta` prints only findings and lanes whose status changed since the last delta in the state directory, and the first call only saves that baseline. `bcl status --full` adds the long lane message. `bcl status --open` lists every open summary; use it only when the short view is not enough.
- A blocked finding is carried onto the next list. It does not hold merge or rollover when every other counted finding is verified and the report count is met. See [gate.md](gate.md).
