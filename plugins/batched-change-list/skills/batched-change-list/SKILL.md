---
name: batched-change-list
description: Use when collecting findings one at a time, build-install-test cycles, PR rollover or merging, view the change-list page, or BCL trim.
---
# Batched change list

Editing this skill? Read [principles.md](principles.md) first so edits pass it.

Thresholds and stage order are in `scripts/workflow_definition.json`. This page is the router.

When `bcl` is not on PATH, run this plugin's `bin/bcl`.

| Step | When | Load | Run |
| --- | --- | --- | --- |
| Collect | New list or feedback; approve the exact finding IDs | — | `bcl status --summary`, `bcl status --delta`, `bcl record` |
| Plan & fix | After owner approval or gate loop-back | — | Defer dependents, then `bcl plan`, `bcl job --phase fix` |
| Install & verify | After review and the pre-push suite | — | `bcl verify --install` |
| Ship & closeout | When verified lanes meet the gate | — | `bcl report`, `bcl closeout` |

`bcl status --summary` is the agent view under 2 KB. `bcl status` is the short view. `bcl status --delta` prints only what changed. `bcl status --full` is the long lane text. `bcl verify-shots` checks a before and after pair. `bcl brief` is the stored review.

Self-validate: `python3 scripts/statechart.py`, then `python3 -m unittest discover -s scripts -p 'test_*.py'`.
