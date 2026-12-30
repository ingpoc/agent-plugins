# Changelog

## 0.1.73

- Diagnose an exact CI execution with bounded, provenance-checked assertion evidence, explicit unknown/conflict states, and one compact opt-in response.
- Add opt-in ACU qualification run and cell evidence with independent proof, freshness, and explicit incomplete/release gates. Historical receipts never constitute a qualified current run.

## 0.1.71

- Separate service health from evidence freshness. `/api/health` and MCP `observability_health` report process liveness plus a freshness block (snapshot and per-source fresh, stale, or missing, with age). Health ok never means the data is fresh. A missing source finding names the source, the reason, and the exact restore-and-collect command.
- Evaluate snapshot and source freshness at read time from timestamps and one clock. Future timestamps beyond 5 minutes are `unknown` with reason `future_timestamp` on health, diagnose, projects, and the Inbox.
- Resolve the findings snapshot once: `DEVOBS_FINDINGS_JSON`, then config `collector.out`, then the default collected path. Inbox uses that same file, and a future `last_collection_at` is omitted with snapshot `unknown`.
- `--no-known` and `observability_collect(include_known=false)` skip Batched Change List state as well as the other auto-discovered known local sources. `--help` names that scope.
- A source that was read successfully and has no events is `quiet`, with freshness from the last successful read. Health, Inbox, projects, diagnose, and coverage gaps use that same source state.

## 0.1.70

- Keep sidebar counts on one line, and explain that New counts issues first seen in the last 48 hours that are not flagged Regressed, while Triage counts only active issues and ones that need a decision.

## 0.1.69

- Separate triage from rechecks and verification. Show verified recoveries only in history and omit missing dates instead of showing the Unix epoch. Read dated, attributable tracker verification receipts without hiding failures.

## 0.1.68

- Put the known cause and retest directly on the top issue. Keep old project findings in the list without headlining them, and distinguish on-demand logs from missing coverage.

## 0.1.67

- Verify local API dependency recovery only from a later passing preflight in the same checkout and enrolled log. Reopen the issue when that check fails again.

## 0.1.66

- Explain observed API-test dependency failures with the safe package name and the exact verification check.

## 0.1.65

- Keep awaiting-verification findings in the list and avoid headlining older failures when project evidence is stale. Show project-specific coverage and the last recorded source event separately from the last collection. Keep findings, timelines, and coverage scoped to the selected project, even when tracker links cross projects. Stop suggesting an unnamed check.

## 0.1.64

- Restore the preview Inbox layout with its vertical action cards, timeline, views and projects, and right-hand evidence rail. Snapshot counts and filters cover all pages; failed reloads keep the last good result for the same scope.

## 0.1.63

- Richer Inbox with project navigation, scoped counts, a seven-day evidence timeline, and an adjacent issue inspector.
- Explain refused validation launches without exposing raw logs or changing collection.

## 0.1.62

- Add `register-log PROJECT PATH` to enroll a project’s background-readable JSONL source without replacing existing settings.

## 0.1.61

- Keep the last loaded Inbox visible when reloading the same filters fails; label it until a retry succeeds. Do not show the former project after a filter change.

## 0.1.60

- Keep the background job out of protected project checkout and storage scans. Report those sources as deferred and keep their prior findings, rather than hanging or presenting an empty source as healthy.

## 0.1.59

- Report the last successful collection in the Inbox and refresh every 30 minutes by default without pruning.
- Isolate missing, rotated, and non-regular project logs so one bad source cannot block the snapshot.
- Give UI and MCP the same privacy-bounded issue explanation, verification state, and suggested next check.
- Support project filtering and a Recovered view without removing history from evidence lookup.

## 0.1.58

- Open Inbox evidence in a keyboard-dismissible dialog rather than below the list.
- Keep the selected issue in viewer links across reload and browser history.
- Give matching issue names distinct IDs, priority and last-seen context.

## 0.1.57

- Give the browser and MCP App an Inbox backed by the same list/evidence tools, including a Latest sort and visible coverage gaps.
- Honor snapshot scope during evidence lookup and distinguish declared closure from an observed pass.
- Retain bounded JUnit check history across report replacement and flag later failures on the same check as regressions.

## 0.1.56

- Inbox ranking PR 3b (`inbox-priority-v2`): priority score is the PRIMARY sort key (band = f(score)); `needs_recheck` preference applies only on exact score ties. Public snapshot wire carries `ranking_version`. Fixes live Mini first-glance (recheck tier stole hero from Critical actives).

## 0.1.55

- Inbox rebuild PR 3 Astra REWORK follow-up: structural boundary fixes for F1–F4/F6 and P1–P2 (raw evidence enumeration, hash-scoped joins, path_hash authority, per-build doc cache, public redaction, wire_snapshot-only MCP/HTTP, exact snapshot binding, scoped opaque ids, timeline_day in snapshot material, public_error, real hero/deltas/BCL/timestamps); sibling production-entry tests; strengthened `mutate_inbox_pr3` with baseline/proof/pyc purge; F5 deferred to PR 4.
- Inbox rebuild PR 3: explicit `config_path` wins over stale `OBSERVABILITY_CONFIG`; public rows derive `band` from the same integer `score`; eliminate bare `inbox_ingest` imports that duplicated `_DOC_CACHE` across builds.

## 0.1.52

- Inbox rebuild PR 3: emit closed `inbox-snapshot/v1` wire from `build_inbox` (hero/counts/timeline/coverage/paging), validate real-sized corpus against the merged PR 3a contract; Astra #170 F1–F4/F6 fold-in (conservation, scoped trail joins, single authority persist, shared tracker docs, private-text redaction) with strengthened mutations and real-shaped fixtures.

## 0.1.51

- Inbox rebuild PR 3a: public Inbox snapshot wire schema (`inbox_public` + `inbox_snapshot.schema.json`), synthetic fixture, and schema-validation tests (no server/viewer emitter yet).
- Inbox rebuild PR 3: stable snapshots and scope-bound cursors (`inbox_snapshot`), compact <3KB public projection via the single `finding_text.redact` allowlist (`inbox_public`), merge-receipt dedupe, HTTP `/api/inbox` + MCP compact pages; inspect retains legacy args and never dispatches by identifier spelling. Score bands Critical≥25 / High≥20 / Medium≥15 (live Mini calibration; band derived once from integer score and carried on the snapshot).

## 0.1.50

- Inbox rebuild PR 2: global reconcile + pure ranking through `build_inbox`, owners-list indexing, hashed-job trail load, producer coverage through ingest, disposition audit; deleted `finding_to_record`/`bcl_to_record` scoring adapters.

## 0.1.49

- Inbox root-cause rebuild PR 1: typed canonical ingest (`inbox_domain` / `inbox_ingest` / `inbox_authority`), hashed BCL job ownership, write-chronology rollover, distinct collector coverage failure classes (`missing` / `skipped` / `io_error`), corpus harness and production-path boundary lint. Closures without positive verification stay Needs recheck ("Closed — verification missing").

## 0.1.48

- Codex usage via built-in OpenTelemetry: on-demand loopback OTLP/HTTP receiver (`otel-serve` on 127.0.0.1:7438, idle exit, no KeepAlive LaunchAgent), idempotent `~/.codex/config.toml` `[otel]` merge (`log_user_prompt=false`, agent responses off, `metrics_exporter` for `turn.token_usage`), maps token types to labeled `task_usage` rows; never stores prompt/response content. `launchctl` is refused unless HOME is the real user home (CI/temp HOME cannot bootstrap gui jobs). Docs: <https://github.com/openai/codex/blob/main/codex-rs/otel/README.md>

## 0.1.47

- Codex Stop hook merge is idempotent: ownership matches `codex-hook` (not only `grok-hook`), duplicate ours-only Stop groups collapse to one, and `write_codex_hooks` / `write_grok_hooks` skip rewrite when already correct (no mtime churn). `codex-hook` no longer calls `ensure()` on every Stop.

## 0.1.46

- Automatic official Cursor CLI tokens: `ensure-hooks` installs a PATH shim for `agent` / `cursor-agent` so headless `-p`/`--print` runs record the same result `usage` as `cursor-capture` without a manual wrapper (DO-19 B2). Interactive sessions pass through. Set `DEVELOPER_OBSERVABILITY_WRAP_AGENT=0` to skip.

## 0.1.45

- Cache-hit rate per harness (`cache_read / total_input`) and soft per-job token budgets for labeled usage rows via `usage-efficiency`, MCP `observability_usage_efficiency`, and `GET /api/usage` `efficiency` (DO-30).

## 0.1.44

- Automatic usage capture for Codex (Stop hook over recent session files) and Cursor (launcher fallback when `CURSOR_PLUGIN_ROOT` is unset; stop/sessionEnd also upserts `cursor_runs` with `source=hook`).
- Restores Grok Build capture: durable `~/.grok/hooks/developer-observability-usage.json` plus StopCancelled/StopFailure; root cause of the 2 Dec stop was a one-shot `grok-usage sync` with plugin-only hooks that stopped writing while new sessions remained discoverable.
- Grok Bot is not watched on the Mini. Bot usage is a bot-side feed: `grok-usage ingest-grokbot FILE.json` (schema `developer-observability.grokbot-usage.v1`); Guru wires the export after merge.
- Every new usage record carries `kind`, `project`, and `backlog_id` (DO-19, DO-29).

## 0.1.43

- Closing a finding requires a one-line fix or lesson (DO-31). Auto-recovery without one stays active/stale; `developer-observability close --finding KEY --lesson "..."` records the lesson. Existing findings are not backfilled.
- Default project coverage includes brandgpt, hisab-pune, and aadhaarchain (Open Resource Network omitted). Known collect also scans those checkouts when present under `checkout_root`.

## 0.1.42

- Daily no-LLM collect LaunchAgent is installed by `runtime/install.py` (`com.ingpoc.developer-observability.collect`). Snapshot freshness is fresh for 24h and stale after; stale queries carry a next step that forbids treating empty active counts as no issues (DO-28).
- Skill: call diagnose or issues(scope=now) only on the 2nd failure of the same step or right before a PR; check freshness first; never read the raw viewer JSON (DO-32).
- Viewer GET `/api/health`, `/api/projects`, and `/api/tasks` return JSON instead of 404 (DO-33).

## 0.1.41

- Grok Build and Grok Bot job tokens are recorded from `grok usage`, per job and per round. Unknown fields are the string `not_reported`. `grok-usage` syncs discovered sessions, `grok-hook` records the current session, and `observability_grok_runs` reads them back.

## 0.1.40

- Agent MCP issue lists for `agent-plugins` default to a compact shortlist (id, title, state, lane, needs_you); one `issue_id` returns a compact summary, and `include=trail|jobs|rollup` or `scope=all` expands only when requested (DO-27).

## 0.1.39

- Adds a project-scoped hotfix summary and dashboard card, with one verification, authorization, or rollover evidence facet loaded on demand.

- Repeated collects no longer copy every detail sidecar: sidecars carry no snapshot_id (the path names the snapshot) and an unchanged one is hardlinked from the previous snapshot, so a superseded snapshot staged in `collected/.trash` costs only the files that changed, and storage size counts a shared file once (DO-21).
- A passing test line (node/mocha tick, TAP `ok N`, jest `PASS`, go `--- PASS:`, pytest `PASSED`, unittest `... ok`, XCTest `passed`) is never a `log_error`, even when the test name says error (DO-18).
- The default view opens a project's live list: an unmerged, most recently written list beats a merged or older numbered one, so `bcl-r1` is no longer hidden by `19` (DO-23).
- A stopped, superseded or still-active verify run is no verdict: its checks count as neither a fail nor a verify, and a tracker move to regressed sourced from such a run (no real failing check beside it) no longer changes the state. Regressed follows only a real later failing check or the owner's rejection. The headline shows the regressed count, a blocked issue with no failed runs reads "Blocked on the list · no failed runs", and the merge-gate figure explains its bar on hover.
- Cursor CLI runs are captured by default. A Cursor hook records each session's model, status, duration and refusal errors (ActionRequiredError usage, plan and model-blocked refusals). `cursor-capture` and `cursor-usage --ingest` keep Cursor's own official token usage from `--output-format json|stream-json`. `cursor-usage` and `observability_cursor_runs` read runs back by run, session or time window. Cost and model version stay null because Cursor does not report them.
- Each issue can carry a root-cause trail (first failing run, root cause identified, fix verified, and regressions as new cycles) with time to root cause and time to verified, plus its linked jobs with model, version and tokens. Every value says whether it was recorded, derived from notes, or not recorded, and official and estimated tokens are never added together. The issues API and observability_issues take include=trail,jobs,rollup, GET /api/issues/<id> returns one issue's trail and jobs, and the viewer shows the same trail in the issue drawer, a three-dot cue on issue rows, and a collapsed Timing and tokens line. The emitter field contract is in docs/trail-emitter-contract.md.
- Past-round and run views cut the trail at that round or run end and show later steps as not yet at round end. A carried issue keeps the failure history from earlier PRs, jobs are credited through the lane the issue was in when they ran, step summaries are a few plain words, and the issues list no longer carries run check details, raw findings or job receipts: GET /api/issues/<id> has those, and the drawer fetches them when Raw data opens. On phones the issue title gets its own line.
- `cursor-capture` drops a leading `agent` or `cursor-agent` word after `--` (the wrapper finds the CLI itself) and records `agent --version` as `cursor_version` on wrapper-only runs, with a 5 s limit and no effect on the run if the lookup fails. Docs show `cursor-capture --format json -- --trust -p --model <model> "prompt"` (`--model`, since Cursor CLI 2026.11.19 rejects `-m`) and note that tests run with `python3 -m unittest`.
- GET /api/issues/<id> and observability_issues with issue_id return only that issue (raw finding, jobs, trail), not the whole list envelope, so opening Raw data no longer downloads every run.

## 0.1.38

- A localhost page serves the existing observability dashboard and backend on a saved loopback port for each project, never the reserved Samantha port, with text-size controls and without blocking browser zoom (DO-4).

## 0.1.37

- Official collect marks the change-list job log collected with a last event time, names token gaps from the job's model instead of a wrapper such as python3, and does not total incomplete tokens (DO-2). The issues query, used by both the agent and the dashboard, can filter a snapshot by pull request, round, stage, plugin, change class, and a time window, returning only stamped rows plus unstamped counts and a per-round timeline (DO-3).

## 0.1.36

- Collect reads the change list's job event log as a source and reports token coverage, named usage gaps, and incomplete jobs without totaling incomplete tokens (BCL-177).

## 0.1.35

- The change list's own tracker snapshot commits (only docs/triage/ paths) no longer show as unpushed-commit failures; paths are read NUL-delimited so non-ASCII and undecodable names are classified correctly, and empty or uninspectable commits still count (DO-1).

## 0.1.34

- A failure with an empty message shows its exception type and says the message was empty, and a failed connect start borrows the exception type from the error logged for the same session (DEVOBS-05).

## 0.1.33

- Failure issues show the logged error type and message (DEVOBS-05).
- Samantha sessions with requests, tool calls or replies stay in the session list on every voice model; explicit test sessions stay out of normal findings (DEVOBS-06).
- New issues for a request with no reply after three minutes, an answer that keeps going after a new request, and usage records that are all zero (DEVOBS-07).
- The large-log speed test measures processor time, so a busy machine does not fail it (BCL-82).

## 0.1.32

- Findings collected for a project directory are attributed to that project even when no projects are configured, and their issue IDs expand in diagnosis; triage explains how to read and fix unassigned findings (BCL-77).
- A pytest run gives one finding per failing test. Summary lines such as "2 failed, 41 passed" are not findings, and a log failure is merged with its JUnit result only when both belong to the same run (BCL-78).
- The suggested fix for a failing test names the test and quotes its assertion; the CI log is mentioned only for CI check sources (BCL-79).

## 0.1.31

- Route triage and task-usage guidance through explicit skill references.

## 0.1.30

- Count child agent spawns in captured Codex runs, accept a task only from a passing separate verifier receipt (the verifier must be a different file), report a task complete only when nothing is missing, and leave incomplete tasks out of token and duration totals while counting them as excluded.

## 0.1.29

- Treat sources read in the current collect as collected, scope coverage by project, and group retired legacy snapshot gaps.
- Add run-indexed task lookup, bounded task facets, compact coverage, and snapshot-bound detail sidecars while retaining reads of old monolithic findings files.
- Join tool lifecycle events by call ID, include task outcomes and Ledger summaries, and list tasks newest first (failures via status=failure) and accept a raw run_id wherever a run_ref is expected.
- Build the task Ledger summary field by field so the result row's status and decision count win over the start row.
- Report ledger_decision_id_missing only when a Ledger lookup returned decisions.
- After a fresh collect, the coverage line uses that collect's sources and heartbeats — the same snapshot freshness uses — and only mentions a legacy snapshot when that snapshot is the data being served.
- Collect parses each source once, stores compact events, writes sidecars without null fields, and skips walking kept snapshot trees during prune.
- Live measurements (Mac Mini, 2026-11-12, ~59k events, same method as the tool: `/usr/bin/time -l` on collect with `--project-dir`): collect 9.26 s / 298 MB RSS -> 6.7 s / 223 MB; session sidecars 67.9 MB -> 42.2 MB; prune on a collected dir with 25 staged snapshots 14.3 s -> 0.7 s (the 22.7 s / 353 MB live collect was this prune plus collect). Still above the 150 MB RSS aim because analysis holds the event set, including layout payloads.
- Link CI check logs to explicit reporter attempts and move superseded snapshot sidecars into retention staging.
- Match CI and JUnit fix guidance to the finding kind: failure, latency hotspot, or redundancy.
- Live measurements (Mac Mini, 2026-11-11, ~45.5k events, 62 findings, before = 0.1.28): `findings.json` 81.3 MB -> 0.42 MB (session/scope/task detail now in lazily read per-snapshot sidecars, 57 MB / 323 files on disk vs 81 MB before); collect 6.1 s / 295 MB RSS -> 5.5 s / 250 MB; `observability_issues` 22.4 KB -> 19.8 KB (Samantha) and 17.7 KB -> 15.1 KB (agent-plugins), coverage block ~2.5 KB -> one line under 100 B, read latency 483 ms -> 7 ms; one task view: Samantha 1.7 KB (the session view was 72 KB) and a CI run 3.8 KB, each naming the first failing step and its typed error.

## 0.1.28

- Reject malformed-stream totals for direct measurement and expose bounded failed-event usage observations.

## 0.1.27

- Expose individual Codex captures and record artifact-bound external checks with explicit evidence limits.

## 0.1.26

- Reject private summary fields and avoid reporting totals for ambiguous or failed turns.

## 0.1.25

- Report failed task-usage persistence as a capture failure.

## 0.1.24

- Add opt-in Codex task usage capture and a read-only usage view.

## 0.1.23

- Prioritize active diagnosis findings and explain when CI test failure output was not retained.

## 0.1.22

- Attribute events and timeline items to the installed build identity.
- Trace browser begin/act/end and Ledger select/save/supersede stages with opaque ids.
- Add task identity, run duration, first failed stage and evidence completeness to session summaries.

## 0.1.21

- Filter collected observations by project, observed version and attribution, keeping unknown versions separate.
- Add version-aware diagnosis and dashboard filtering; scoped views exclude legacy primary findings and do not verify deployments.

## 0.1.20

- Keep routine diagnosis guidance concise and load specialized guidance on demand.

## 0.1.18

- Show privacy-bounded Ledger scope categories in task timelines.

## 0.1.17

- Collapse explicitly identified mirrored startup events while retaining provenance.

- Add task-linked summaries, Ledger diagnostics, microphone state, and island transition evidence.

## 0.1.15 (2026-11-06)

- Offer a compact session summary with event, failure, Ledger, outcome, and version counts.

## 0.1.14 (2026-11-06)

- Preserve native action events in session timelines and paginate collected session events.

## 0.1.13 (2026-11-06)

- Expose task outcomes in session timelines and add opt-in, bounded error and Context Ledger diagnostics.

## 0.1.12 (2026-11-06)

- Add bounded session stage timing and privacy-safe ledger metadata.

## 0.1.11 (2026-11-06)

- Preserve occurrence-level evidence, attribution and bounded layout diagnostics.

## 0.1.10 (2026-11-04)

- Island activity: every MCP tool call posts `call_started` / `call_finished` for `developer-observability` with the calling harness, so the ACU Dynamic Island (agent-computer-use 0.2.87) shows its trace-waterfall mark outside on the right while a call runs, and nothing inside the pill. Posting never fails a tool; set `DEVELOPER_OBSERVABILITY_ISLAND=0` to turn it off.

## 0.1.9 (2026-11-04)

- Reads Samantha's rotated logs. agent-computer-use 0.2.86 rotates `samantha-activity.jsonl` and `voice.log` at 50 MB and keeps 5 gzipped copies (`samantha-activity.1.jsonl.gz` … `.5`, `voice.1.log.gz` …). The built-in Samantha sources now include those copies, oldest first, and a plain `.N` a crash left before its gzip. They are read under the live file's source id, so coverage and issue IDs stay one source per log. `.gz` files are streamed with `gzip`.

## 0.1.8 (2026-11-04)

Automatic clearing and storage visibility (Guru 2026-11-04 11:39 IST):

- New `runtime/collector/retention.py` (stdlib only). It runs at the end of every `observability_collect`, and on demand through the new `observability_storage` tool (`dry_run`, default true) or `bin/developer-observability collect --storage [--prune]`.
- What it clears: the collector's own outputs keep the live `findings.json` and drop snapshots and scratch older than 7 days; plugin caches (`~/.cache/observability`) drop files older than 7 days, while backups and configs (`*.bak*`, `config*.json`, `*.toml`) are kept for 30 days; configured `retention.trace_paths` (none by default) keep 7 days.
- How it clears: expired files are moved to `~/.Trash/developer-observability-pruned/<stamp>/`, never `rm`'d. A run stops moving once that folder holds `max_trash_bytes` (2 GiB), and the result reports `capped`. Space comes back when the Trash is emptied.
- Hard exclusions, which are never moved or written: every `[protected].paths` entry in `~/.agents/machine.toml` (read on each run and skipped quietly when the file or list is missing), `~/.cache/macos-cua` and other ACU-owned dirs, Samantha's `samantha-activity*.jsonl` and `voice.log` (Samantha/ACU rotates them), the runtime venv and `~/.config/developer-observability`. Tests cover each exclusion.
- Storage report: disk use of collector outputs, the runtime venv, plugin caches, trace dirs, the pruned-trash folder, Samantha log sizes (stat only) and any Apple container VM named `*signoz*`. A path over `retention.warn_bytes` (1 GiB) becomes a `storage` finding (`observability_issues kind=storage`).
- Settings live in config `retention` (`enabled`, `days`, `backup_days`, `cache_dirs`, `trace_paths`, `trash_dir`, `max_trash_bytes`, `warn_bytes`), and each has a default.

## 0.1.7 (2026-11-04)

Found by replaying Samantha session ca44bfcb (2026-11-03 23:44–23:47 IST):

- Root-cause rollup: errors of one subsystem (tool family such as `ledger_*`, or a `<family>_*error` kind) in the same session and turn within 30 s become one finding. The root is the internal error (for example `ledger_helper_error`), else the first error; the other errors are attached as `effects` (`count`, `incidents`, `calls`, `retries`, `kinds`) and the tool calls of that incident are not reported again as redundancy. One ledger save failure was 5 findings; it is now 1.
- Duplicate calls: a `tool_start` is a duplicate only when the tool and its normalized arguments match (arguments from the row or its `*_call` companion). A repeat with different or unknown arguments is a `retry`.
- Failure ownership: tool and app errors are `app_error`. `collector_failure` is only the collector's own parse or IO errors (unparsed rows, missing or unreadable sources), one finding per source.
- Stable ids: finding ids are hashes of project, kind and the normalized signature, never timestamps, rows or counts; ids match across runs (tested).
- New `turn_latency` finding: each session's slowest turns over 10 s (top 3, with the tools and error count of each turn).
- New `island_layout` finding from the `island_layout` activity event (schema 1): a visible overlay with `expected_inside_island` outside the island rectangle (2 pt tolerance), or any visible rectangle off its screen. One finding per overlay kind and violation.
- `observability_issues`: `limit` accepts 1–100; larger values clamp to 100 with `limit_note`. Error hints name the real fix (`invalid_limit` no longer suggests checking the backend or Decider).

## 0.1.6 (2026-11-03)

- `observability_issues`: `active`, `by_status` and `by_source` are computed over the filtered rows (status and kind), so `total == sum(by_status) == sum(by_source)` for every query. `by_kind` stays the breakdown before the kind filter.
- Text-log prose that names a phase in words (`mic preflight failed: …`, `voice-cua stack: mic preflight failed`) joins the structured failure of that phase in the same session instead of forming its own findings; the cluster keeps the counted source's name and message.

## 0.1.5 (2026-11-03)

Collector accuracy, so a finding shows whether a fix worked:

- One root-cause cluster per cause: the same failure logged as a startup step, a `realtime_error` and two voice.log lines counts once per session (largest source wins). Payload dumps after the reason (headers, dicts) no longer split clusters; status codes still do (403 ≠ 429).
- `island_error_raw` is a mirror, not a failure (counted as `mirrors` in collector stats); `tool_error` with `needs_confirmation` is not an error.
- Latency only from real durations (`speech_to_playback_ms`, `latency_ms`, `duration_ms`, ok `step_ms` of non-terminal phases). Close/exit/done/error/idle spans are excluded. Hotspots report p50/p95/n against `collector.latency_threshold_ms` (default 1 s; tests/CI use `collector.test_latency_threshold_ms`, default 60 s); no per-project cap.
- Status: `active` = seen in the last `collector.active_window_h` (default 24 h). When sessions carry a `version`, failures get `by_version` and `before_after`, and a failure with none on the latest version is `recovered`. Causes such as `no_input_device` become their own `environment_condition` finding.
- No silent cap: every finding is written, ranked (`rank`) and paginated. `collect` returns `total`/`active`/`by_status`; `observability_issues` adds `active`, `by_status` and `by_source` (collector/primary).
- Test sessions (`purpose=self_test`, canned RIGHT/WRONG replies with ≤ 2 ms responses) are excluded by default across sources; `--include-tests`, `include_tests` (MCP) or `collector.include_tests` include them.
- Duplicate-call redundancy uses `tool_start` only (companion `comet_call` rows doubled every call).

## 0.1.4 (2026-11-03)

- Portable collector bundled in `runtime/collector/` (stdlib only, OS-neutral): JSONL logs, text logs, JUnit XML, agent-plugins `check.py` CI logs, git state and `hygiene --json` reports.
- Finding kinds: `failure` clusters, `latency_hotspot` (p50/p95/max, n >= 5, p95 >= 1 s) and `redundancy` (bursts, retries, duplicate calls), each with `file:line` evidence pointers and a project tag (`owner:<project>`).
- Writes its own `~/.local/share/developer-observability/collected/findings.json` (0600, atomic); the read side merges it with an existing producer's file, so the Kindle/Mac collector keeps working unchanged.
- New MCP tool `observability_collect` and CLI `bin/developer-observability collect [--project-dir DIR] [--source TYPE:PATH:PROJECT] [--no-known]`; `observability_issues` gains `kind`, `by_kind` and `slowest`.
- Attribution fallback: worktree-style labels `<project>-<task>` resolve to the configured project.
- Privacy: transcript and audio fields are never read into findings; token-like strings, emails, bearer values and home paths are scrubbed.

## 0.1.3 (2026-11-03)

- Restored to the collection. Self-contained: the read-side backend (`observability_api`, `contract`, `finding_text`, `recommendations`) is vendored in `runtime/backend/` from the producer project (kindle-project on Cursor Origin, 5e9c459, same bytes as cf2b097); no external checkout is imported.
- One install step: `runtime/install.py` creates the pinned venv and writes a default config only when none exists.
- Generic config: home-relative data dir, optional Decider, project discovery from findings; `configure.py` takes `--runtime`, `--decider`, `--project`, `--no-discover`, `--print`.
- Empty state with a producer hint when no `findings.json` exists; `optional_services` reports producer and Decider presence.
- Manifests without `cwd`: sh resolver for spec clients and Cursor, plus Claude Code and Grok manifests.
- Tests: ported backend tests, manifest/resolver, install and drift checks.

## 0.1.2

- Unreleased branch build (MCP Apps dashboard, occurrence timeline, privacy hardening).
