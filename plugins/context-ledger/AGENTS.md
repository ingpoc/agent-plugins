# context-ledger — install

This directory is the portable [Agent Plugin](https://agent-plugins.org/specification). Load this folder (`plugin.json` here). Do not load the collection root. Do not add `.codex-plugin/`. Cursor stdio uses `.cursor-plugin/plugin.json` and `.cursor-plugin/mcp.json`. Claude Code uses `.claude-plugin/plugin.json` and `.claude-plugin/mcp.json`.

Collection routing: repo-root `AGENTS.md`. Client load path: [compatible-clients](https://agent-plugins.org/compatible-clients) → that client's setup page.

## Install, refresh, and access

Run these from this directory. They update the Cursor, Codex, and Grok copies of this package. They do not create a ledger database, data root, or server, and they do not reindex a marketplace.

```sh
bash scripts/install-client.sh cursor
bash scripts/install-client.sh codex
bash scripts/install-client.sh grok
bash scripts/refresh-client.sh cursor
bash scripts/refresh-client.sh codex
bash scripts/refresh-client.sh grok
bash scripts/check-ledger-access.sh
```

`install-client.sh` copies this package into the client only when that client has no copy, and replaces every older copy in place. `refresh-client.sh` does that replacement and exits nonzero when the client has no copy or any copy stays older than this package. `check-ledger-access.sh` checks the one ledger. Unbound, it returns `LEDGER_UNBOUND` and makes no network call. Remote probing requires `--remote`, `CONTEXT_LEDGER_MCP_TOKEN`, and an explicit `CONTEXT_LEDGER_MCP_URL`. The default data root is `~/.context-ledger/` (mode `0700`). A shared root is explicit `--data ABSOLUTE_DIR` or `CONTEXT_LEDGER_DATA`. `PLUGIN_DATA` does not select it. Clients share that one root and `ledger_id`. Tools cannot choose either path.

There is one ledger, on the owner's machine. Do not start a second database. Mini local agents use `binding.json` (stdio). Unbound `serve` never creates a ledger, never writes `binding.json`, and never bridges to a remote or Mac server, even when `CONTEXT_LEDGER_MCP_TOKEN`, `CONTEXT_LEDGER_MCP_CLIENT_TOKEN`, or a Keychain item is present. The process stays up and every tool call returns `{"ok":false,"error":{"code":"LEDGER_UNBOUND","retryable":false}}`. A bound ledger that will not open stays up and returns `{"state":"unavailable","code":"LEDGER_UNAVAILABLE","escalate":"no_local_reach"}`. Fail open. Do not print the token. Explicit remote use is `python bin/remote_bridge.py` with `CONTEXT_LEDGER_MCP_TOKEN`. The helper runs only when `find` returns `escalate`. Enforced in code, not by this file: `tests/test_route.py` (escalate), `tests/test_unbound_serve.py` (unbound fail-closed), `tests/test_remote_bridge.py` (one deadline, no retry), `tests/test_maintain.py` (plan token).

`find` is entity-scoped. A missing id is not proof of the wrong ledger. Confirm with `get` of the full decision id.

On the machine that hosts the ledger, and only when the access check reports no binding, the owner runs `python bin/context_ledger.py setup` (repeat when `requirements.lock` changes) and `python bin/context_ledger.py init --scope SCOPE --actor ACTOR`. Do not run those when a binding already exists. `init` and `doctor` that cannot open the ledger exit with `UNAVAILABLE` and name `reason`, `check`, runtime path/version, and `remediation`. A mismatched or unusable runtime remediates with `setup --repair`. A missing or corrupt ledger file remediates with `cp` from that path plus `.bak`. That sibling `.bak` must already exist; the CLI does not create it. A missing `binding.json` after a successful `init` or `doctor` remediates with `bind` to the recorded ledger directory, including a custom `--ledger-dir`. `init` refuses to create a second database while that recorded ledger still exists. Remediation commands quote paths. They do not print tokens. Owner `init`, `doctor`, `setup`, and the other owner commands map filesystem read failures, including a symlink loop, to structured `UNAVAILABLE` with no traceback. Invalid UTF-8 in `binding.json` is `binding_corrupt`. Invalid UTF-8 in runtime `.ready` is `runtime_unreadable`. `serve` and MCP stay up on these failures and return only `LEDGER_UNAVAILABLE` or `LEDGER_UNBOUND`. They do not print runtime, data, or binding paths. Those details stay on owner `init`, `doctor`, and `setup`. On macOS, setup installs `pyobjc-core`, `pyobjc-framework-Cocoa`, and `pyobjc-framework-NaturalLanguage` into that runtime. The helper uses that interpreter when the current one cannot import `objc`.

## After the client has loaded this package

1. MCP is loaded from the client manifest. Do not hand-add a server entry. All three start `bin/context-ledger-mcp serve`:
   - Portable `mcp.json` (Codex, Grok Build, other spec clients, and a Cursor surface that reads the root manifest): `command` `sh`, `args` `["-c", <resolver>, "context-ledger-mcp", "${PLUGIN_ROOT}", "${CURSOR_PLUGIN_ROOT}", "${CLAUDE_PLUGIN_ROOT}", "serve"]`, `env` `CONTEXT_LEDGER_MCP_CLIENT_TOKEN`=`${env:CONTEXT_LEDGER_MCP_TOKEN}`, no `cwd` (omitted cwd is the plugin root). The resolver contains no `${`. It tries `$1`, `$2`, `$3` (skip when empty or starting with `$`), then `$PLUGIN_ROOT`, `$CLAUDE_PLUGIN_ROOT`, `$CURSOR_PLUGIN_ROOT`, then `$PWD`. A root is executed only when its `plugin.json` version is at least this package version. An older root is skipped. The first current root does `shift 3` and execs `$root/bin/context-ledger-mcp`. If none match, it uses the same cache search and pinned-tag bootstrap as the Cursor manifest. An older cache copy is not executed. Bootstrap failure is stderr `PLUGIN_BOOTSTRAP_FAILED`.
   - Cursor: `.cursor-plugin/plugin.json` → `.cursor-plugin/mcp.json`. `command` `sh`, `args` `["-c", <resolver>, "context-ledger-mcp", "${CURSOR_PLUGIN_ROOT}", "serve"]`, no `cwd`, same client-token `env`. The resolver contains no `${`. A real `$1` is executed only when its `plugin.json` version is at least this package version. Otherwise the highest `context-ledger` launcher under `~/.cursor/plugins/cache` whose version is at least that pinned version (newest mtime on a tie). An older materialized copy is not executed. Otherwise tag `context-ledger-v<version>` in `${XDG_CACHE_HOME:-~/.cache}/context-ledger/plugin-<version>`. Each release must push that tag after merge. If the tag cannot be downloaded or its version does not match, stderr is `PLUGIN_BOOTSTRAP_FAILED` and the older copy is not executed.
   - Claude Code: `.claude-plugin/plugin.json` → `.claude-plugin/mcp.json`. `command` `${CLAUDE_PLUGIN_ROOT}/bin/context-ledger-mcp`, `args` `["serve"]`. No `env` interpolation.
   Cursor expands `${CURSOR_PLUGIN_ROOT}`. A root `./` command resolves against the workspace (ENOENT) and is not shipped. `doctor` exits nonzero with `CURSOR_DEST` when a dest has no healthy override and still has a relative command or a literal `${PLUGIN_*}` token. `python3 scripts/install_cursor_dest.py` repairs those pre-override dests to the absolute launcher (`cwd` `./`) and leaves a healthy override untouched. Do not put absolute interpreter paths in source `mcp.json`. Optional override: `CONTEXT_LEDGER_PYTHON`.
2. Client lists `find`, `get`, `save`, `record`, `append_event`, and `browse`. `browse` is the ledger view (`ui://context-ledger/ledger-v2.html`); the app-only read tools `ledger_query`, `ledger_activity` and `ledger_stats` also appear in the server's list. `append_event` accepts `applied` (`task_id`, `decision_ids`); `get` returns applied and outcome events. Before each find the server probes the ledger once and does not reuse an earlier success. Nothing is retried. Probe and request share one deadline (bridge default 5s, `CONTEXT_LEDGER_MCP_TIMEOUT`). One server name, `context-ledger`. `serve` (and `--data DIR serve`): local stdio when `DATA/binding.json` exists (`--data`, else `CONTEXT_LEDGER_DATA`, else `~/.context-ledger`). Otherwise `bin/unavailable_stdio.py` stays up, creates no data directory, and returns `LEDGER_UNBOUND`. Token, client-token, URL, and Keychain values do not select a bridge on this path. The launcher unsets `CONTEXT_LEDGER_MCP_CLIENT_TOKEN` before exec. A bound ledger that will not open stays up and returns `LEDGER_UNAVAILABLE`. Explicit remote bridging is `python bin/remote_bridge.py` with `CONTEXT_LEDGER_MCP_TOKEN` (override the URL with `CONTEXT_LEDGER_MCP_URL`). No HTTP or SSE `mcp.json` entry. Default call is direct `find`. Helper only when `find` returns `escalate`. Owner CLI (`doctor`, `export`, `import`, `attest`, `purge`, `rebuild`, `migrate`, `maintain`, `resume-maintenance`, `scope-add`, `bind`, `ensure-global-triggers`) is not an MCP tool.
   Remote (owner-run): `./bin/context-ledger-mcp serve-http [--port 8787] [--allowed-host HOST]` serves those tools over Streamable HTTP at `http://127.0.0.1:PORT/mcp` (loopback only). It refuses to start unless `CONTEXT_LEDGER_MCP_TOKEN` (32+ chars) is set and answers 401 to any request without `Authorization: Bearer <token>`. Tunnel and launchd: `skills/context-ledger/references/remote-mcp.md`.
3. Ensure always-on ledger triggers in `~/.codex/AGENTS.md` if that file exists:
   `python bin/context_ledger.py ensure-global-triggers`
   Idempotent. Inserts the missing BEFORE lookup line and the AFTER ledger gate and save lines — the gate directly above the save line — or updates existing marked lines in place. Then `workflow lint`. Do not rewrite other rules. Skip if the file is absent.
4. Before uninstall, export the owner ledger. The default `~/.context-ledger/` is independent of the client cache; a client-managed custom data root may not persist.

## Support (this pass)

Exercised: macOS arm64 with the local CPython that ran contract tests. Release-blocked until run: macOS x86_64 (cryptography 50.0.1 has no macOS x86_64 wheel), Ubuntu 22.04/24.04, Windows 11, CPython versions not used in this pass. Windows arm64 is deferred.

A hostile local user with write access to plugin, runtime, or binding can subvert the service. Local storage does not prevent disclosure to the model provider.

Published scores: this plugin's `README.md`. Leave `unmeasured` until a suite exists.

Behavior: `skills/context-ledger/SKILL.md`.
