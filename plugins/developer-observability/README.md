# Developer observability

Project-scoped build and runtime findings, redacted evidence and investigation leads over a local `findings.json`, with an optional local Decider and an MCP Apps dashboard.

Portable [Agent Plugin](https://agent-plugins.org/specification). Agent install: this folder's `AGENTS.md`. Collection routing: repo-root `AGENTS.md`.

## Install

Needs Python 3.11+ (3.12 recommended). Works on macOS and Linux; no Node at runtime.

1. Add the collection marketplace in your client and install `developer-observability`:
   - Codex: `codex plugin marketplace add ingpoc/agent-plugins`, then `codex plugin add developer-observability@ingpoc-agent-plugins`.
   - Cursor: import `https://github.com/ingpoc/agent-plugins` as a team marketplace and install from **Customize**, or copy `plugins/developer-observability/` to `~/.cursor/plugins/local/developer-observability/`.
   - Claude Code: `claude plugin marketplace add ingpoc/agent-plugins`, then `claude plugin install developer-observability@ingpoc-agent-plugins`.
   - Grok Build: `grok plugin marketplace add ingpoc/agent-plugins`, then `grok plugin install developer-observability`.
2. Run the one install step from the installed plugin folder: `python3 runtime/install.py`. It creates a private venv at `~/.local/share/developer-observability/runtime`, installs the pinned `mcp==2.2.0`, and writes `~/.config/developer-observability/config.json` only if it does not exist yet (never overwritten).
3. Start a new agent session and call `observability_projects`.

The default config reads `~/.local/share/developer-observability/data/findings.json`, turns on project discovery from the findings themselves, and has no Decider. To bind other paths or name projects explicitly before the first install, run `python3 runtime/configure.py --runtime DIR [--decider PATH] [--project id,label=Name,labels=a|b,owners=owner:x] [--no-discover]` (`--print` previews without writing). An existing config is edited by hand.

## Where the data comes from

The plugin reads a prepared `findings.json`. Two producers can feed it, and the read side merges them:

- the bundled portable collector (`runtime/collector/`, stdlib only, any OS): `observability_collect` or `bin/developer-observability collect --project-dir <dir>` scans JSONL and text logs, JUnit XML, agent-plugins `check.py` logs, git state and `hygiene --json` reports, and writes failure, latency-hotspot (p50/p95), slow-turn (`turn_latency`), island-layout and redundancy findings with `file:line` evidence to `~/.local/share/developer-observability/collected/findings.json`. Extra sources go in config `collector.sources` (`[{"type": "jsonl", "path": "...", "project": "..."}]`); `collector.known_sources: false` or CLI `--no-known` skips the built-in Samantha logs, agent-plugins CI paths, covered project checkouts, and Batched Change List state (`BCL_STATE_DIR` or `~/.agents/state/batched-change-list`). `--source`, `--project-dir`, and config `collector.sources` still run. Collect does not read Codex, Grok, or Cursor session-usage stores. Each cause is one finding however many logs repeat it, and downstream errors of the same incident (same session, turn and subsystem within 30 s) are attached to the root cause as `effects`; tool and app errors are `app_error`, while `collector_failure` means only that the collector could not read a source; a duplicate call needs the same tool and arguments (otherwise it is a retry); issue IDs are stable across runs; island HUD mirrors and test sessions (`--include-tests` to keep them) never count as failures; latency comes only from real step durations; `active` means seen within `collector.active_window_h` (24 h), and sessions with a `version` get before/after counts. Nothing is capped: findings are ranked and paginated. Transcript and audio fields are never stored; tokens, emails and home paths are scrubbed.
- an external producer such as the Kindle telemetry snapshot service (its source adapters, SigNoz and launchd jobs live in that project). When `~/Library/Application Support/KindleSnapshot/runtime/findings.json` exists, the default config points at it.

Retention (0.1.8): after each collect, `runtime/collector/retention.py` moves expired plugin-owned files (collector scratch and snapshots over 7 days, except the live `findings.json`; `~/.cache/observability` files over 7 days, and backups over 30 days; optional `retention.trace_paths`) to `~/.Trash/developer-observability-pruned/` (capped at 2 GiB, never `rm`). It never touches `~/.cache/macos-cua`, Samantha logs or the runtime venv. It reports their sizes, plus any `*signoz*` container VM, as `storage` findings over 1 GiB. `observability_storage` shows the report and a dry run.

Without either, `observability_projects` returns an empty state with a hint instead of an error.

Optional, detected when present, never required:

| Service | Used for | When absent |
| --- | --- | --- |
| findings producer (`findings.json`) | data from that producer | the bundled collector's findings only, else an empty state with a hint |
| local Decider script | `observability_decide`, recommendation `propose` | `decider_unavailable` error, no fallback answer |
| SigNoz | nothing in this plugin (producer side only) | no effect |

## Benchmarks

Scale 0–10 unless noted. Context efficiency maps to the rating key `token_efficiency`. Source: unmeasured.

| Axis | Score |
| --- | --- |
| Reliability | unmeasured |
| Robustness | unmeasured |
| Context efficiency | unmeasured |
| Speed | unmeasured |
| Efficiency | unmeasured |

### Reliability

Repeatable pass rate. Spread penalty when p95/p50 duration > 1.5.

### Robustness

Fraction of repeats that stay on the owner path (`measured.robust`).

### Context efficiency

Proof bytes / driver RPCs vs floor (`token_efficiency`). Compact query/diff, no chat dumps.

### Speed

Wall time and per-step latency vs floors.

### Efficiency

Round-trips / AX snapshots vs floor. Prefer one asserted run over N granular calls.

Replace `unmeasured` after a real suite. Do not invent scores.

## Opt-in Codex task usage

Direct task detail exposes `direct_measurement_eligible` when a CLI capture has a bound thread, complete single-turn execution, and required usage fields. Task status also requires a complete stream with no observed child spawns and a passing separate verification receipt. Usage attached to failed events is retained as bounded, unaggregated observations and may be incomplete or duplicated. Malformed streams are not included in totals.

`observability_task_usage(task_id=...)` reads one explicit capture, including its Codex thread ID, observed child spawn count, and any artifact check receipt. A complete stream with no child spawn items reports `child_coverage=none_spawned`; observed spawns remain unattributed. `codex-verify --task-id UUID --scenario FILE --skill FILE --artifact FILE --verifier EXECUTABLE` runs a separate executable with the artifact path and records SHA-256 digests, `verifier_sha256`, `independence=separate_process`, and its result. It rejects a verifier whose digest matches the scenario, skill, or artifact. A passing receipt reports acceptance as `pass`; failed and missing receipts leave a task incomplete. Comparisons sum tokens and duration only for tasks with a bound thread, complete execution, and full usage, and report the rest as `excluded_incomplete`.

`observability_task_usage` reports explicitly captured Codex jobs and a separate bounded recent-session sample. These populations can overlap and must not be added together. Missing model, effort, usage, or cost remain unknown.

To capture an explicitly launched Codex CLI job, run `bin/developer-observability codex-capture --category analysis -- <codex arguments>`. This forwards Codex JSON events to stdout and stores aggregate usage locally. The optional `--verify` check records a caller-supplied check result, not independent task acceptance. The command exits nonzero if usage cannot be stored. Captured elapsed time ends before the optional check and is not end-to-end time through acceptance. Usage totals remain unknown for failed turns or ambiguous replayed/multiple unidentifiable turns. The JSON event stream is forwarded to stdout and can contain task content; pass `--quiet-events` to suppress it. This wrapper does not capture or attribute T3-delegated child sessions.

## Cursor CLI runs

Cursor CLI headless runs are captured by default. A plugin hook (`hooks/cursor-hooks.json` → `bin/developer-observability cursor-hook`) records model, status, duration and refusal errors for every Cursor session. Official tokens come from Cursor's own result `usage`, which only `-p --output-format json|stream-json` prints: run jobs through `bin/developer-observability cursor-capture --format json -- --trust -p --model <model> "prompt"` (the wrapper finds `agent` on PATH, so do not write `agent` after `--`; use `--model`, because Cursor CLI 2026.11.19 rejects `-m`), or record a saved output with `cursor-usage --ingest FILE`. Read runs back with `bin/developer-observability cursor-usage --run UUID` or `--since/--until`, or with `observability_cursor_runs`. Captured runs record `agent --version` as `cursor_version`. Cursor reports no cost or model version, so both stay null. Details: `skills/developer-observability/references/cursor-cli-runs.md`.

Grok Build and Grok Bot job tokens come from `grok usage`, per job (session) and per round (turn). `hooks/hooks.json` records the current session on Stop, SubagentStop and SessionEnd. `bin/developer-observability grok-usage` records every discovered session. A field the ledger does not provide is the string `not_reported`. Read them back with `grok-usage show` or `observability_grok_runs`. Details: `skills/developer-observability/references/grok-job-tokens.md`.

## Interface

Task tools: `observability_tasks` lists recent runs,
`observability_task` reads a run, and `observability_task_detail` pages a bounded
facet. For "what happened in task X," start with `observability_tasks` or
`observability_task`; use `observability_diagnose` for triage. The canonical
read-side backend lives in `runtime/backend/`; its source record is
`runtime/backend/VENDORED.json`. Prepared data is reused without a source rescan.

The dashboard is bundled with the official `@modelcontextprotocol/ext-apps`
2.0.3 SDK. The server uses MCP Python SDK 2.2.0 with modern 2026-07-28 discovery
and legacy initialize compatibility. UI resources use the negotiated MCP Apps
extension, `ui://` metadata and `text/html;profile=mcp-app`.

Setup and proof boundaries: [AGENTS.md](AGENTS.md). Architecture and usage:
[skill](skills/developer-observability/SKILL.md). No independently measured
latency/token improvement or general cross-project recommendation coverage is
claimed. Private bindings and telemetry are never part of this public package.

Design: [tool plan](docs/PLAN.md). Proof contract and bounded retrieval
measurements: [verification](docs/VERIFICATION.md). Installed/runtime observations
and screenshots remain private, not in this public repository.

### Opt-in ACU qualification run summary

`observability_diagnose(project_id="agent-plugins", format="qualification")`
returns one prepared qualification run, or a bounded list of run references
when more than one is retained. Select `run_ref` and optionally
`qualification_cell` for a single cell's
typed effect evidence (pass the returned `snapshot` as `snapshot_id`). This is separate from CI `format="cause"` and the
ordinary diagnosis view. The all-cell overview is bounded to a 3 KB wire
budget; selected evidence retains the 1.5 KB cause budget. Counts and every
required cell status remain present even if optional clues are omitted.

No automatic source enrollment. The adapter requires an owner-only 0700 parent and 0600 regular single-link file; symlinks and changed permissions or identity during collection refuse. An operator may explicitly configure a local
collector source of type `qualification`, project `agent-plugins`, and source
`agent-plugins:acu-qualification` (one private JSONL path). The optional
`runtime/qualification_emit.py` helper writes a manifest for the fixed
`acu-release-matrix/v1` suite, one independently observed receipt per cell,
and an explicit finish. Supply the verified exact running source SHA, version,
and runtime contract SHA; the helper does not test, launch or authorize the app.
It creates a new private file unless explicit `append_existing=True` is used
with an existing private complete file. No screenshot, typed text, raw args,
paths, or personal coordinates are accepted as evidence.

Before another qualification build, finish every safely independent required
cell or explicitly record its blocked reason. A blocked, unverified, missing,
or failed cell cannot qualify a release. A receipt-only success is not an
independent effect. Each cell has a fixed target, proof class and required
positive/negative facts in `collector.qualification.CELL_RULES`. Mutations
need explicit dispatched and verified success in addition to independent
effect; read-only gates require explicit no dispatch. Negative safety cells
need independent forbidden-effect absence and no dispatch (takeover also
needs observed participation). Old observations cannot be made fresh by a
new finish receipt. An earlier input must never be retried merely to complete
the matrix. An interrupted or conflicting run holds the rebuild gate. A fresh
run on another build never overwrites prior failure evidence. Imported legacy
fixture rows retain receipt recording time only; original run/time and
freshness are unknown, and no historical import can qualify a release.
