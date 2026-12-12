# Grok job tokens

Grok Build and Grok Bot job tokens come from `grok usage`. The command is the ledger. This plugin stores that ledger per job (one session) and per round (one turn). It does not read `usage.json`, sum turns into a job total, or estimate tokens.

## How a job is recorded

- **This session (automatic):** Plugin `hooks/hooks.json` and durable `~/.grok/hooks/developer-observability-usage.json` (written by `bin/developer-observability ensure-hooks` or the first `grok-hook`) run `bin/developer-observability grok-hook` on `Stop`, `StopCancelled`, `StopFailure`, `SubagentStop` and `SessionEnd`. The durable file is required because plugin-only hooks stopped writing after the 2026-12-02 sync while new sessions kept appearing. The hook asks `grok usage` for `GROK_SESSION_ID` (or `session_id` on stdin) and stores the normalized ledger. Prompt text is ignored. The hook prints `{}` and exits 0, so it does not block the turn.
- **Every discovered session:** `bin/developer-observability grok-usage` finds session ids from `usage.json` or `summary.json` under `GROK_HOME/sessions` (default `~/.grok/sessions`) and, when that directory exists, `GROK_BOT_HOME/sessions` or `~/.grokbot/sessions`. It then runs `grok usage <id>` for each id. The files are how an id is found. The numbers come only from the command.
- A Grok Bot job is the same ledger with product `grok-bot`: a bot model id, a session under the bot home, or `GROK_OBSERVABILITY_PRODUCT=grok-bot`. Default label kind is `routine` for bot and `job` for build. No second row format. A session that was not discovered and was not the hook's session is not recorded.

## Task labels

Every stored job carries `kind`, `project`, and `backlog_id`. Set them with `--kind` / `--project` / `--backlog-id`, or env `OBSERVABILITY_TASK_KIND`, `OBSERVABILITY_PROJECT`, `OBSERVABILITY_BACKLOG_ID`. Otherwise the writer derives project/backlog from the workspace path when it can, else stores `unknown`.

## Fields

`model_version` is `not_reported`. Any other field the ledger does not provide is the string `not_reported`, including tokens and cost. `cost` is `costUsdTicks` or `total_cost_usd_ticks` divided by 1e10 when that integer is present. A missing cost is `not_reported`, including when `cost_is_partial` or `usage_is_incomplete` is set. Zero ticks is a real zero.

Token parts are `uncached_input`, `cache_read`, `cache_write`, `output`, `reasoning` and `total`. They are official only when the ledger's own total matches one of its two shapes: `total = input + output` with input covering the cache buckets, or `total = input + cache_read + cache_write + output`. Otherwise every token part is `not_reported`. `reasoning` is a subset of `output` and is not added into `total`. The job total is the session object. A round total is that turn. They are not copied onto each other.

`tokens_source` and `cost_source` are `official` or `not_reported`. `rounds_source` is `official` when `turns` is present and `not_reported` when the ledger has no turn list (a headless result with only a session total).

## Read back

`bin/developer-observability grok-usage show [--job ID] [--product grok-build|grok-bot]`, or MCP `observability_grok_runs(job_id, product, limit, refresh)`. `refresh` true runs `grok usage` again. The default reads the table `grok_jobs` in `~/.local/share/developer-observability/task-usage.sqlite3` (mode 0600). `GET /api/usage` includes the same rows under `grok` and does not call `grok`.

`grok-usage capture SESSION` records one id. `grok-usage ingest FILE` records a saved `grok usage` JSON object. `ensure-hooks` installs the durable Grok and Codex hook files without overwriting foreign handlers.

## Tests

From `plugins/developer-observability`: `python3 -m unittest discover -s tests`. Do not use pytest here; its global plugins fail to load.
