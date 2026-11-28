---
name: developer-observability
description: Use when diagnosing failures, agent tasks, sessions, decisions, storage, or dashboards.
---
# Developer observability
Editing this skill? Read [principles.md](principles.md) first so edits pass it.
Kindle and Decider collect/repair. Default high-signal, token-efficient:
triage: `observability_diagnose`; PRs: `observability_issues(scope=now)`; tasks:
`observability_tasks` → one `observability_task` → one `observability_task_detail`.
Findings: select IDs → `observability_diagnose(issue_ids, snapshot_id)` →
`observability_inspect_issue(limit=3)` (one page).
PRs: one ID → compact `issue_id`; add one `trail`/`jobs` facet if needed.
Diagnostics off; return evidence, uncertainty, next step; omit full dumps/raw logs.
Use scope=all on request.

| When | Load |
| --- | --- |
| findings | `references/triage.md` |
| tasks | `references/task-usage.md` |
| Cursor | `references/cursor-cli-runs.md` |
| issues | `references/issues-and-sessions.md` |
| tools | `references/optional-tools.md` |
