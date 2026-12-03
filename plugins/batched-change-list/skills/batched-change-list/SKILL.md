---
name: batched-change-list
description: Use when collecting findings one at a time, build-install-test cycles, PR rollover or merging, view the change-list page, or BCL trim.
---
# Batched change list

- The orchestrator writes no fix code, so the fix and its review stay separate.
- Codex routing lives in the `codex-cli` skill, so model and effort stay in one place.
- Only the orchestrator writes the tracker and commits, so the list and its history have one writer.
- Editing this skill? Read [principles.md](principles.md) first.
- Every “already present” item needs its own named test.
- Show one fix total with no product/process split, so the gate count is the number the owner sees.
- A repo's viewer keeps its first port, so one bookmark shows the newest list; `bcl start` adopts the viewer already on that port, and any other taken port fails and never moves.
- The change-list page pins the workflow strip with the stage tabs — Collect, Plan and fix, Review, Verify, Merge, Rollover — and highlights the current stage. The strip shows the stage, the round, and the fixes count, and stays compact on a narrow width. Issues sit under that pin. The plan stays in Workflow and plan.
- Record a verification outcome with `bcl record FINDING-ID --outcome verified, wont-fix, or blocked --note TEXT`. A finding that was never added exits non-zero, prints `finding-not-found`, and names `manage_findings.py add` as the step that adds it.
- A merged list with `rollover_pending` still accepts that `bcl record`, plus read-only `bcl status` and tracker `get`. Other stages stay blocked until `bcl rollover`.
- While verification is active, add a finding with `manage_findings.py add DATA ENTRY.json --render PAGE.html`. Without `--render` the command exits non-zero and prints that command.
- Pull request bodies carry `Closes: BCL-1, DO-2`. The repository check requires both that line and a filed finding. `bcl sync` marks those findings fixed from merged pull requests. A page load and the session hooks run it. See [viewer.md](references/viewer.md).

| Step | When | Load | Run |
| --- | --- | --- | --- |
| Collect | New list or feedback | `references/collect.md` | `bcl status --open`, `bcl record ID --outcome verified or wont-fix or blocked --note TEXT` |
| Plan & fix | After owner approval or gate loop-back | `references/plan-fix.md`, `references/implementer-fast-path.md` | `bcl plan`, `bcl job --phase fix` |
| Install & verify | After review and the pre-push suite | `references/verify.md` | `bcl verify --install` |
| Ship & closeout | When the gate is met | `references/report-rollover.md` | `bcl report`, `bcl closeout` |

| When | Load |
| --- | --- |
| Before a release or after shipping | `references/release.md` |
| Observe/Introspect/Trim | `references/observe.md`, `references/introspect.md`, `references/trim.md` |
| Recovery | `references/tracker.md` |
| Required proof before install or ship | `references/review.md`, `references/install.md`, `references/gate.md` |
| Viewer use | `references/viewer.md` |

Self-validate: `python3 scripts/statechart.py`, then `python3 -m unittest discover -s scripts -p 'test_*.py'`.
