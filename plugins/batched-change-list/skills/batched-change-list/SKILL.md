---
name: batched-change-list
description: Use when collecting findings one at a time, build-install-test cycles, PR rollover or merging, view the change-list page, or BCL trim.
---
# Batched change list

Editing this skill? Read [principles.md](principles.md) first so edits pass it.

Load one reference for the step you are in. Standing rules and version notes stay out of this page.

| Step | When | Load | Run |
| --- | --- | --- | --- |
| Collect | New list or feedback | `references/collect.md` | `bcl status`, `bcl status --delta`, `bcl record` |
| Plan & fix | After owner approval or gate loop-back | `references/plan-fix.md`, `references/implementer-fast-path.md` | `bcl plan`, `bcl job --phase fix` |
| Install & verify | After review and the pre-push suite | `references/verify.md` | `bcl verify --install` |
| Ship & closeout | When verified lanes meet the gate | `references/report-rollover.md` | `bcl report`, `bcl closeout` |

| When | Load |
| --- | --- |
| Standing rules | `references/standing-rules.md` |
| Before a release or after shipping | `references/release.md` |
| Observe/Introspect/Trim | `references/observe.md`, `references/introspect.md`, `references/trim.md` |
| Recovery | `references/tracker.md` |
| Proof and viewer | `references/review.md`, `references/install.md`, `references/gate.md`, `references/viewer.md` |

`bcl status` is the short view. `bcl status --delta` prints only what changed. `bcl status --full` is the long lane text. `bcl verify-shots` checks a before and after pair. `bcl brief` is the stored review.

Self-validate: `python3 scripts/statechart.py`, then `python3 -m unittest discover -s scripts -p 'test_*.py'`.
