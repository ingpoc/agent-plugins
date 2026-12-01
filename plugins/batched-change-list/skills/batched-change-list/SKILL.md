---
name: batched-change-list
description: >-
  Use when handling findings one at a time, build-install-test cycles, PR
  rollover or merging, viewing the change-list page, or when the owner says
  the BCL list/skill/process is bloated and wants a measured trim.
---
# Batched change list

- The orchestrator writes no fix code, so the fix and its review stay separate.
- Codex routing lives in the `codex-cli` skill, so model and effort stay in one place.
- Only the orchestrator writes the tracker and commits, so the list and its history have one writer.
- Editing this skill? Read [principles.md](principles.md) first.
- Every “already present” item needs its own named test.
- Show one fix total with no product/process split, so the gate count is the number the owner sees.
- A repo's viewer keeps its first port, so one bookmark shows the newest list; a taken port fails, never moves.

| Step | When | Load | Run |
| --- | --- | --- | --- |
| Collect | New list or feedback | `references/collect.md` | `bcl status --open` |
| Plan & fix | After owner approval or gate loop-back | `references/plan-fix.md` | `bcl plan`, `bcl job --phase fix` |
| Install & verify | After review and the pre-push suite | `references/verify.md` | `bcl verify --install` |
| Ship & closeout | When the gate is met | `references/report-rollover.md` | `bcl report`, `bcl closeout` |

| When | Load |
| --- | --- |
| Before a release or after shipping | `references/release.md` |
| Optional workflow review after Verify or merge | `references/introspect.md` |
| Owner says bloated / thrash / cut waste | `references/trim.md` |
| Recovery | `references/tracker.md` |
| Required proof before install or ship | `references/review.md`, `references/install.md`, `references/gate.md` |
| Viewer use | `references/viewer.md` |

Self-validate: `python3 scripts/statechart.py`, then `python3 -m unittest discover -s scripts -p 'test_*.py'`.
