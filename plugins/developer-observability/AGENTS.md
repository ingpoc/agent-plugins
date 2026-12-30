# Developer Observability — installation

Install this portable package through the client's marketplace. The collection
root is not a plugin. The package is self-contained: the canonical read-side
backend lives in `runtime/backend/` and reads a prepared `findings.json`. A small
stdlib collector (`runtime/collector/`, `observability_collect`,
`bin/developer-observability collect`) writes its own
`~/.local/share/developer-observability/collected/findings.json`, merged on read;
it never writes another producer's file.

1. Run `python3 runtime/install.py` (Python 3.11+) from the installed plugin
   folder. It installs pinned requirements in
   `~/.local/share/developer-observability/runtime` without changing global
   Python, writes a default `~/.config/developer-observability/config.json`
   only if none exists, and installs a twice-hourly no-LLM collect LaunchAgent
   (`com.ingpoc.developer-observability.collect`). Scheduled runs scan background-safe application sources without pruning. Project checkout and storage scans run in the foreground and are marked deferred otherwise. It never overwrites a
   config. `OBSERVABILITY_PYTHON` may select another interpreter with the
   same dependencies; the launcher fails loud when the runtime is absent.
   Pass `--skip-schedule` to skip the LaunchAgent.
2. Optional binding: `python3 runtime/configure.py --runtime DIR [--decider PATH]
   [--project id,label=Name,labels=a|b,owners=owner:x] [--no-discover]` before
   the first install, or edit the config by hand. `OBSERVABILITY_CONFIG` selects
   another config. No secrets belong in it. Known producer paths (the Kindle
   snapshot runtime, the Mac Decider skill) are detected when present.
   To add a project log to an existing config, run
   `bin/developer-observability register-log PROJECT /absolute/path/events.jsonl`.
   Use a stable local file outside protected macOS folders. The command does not start the app or a new collector; check the project source in Coverage after the next run. Log enrollment does not continuously probe HTTP health. For a JSONL log that is written only when a command or app runs, set `"on_demand": true` on that source in the collector config. A readable idle log is not a coverage failure or proof that the app is healthy.
3. Project discovery names projects from each finding's reported project label,
   else its `owner:` ref; configured IDs win. Unassigned findings are counted,
   not guessed. Default coverage includes brandgpt, hisab-pune, and
   aadhaarchain; Open Resource Network is omitted on purpose (DO-31).
4. Closing a collector finding (status recovered) requires a one-line `fix` or
   `lesson`. Auto-recovery without one stays active/stale. Record a lesson with
   `bin/developer-observability close --finding KEY --lesson "..."`; do not
   fabricate lessons for old rows (DO-31).
5. Manifests: root `mcp.json` (sh resolver over `${PLUGIN_ROOT}`,
   `${CURSOR_PLUGIN_ROOT}`, `${CLAUDE_PLUGIN_ROOT}`, failing with
   `PLUGIN_ROOT_UNRESOLVED`), `.cursor-plugin/`, `.claude-plugin/`, and Grok's
   `.mcp.json`. No manifest sets `cwd`. Verify the listed tools, including
   `observability_tasks`, `observability_task`, and `observability_task_detail`,
   through the installed client. Without any findings the projects call returns
   `data_source.status = no_findings` and a hint; that is not a failure of the
   plugin, and it is not data. Never mark data available from health alone.
   For "what happened in task X," start with `observability_tasks` or
   `observability_task`; use `observability_diagnose` for triage.
6. The dashboard uses MCP Apps (`io.modelcontextprotocol/ui`,
   `text/html;profile=mcp-app`). Hosts without Apps still receive structured
   tools. A plugin listing does not prove host rendering; test it separately.
   The loopback viewer also serves GET `/api/health`, `/api/projects`,
   `/api/tasks`, `/api/issues`, and `/api/usage`. MCP `observability_health`
   returns the same split: `ok`/`liveness` mean the service answered;
   `freshness.snapshot` and `freshness.sources` say whether evidence is fresh,
   stale, or missing. Health ok is not freshness. A missing source finding names
   the source, why it is missing, and the exact collect command to restore it.

Build UI only after edits: `npm ci --ignore-scripts && npm run build`.
The prebuilt self-contained `ui/dashboard.html` ships; runtime needs no Node or
CDN. Tests: `python3 -m unittest discover -s tests` with the plugin runtime;
`tests/test_drift.py` asserts the canonical-source record in
`runtime/backend/VENDORED.json`. Package
validation is owned by collection `scripts/check.py`. `tests/serve_host.py` is
an optional loopback acceptance host, not a production service.
The Inbox layout uses the current server snapshot for counts and timeline; it
shows issue evidence alongside the list on wide screens and in a dialog on
narrow screens. A failed refresh preserves only that filter’s last good snapshot.

No credential collection, repair execution, collector restart or arbitrary log
reader is exposed. Default evidence is concise; `include_diagnostics=true`
returns bounded, credential-redacted recorded errors and Context Ledger results.
Transcripts and prompts are never collected. No MCP tool authenticates repair
acceptance.
