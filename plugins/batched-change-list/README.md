# batched-change-list

Collect related product findings once in a JSON tracker, render a reviewable HTML change list, and run fix, install and verification as batched cycles. Use when a test pass turns up several issues that must be tracked, shown to someone, and closed with evidence.

Portable [Agent Plugin](https://agent-plugins.org/specification). Install: [`AGENTS.md`](AGENTS.md). Collection routing: repo-root `AGENTS.md`.

## Overview

**Purpose.** Keeps one authoritative tracker for a batch of findings and one rendered view of it. The tracker records each issue once with status, evidence and verification history; the renderer produces a standalone HTML page with navigation, badges and embedded crops. The workflow phases (collect, present, plan/fix, install, verify, report/roll over) are written into the skill so a long QA cycle does not lose items, proof, or the user's priorities.

**Requirements.** `python3` only, standard library. No MCP server, runtime dependency or credentials. The live tracker defaults to `~/.agents/state/batched-change-list`; set `BCL_STATE_DIR` to change it. `bcl` starts a per-list viewer on an available loopback port and records its port, pid, package version, live data path and start time in that state directory.

**Workflow command.** Adopt the tracker with `bcl --data FINDINGS.json adopt`, then use Collect, Plan & fix, Install & verify, and Ship & closeout as described in the [skill](skills/batched-change-list/SKILL.md). Introspect is optional. `bcl verify --install INSTALL_CMD --then CHECK_CMD` runs an authorized install and checks its new receipt before Verify. After an authorized merge, preview closeout with `--dry-run` and pass the successor PR and linked worktree explicitly. Successful stages snapshot the live tracker and report in the adopting home worktree. `bcl install-hooks` chains the repository's existing hooks and adds freshness checks.

**Install.**

1. Install the `batched-change-list` plugin from this repository's marketplace.
2. Confirm the client lists the `batched-change-list` skill.
3. Create the tracker in the product repo, then run `bcl --data <tracker.json> adopt`. The live copy is stored outside git; stage commands snapshot JSON and HTML into the adopting home worktree.

**Configuration.** Set `BCL_STATE_DIR` only to change the live state location. Viewer state records its port, pid, package version, live data path and start time.

**Network endpoints, permissions and credentials.** The viewer binds loopback only and serves the generated page plus the evidence images embedded in it. Local evidence images are read from paths relative to the findings JSON. `bcl sync` reads merged pull requests from the repo's forge when a page loads, a session starts or stops, or the git hook runs. That read is cached by the main commit. It does not poll.

**Testing.** From `skills/batched-change-list`: `python3 -m unittest discover -s scripts -p 'test_*.py'` (stdlib tests cover live tracker adoption, snapshots, viewer lifecycle, compact plan rendering and tracker mutations).

**License.** MIT (repository root [`LICENSE`](../../LICENSE)).

## 0.1.91

- See [the package changelog](CHANGELOG.md#0191) for readable text, secondary contrast, the trail, the Needs you queue, and expanded blocked and regressed rows.

## 0.1.90

- See [the package changelog](CHANGELOG.md#0190) for the pinned workflow strip, record and add failures, and the pull-request check that requires both a filed finding and a `Closes:` line.

## 0.1.89

- See [the package changelog](CHANGELOG.md#0189) for the pull-request check, adopting a viewer on the saved port, and header wrapping.

## 0.1.88

- See [the package changelog](CHANGELOG.md#0188) for the sticky stage bar on the change-list page.

## 0.1.87

- See [the package changelog](CHANGELOG.md#0187) for recording a verified outcome on a merged list before rollover.

## 0.1.86

- See [the package changelog](CHANGELOG.md#0186) for Grok identity, collect agent stamps, `bcl record`, and same-port rollover.

## 0.1.85

- See [the package changelog](CHANGELOG.md#0185) for merged-pull-request sync and the per-finding agent badge.

## 0.1.84

- See [the package changelog](CHANGELOG.md#0184) for single-app navigation, the owner review card, and stopped-run adds.

## 0.1.83

- See [the package changelog](CHANGELOG.md#0183) for concurrent finish snapshot retry hardening.

## 0.1.82

- See [the package changelog](CHANGELOG.md#0182) for the lean flow and BCL-195 fix.

## 0.1.81

- Adds direct hotfix admission with scoped evidence and exact-head authorization, resumable merge and rollover, and a bounded hotfix status card.

## 0.1.80

- Current-install checks no longer inherit historical verification; guarded recovery restores affected lane history (BCL-202).

## 0.1.79

- Concurrent jobs can reuse a healthy viewer without failing its ownership check (BCL-191).
- The viewer shows open and settled lane counts and keeps navigation text readable (BCL-192).
- A lane stops after two consecutive plan reviews request changes; an owner can unblock it to retry (BCL-197).

## Benchmarks

This plugin has no 0–10 `run_benchmarks.py` suite yet. Scores stay **unmeasured** until a grader writes them. Live proof is the test files below — pass/fail, not a 0–10 fill. Do not invent scores.

| Axis | Score |
| --- | --- |
| Reliability | unmeasured |
| Robustness | unmeasured |
| Context efficiency | unmeasured |
| Speed | unmeasured |
| Efficiency | unmeasured |

### Reliability

Evidence: `skills/batched-change-list/scripts/test_manage_findings.py` covers add/update/delete, merge-patch semantics, batch operations, evidence records, verification runs and stage updates against a temporary tracker. `test_render.py` rejects missing proof for `verified_fixed` rather than rendering it.

### Robustness

Evidence: JSON mutations validate the whole file and write atomically; a failed render leaves the JSON authoritative and the reference says to re-render from it. The viewer reports a port conflict instead of stopping another owner. HTML-only input is read for its embedded array, so a lost JSON is recoverable.

### Context efficiency

Evidence: `get --include-evidence` keeps screenshot bytes out of the default read, `list` stays compact, and the tracker is queried by ID instead of re-reading the report. The skill defers detail to per-step references that load from the SKILL.md table.

### Speed

Evidence: one `batch --render` call applies several tracker changes and renders once, instead of a mutation-plus-render per finding.

### Efficiency

Evidence: no dependencies, no build step, no server needed to produce the page — `render.py` writes a self-contained HTML file.
