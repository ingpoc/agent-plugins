---
name: developer-observability
description: Use when diagnosing failures, agent tasks, sessions, decisions, storage, or dashboards.
---
# Developer observability

Editing this skill? Read [principles.md](principles.md) first so edits pass it.
Kindle and Decider collect/repair. Default:
triage: `observability_diagnose`; PRs: `observability_issues(scope=now)`; tasks:
`observability_tasks` → one `observability_task` → one `observability_task_detail`.
Findings: select IDs → `observability_diagnose(issue_ids, snapshot_id)` →
`observability_inspect_issue(limit=3)`.
PRs: one ID → compact `issue_id`; add one `trail`/`jobs` facet if needed.
Diagnostics off; return evidence, uncertainty, next step; omit dumps/raw logs.
scope=all on request.
Call `observability_health` before treating data as current: `ok` is liveness, `freshness` is snapshot and per-source age. Call `observability_diagnose` or `observability_issues(scope=now)` only on the 2nd failure of the same step or right before a PR; check freshness first; never read the raw viewer JSON (~91 KB).

| When | Load |
| --- | --- |
| findings | `references/triage.md` |
| tasks | `references/task-usage.md` |
| Cursor, Grok, or Codex OTEL | `references/cursor-cli-runs.md` `references/grok-job-tokens.md` `references/codex-otel.md` |
| issues | `references/issues-and-sessions.md` |
| tools | `references/optional-tools.md` |
