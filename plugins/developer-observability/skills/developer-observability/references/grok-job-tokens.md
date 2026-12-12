# Grok job tokens

Grok Build job tokens come from `grok usage`. Grok Bot tokens do **not** come from Mini session dirs or transcript JSONL (those have zero usage fields). Bot usage is a **bot-side feed**: the Grok Bot app's own per-bot / per-routine / per-day usage report, exported as JSON and ingested here. Guru wires that export after merge.

This plugin stores ledgers per job and per round. It does not estimate tokens or invent numbers from transcripts.

## How a job is recorded

- **Grok Build (this session, automatic):** Plugin `hooks/hooks.json` and durable `~/.grok/hooks/developer-observability-usage.json` (written by `bin/developer-observability ensure-hooks` or the first `grok-hook`) run `bin/developer-observability grok-hook` on `Stop`, `StopCancelled`, `StopFailure`, `SubagentStop` and `SessionEnd`. The durable file is required because plugin-only hooks stopped writing after the 2026-12-02 sync while new sessions kept appearing. The hook asks `grok usage` for `GROK_SESSION_ID` (or `session_id` on stdin) and stores the normalized ledger. Prompt text is ignored. The hook prints `{}` and exits 0, so it does not block the turn.
- **Grok Build (discovered sessions):** `bin/developer-observability grok-usage` finds session ids from `usage.json` or `summary.json` under `GROK_HOME/sessions` (default `~/.grok/sessions`). It then runs `grok usage <id>` for each id. The files are how an id is found. The numbers come only from the command. **Do not watch `~/.grokbot` on the Mini** — Bot is not there.
- **Grok Bot (bot-side export only):** `bin/developer-observability grok-usage ingest-grokbot FILE.json` loads a per-bot / per-routine / per-day JSON export from the Grok Bot app. Product is always `grok-bot`. Default label kind is `routine`. There is no Mini watcher and no live Bot data until Guru connects the export.

## Grok Bot export schema (`developer-observability.grokbot-usage.v1`)

Single row or `{ "schema": "...", "rows": [ ... ] }`:

| Field | Required | Notes |
| --- | --- | --- |
| `schema` | yes on envelope | `developer-observability.grokbot-usage.v1` |
| `bot_id` | yes | short id (`[A-Za-z0-9][A-Za-z0-9._:-]{0,47}`) |
| `routine_id` | yes | same charset |
| `day` | yes | `YYYY-MM-DD` (UTC day of the report) |
| `tokens` | yes | official parts: `inputTokens`, `outputTokens`, `cachedReadTokens`, `cacheCreationTokens`, `totalTokens`; optional `reasoningTokens`. Flat `input`/`output`/`cache_read`/`cache_write`/`total` also accepted. |
| `kind` | no | `routine` (default) or `job` |
| `bot_name` / `routine_name` | no | display only |
| `project` / `backlog_id` | no | else env / unknown |
| `cost_usd` | no | official when present |

Job id stored: `gb:{bot_id}:{routine_id}:{day}`. Fixture: `tests/fixtures/grokbot-usage-day.json` (fixture-only; not live Mini data).

## Task labels

Every stored job carries `kind`, `project`, and `backlog_id`. Set them with `--kind` / `--project` / `--backlog-id`, or env `OBSERVABILITY_TASK_KIND`, `OBSERVABILITY_PROJECT`, `OBSERVABILITY_BACKLOG_ID`. Otherwise the writer derives project/backlog from the workspace path when it can, else stores `unknown`.

## Fields

`model_version` is `not_reported`. Any other field the ledger does not provide is the string `not_reported`, including tokens and cost. `cost` is `costUsdTicks` or `total_cost_usd_ticks` divided by 1e10 when that integer is present. A missing cost is `not_reported`, including when `cost_is_partial` or `usage_is_incomplete` is set. Zero ticks is a real zero.

Token parts are `uncached_input`, `cache_read`, `cache_write`, `output`, `reasoning` and `total`. They are official only when the ledger's own total matches one of its two shapes: `total = input + output` with input covering the cache buckets, or `total = input + cache_read + cache_write + output`. Otherwise every token part is `not_reported`. `reasoning` is a subset of `output` and is not added into `total`. The job total is the session object. A round total is that turn. They are not copied onto each other.

`tokens_source` and `cost_source` are `official` or `not_reported`. `rounds_source` is `official` when `turns` is present and `not_reported` when the ledger has no turn list (a headless result with only a session total).

## Read back

`bin/developer-observability grok-usage show [--job ID] [--product grok-build|grok-bot]`, or MCP `observability_grok_runs(job_id, product, limit, refresh)`. `refresh` true runs `grok usage` again (Build only). The default reads the table `grok_jobs` in `~/.local/share/developer-observability/task-usage.sqlite3` (mode 0600). `GET /api/usage` includes the same rows under `grok` and does not call `grok`.

`grok-usage capture SESSION` records one Build id. `grok-usage ingest FILE` records a saved `grok usage` JSON object. `grok-usage ingest-grokbot FILE` records a Bot app export. `ensure-hooks` installs the durable Grok and Codex hook files without overwriting foreign handlers.

## Tests

From `plugins/developer-observability`: `python3 -m unittest discover -s tests`. Do not use pytest here; its global plugins fail to load.
