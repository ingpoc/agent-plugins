# agent-computer-use

AX-first MCP tools for native macOS; optional bundled Samantha voice.

Portable [Agent Plugin](https://agent-plugins.org/specification). Install: [`AGENTS.md`](AGENTS.md). Collection routing: repo-root `AGENTS.md`.

## Quickstart

`PLUGIN` = installed plugin's absolute path. MCP server: `agent-computer-use`.

1. **Install check:** client lists `state` and `act`; otherwise [install](AGENTS.md) and restart client.
2. **Status:** `"$PLUGIN/bin/acu" status --short`. Exit 0 → native actions ready; nonzero → follow printed fix. First use/failure only. Full JSON: `"$PLUGIN/bin/acu" status --json`.
3. **First action:** when authorized, MCP `act`; batch same-app steps. Unknown labels → one MCP `state` `{"app":"Calculator"}` first.

   ```json
   {"app":"Calculator","steps":[{"op":"click","label":"7"},{"op":"click","label":"Multiply"},{"op":"click","label":"8"},{"op":"click","label":"Equals"}],"expect":{"text":"56"}}
   ```

   Done only when `ok:true` and `verified:true`; reuse returned delta. `expect`: new text versus before-state.
4. **Failure:** read `error_type` + nearby context. `target_missing` / `stale_id` → at most one fresh `state`; retry only if target is clear. `verification_required` → add `expect`. `expect_unverified` / timeout → inspect state once; never blindly replay. `PERMISSION_MISSING:<name>` or service failure → repeat compact status. More: [troubleshooting](skills/macos-cua/references/troubleshooting.md).

## Overview

**Tools.** `voice_control`: Samantha through menu supervisor. Read-only `sessions`: local agent sessions and harness processes. [Operating skill](skills/macos-cua/SKILL.md). Samantha: `runtime/voice-cua/`, GPT-Live-1 or Grok Voice 3.0.

**Requirements.** macOS 13 or later (tested on Apple silicon), `python3` on `PATH`, and the CUAService helper app (**Agent Computer Use.app**) installed. Permissions: once, in onboarding. macOS only.

**Install.**

1. Install the `agent-computer-use` plugin from this repository's marketplace. Per-client commands (Codex, Cursor, Grok Build, Agent Plugins Installer): root [`README.md`](../../README.md#install).
2. Install CUAService. Testers use the notarized build from the repository's GitHub release (download the DMG, drag **Agent Computer Use** to Applications, open it). Maintainers can build from source with `python3 skills/macos-cua/service/install_service.py --team <YOUR_TEAM_ID>`. Needs Xcode Command Line Tools and a code-signing identity for that Apple Developer team.
3. Grant permissions in the onboarding window (it opens on first launch; also ACU Settings › Computer Use). Required: **Accessibility** and **Screen Recording** (quit and reopen Agent Computer Use after granting Screen Recording; macOS applies it only on relaunch). **Automation**, per app, the first time an agent drives that app (for example Music, Finder, Comet, System Events). Optional: **Microphone** (Samantha voice only), **Calendars** and **Focus** (island extras). All prompts are macOS's own.
4. Restart the client. Expect four tools: `state`, `act`, `voice_control`, and read-only `sessions`.

**Configuration.** None required. `AGENT_COMPUTER_USE_PYTHON` picks the Python interpreter. `ACU_SPEED` (`deliberate`, `balanced`, `fast`; default `balanced`) sets MCP `act` pacing; an `act` `speed` param overrides it. Fast shortens settle and verify waits and still verifies. For voice only, store an OpenAI API key (GPT-Live-1) or an xAI API key (Grok Voice 3.0) in the macOS login Keychain with the `runtime/voice-cua` secrets CLI. `runtime/voice-cua/config/secret-templates/` holds metadata only (label, Keychain service, account) and never a value.

**Island startup visibility.** The status reflects AppKit readback, not order intent. If a new panel refuses ordering through the next environment timer, only that panel is replaced once; a continuing refusal is reported without restarting CUAService.

**Network endpoints and credentials.** `state`, `act`, `voice_control`, and `sessions` stay on the machine. They talk only to local CUAService; nothing is uploaded. Samantha's `voice_cua.live_session.LiveSession` runtime uses GPT-Live 1 at `wss://api.openai.com/v1/live/sessions` with the Keychain OpenAI key (or, if you pick Grok Voice, `wss://api.x.ai/v1/realtime` with a Keychain xAI key). Developer-only benchmark `skills/macos-cua/scripts/bench_jev_act.py` calls `https://ai-gateway.vercel.sh` with your own gateway key. Runtime counters/logs stay local under `~/.cache/macos-cua/`. No remote telemetry.

**Testing.** From this directory: `python3 -m unittest skills/macos-cua/tests/test_plugin_package.py skills/macos-cua/tests/test_jev_act.py skills/macos-cua/tests/test_cua_service_health.py`. Live check: quickstart step 3; display should read 56.

**License.** MIT (repository root [`LICENSE`](../../LICENSE)).

## Local RPC security

The computer-use RPC endpoint uses an owner-only directory (0700), socket (0600), and kernel peer credentials to accept only the service user's connections. Startup refuses a non-socket or symlink at the endpoint and fails if the listener cannot be secured. This boundary separates macOS users; processes running as the same user retain access.

Requests are limited to 8 MiB, with a 10-second deadline for a new connection's first request or an incomplete frame. Healthy persistent connections may remain idle, and complete requests may run longer. The listener admits at most 64 connections and eight concurrent requests per connection; malformed frames and excess requests close that connection. These limits bound resource use rather than guaranteeing protection from a malicious process running as your user.

## Samantha and Context Ledger

When the local Context Ledger plugin is installed and bound, Samantha can use a separate low-cost helper to find applicable project decisions and capture a durable user decision. She loads the tools when needed, checks for a relevant existing decision before saving, and treats retrieved records as evidence. Capture currently requires the user to name the project in the latest complete statement; unsupported or unclear scope is refused. Temporary or private decisions are not captured. A lost save response is reported as unknown and blocked from automatic retry until investigated. The helper requires an OpenAI API credential and incurs a separate model call; missing access returns unavailable.

## Package boundary

Cursor/portable MCP loading and stale Cursor copy migration: [`AGENTS.md`](AGENTS.md).

`runtime/voice-cua/` owns Samantha's Python runtime, metadata-only secret templates, unit test, and PyInstaller builder. `skills/macos-cua/service/install_service.py` builds that packaged source into the signed nested `voice-cua.app`; it does not search for a sibling repository or fall back to system Python.

## Dynamic Island (island-post)

CUAService (the Agent Computer Use menu bar app) hosts the island from launch, Samantha or not. Menu: **Show Island in Menu Bar** (default on), **Settings…** (⌘,: the one ACU Settings window — island, Samantha voice, AI agents, Computer Use permissions; also `macos-cua settings [pane]`), Samantha on/off.

### Deep link

Open the island unlock window from a browser or shortcut with **`acu-island://unlock`**. If the island is locked, ACU shows the normal unlock sheet. If it is already unlocked, ACU still opens the window and shows **Your island is already unlocked.** Other `acu-island` paths are ignored.

**Transports.**

- **Local socket (default for `island-post` and Samantha's helper):** `~/Library/Application Support/CUAService/island.sock`, directory 0700, socket 0600. CUAService checks each peer's uid with `getpeereid()`. The client reads nothing from the Keychain, so macOS never shows a Keychain dialog. CUAService accepts a source once it is set up (ACU Settings → AI Agents → source → **Rotate**; Samantha's is created when you turn her on), and the source's toggle and attention cap still apply.
- **HTTP `127.0.0.1:8777` with `Authorization: Bearer <token>`:** for other harnesses (`island-post --http` too). The token sits in the Keychain (service `samantha.island`, account `samantha`/`grok`/`cursor`/`codex`). The item trusts only CUAService, so reading it with `/usr/bin/security` prompts. Use the socket where you can. Loopback only: `Origin` headers and non-loopback `Host` are rejected. Unsigned requests get 401 unless the local-dev flag `island.hub.allowUnsignedLocalDev` is on (off by default).

A source switched off in AI Agents gets 403. Approval and choice cards also need "Can raise approval cards" and an attention cap of Attention or higher.

```sh
cp bin/island-post ~/.local/bin/   # once
island-post --source grok-bot --kind running --title "Booking table" --app Comet
island-post --source dot --kind working --title "Dot run" --id dot-1
island-post --source cursor --kind approval --id deploy-1 --title "Deploy to staging?" --detail "Targets: api, worker, scheduler" --wait 120
island-post --source grok-bot --kind choice --id q1 --prompt "Which do you prefer?" \
    --option "Looks great=great" --option "Needs work=needs_work" --allow-text --wait 300
island-post --source codex --kind clear --id deploy-1
```

**Choice cards** (`--kind choice`, implied by `--prompt`/`--option`):

- Options: up to 6 `--option label=value`, plus `--multi`, `--allow-text`, `--primary <value>` and `--danger <value>`.
- Compact island: the source icon and one amber mark (a count badge instead when 2+ cards wait). Other sources get one circle each on the left (max 3 + "+N"). With music playing, a choice card shares the pill (Duo: artwork lead, source + mark trail); an approval takes the whole pill.
- Arrival: a soft Tink (ACU Settings → General → Mute agent prompt sound; silent when the source app is frontmost) and a 4 s **Quick Peek** of the card (never key). It re-peeks at +2 min and at T-60 s, max 3, and holds off while the owner is typing in the source chat app. Hovering a peek pins it.
- Opening: a click anywhere on the pill (including the strip above it) opens the card and makes it key: keys 1–6 pick options, Return sends, Shift-Return adds a line, Esc hands focus back. Approval cards still open on their own and jump the queue.
- Card layout: up to 4 option capsules, two per row (more than 4 shows 3 + "More in chat"); multi-select uses checkboxes and a "Submit N" button; the `--danger` option stays neutral until selected and then needs a confirm. The card is 176 or 220 pt and never scrolls.
- Text field (`--allow-text`): "Reply…", grows to 3 lines; an option and text are sent together.
- Answering: the card clears right away; if the owner was in the card, the next one slides in (two ghost layers show more are queued).
- Timeout: choice cards default to 15 min (`--ttl` to change). The last 60 s show an amber countdown ring; on expiry a 4 s "Timed out. Still open in chat" notice appears and the source circle keeps a hollow red ring until the owner opens the agent list or the agent sends `--kind clear`.
- Persistence: pending cards, timed-out notices and recent answers survive a CUAService restart (`island-pending.json`, 0600).
- Events: shown / hovered / clicked (x, y) / opened (via) / answered (via) / expired go to `~/.cache/macos-cua/island-events.jsonl` (ids and counts only — never titles, options or text).

**Agent roster:** the compact pill names the highest-attention agent; expanded rows name each child's parent. Attention-needed tasks sort before healthy work while child rows stay with their parent. Pending approval and choice rows open their details; the roster never answers them. Stop exposes its full target and a **Keep running** exit. Destructive approvals require exact target scope in --detail and a second confirmation. Keyboard navigation covers every actionable row and scrolls focus into view. When a running task stops updating past its TTL, its row reports the last-seen age, disables remote controls, and can be dismissed locally. A failed Stop or Retry remains marked **Not sent · Try again** until the agent publishes another update.

**`--wait N`** (up to 3600 s) long-polls the hub with no busy polling and reconnects across a CUAService restart. It prints one JSON line:

```json
{"ok": true, "id": "q1", "status": "answered", "values": ["great"], "text": "optional typed reply"}
```

Exit codes: 0 answered or approved, 1 denied or dismissed, 2 timeout or expired, 3 rejected or error. The CLI reports "Keychain access was refused or timed out" (HTTP mode) separately from "no token".

**Chat agents: mirror every inline prompt.** When you ask the owner something in chat (question with options, approval, free-text ask), also put it on the island so the owner can answer from any app:

```sh
island-post --source grok-bot --kind choice --id "$ASK_ID" --prompt "…" --option "Yes=yes" --option "No=no" \
    --allow-text --wait 3600 > answer.json &   # background; read answer.json when it exits
# …if the owner answers in chat first:
island-post --source grok-bot --kind clear --id "$ASK_ID"   # removes the card; the waiter exits 1 (dismissed)
```

**HTTP API.** Requests go to `POST /api/island/publish` (Bearer over HTTP, or `{"method","path","query","body"}` JSON lines over the socket):

```json
{
  "source": "grok-bot | cursor | codex",
  "id": "stable id (≤ 80 chars, default \"default\"); re-post to update",
  "kind": "running | needs_you | done | error | approval | choice | clear",
  "title": "required except for clear (≤ 120); choice prompt fallback",
  "prompt": "choice: the question (≤ 160)",
  "options": [{"label": "Looks great", "value": "great"}],
  "multi": false, "allow_text": false, "primary": "", "danger": "",
  "detail": "optional (≤ 200); for destructive approvals, required exact target scope",
  "app": "optional icon app (default Comet / Cursor / Codex)",
  "destructive": false,
  "ttl_s": 600
}
```

- **Rows** expire after `ttl_s` (default 600 s; done/error 30 s). Cards default to 900 s (15 min).
- **Answers:** `GET /api/agent/approval?source=<s>&id=<id>[&wait=N]` (N ≤ 600 per request) returns `{"status": "pending | approved | denied | answered | dismissed | expired | unknown", "values": [...], "text": "..."}`.
- **Samantha:** `source=samantha` posts a full island snapshot (her voice helper does this over the socket).

## Benchmarks

Measured numbers live outside the package so a benchmark run never changes the shipped plugin: [`docs/benchmarks/agent-computer-use.md`](../../docs/benchmarks/agent-computer-use.md). Reproduce with `python3 skills/macos-cua/scripts/run_benchmarks.py --repeat 5 --rate` (warm discard first). Model: `skills/macos-cua/references/entry-contract.json` `rating_model`. Do not loosen floors to force a pass.

Five graded axes, each 0–10; overall = unweighted mean. Accuracy and visibility are trust gates, not averaged in.

### Reliability
Every repeat passes asserted postcondition; p95/p50 spread penalised.
### Robustness
Plans recover from stale trees, focus changes and refused AX actions without false passes.
### Context efficiency
Compact AX snapshots and verified deltas stay within row's token floor.
### Speed
Wall-clock p50 and p95 per row against its floor.
### Efficiency
Tool calls and fallbacks per verified action.

## Release assets

DMGs are built, signed and notarized outside this repository. After notarization, prepare a self-contained release directory (failure: nonzero exit):

```bash
python3 scripts/release_assets.py build \
  --dmg /path/to/AgentComputerUse-X.Y.Z.dmg --out /path/to/assets
python3 scripts/release_assets.py upload \
  --tag agent-computer-use-vX.Y.Z --dir /path/to/assets --dry-run
```

The builder mounts the DMG read-only, reads the app's bundle ID, version, build, and minimum macOS, then detaches. `manifest.json` uses schema 1 and the pinned `ingpoc/agent-plugins` repository. `SHA256SUMS` covers every DMG, the manifest, and `install-mac.sh`. Repeated `--dmg` arguments must identify the same app release; the first is the manifest's primary asset. Upload prints the `gh release upload` command by default; only an explicit `--yes` publishes. Build does not sign, notarize, publish, tag, or release anything.

The installer contract is [install-mac-SPEC.md](../../docs/install-mac-SPEC.md). Download `install-mac.sh` as a file and check its SHA256SUMS entry before running it with Bash. Do not pipe a download into a shell. It supports:

```bash
bash install-mac.sh install --dry-run
bash install-mac.sh install --allow-quit
bash install-mac.sh finish
bash install-mac.sh remove --allow-quit
```

Failure is a nonzero exit. Codes are 0 success, 10 verification failure, 11 quit consent needed, 12 unsupported Mac, 13 network/manifest error, and 14 harness failure. The last stdout line is JSON, including partial failures; human logs go to stderr and `~/Library/Logs/agent-plugins/install.log`. Runtime and harness actions are independent: an up-to-date app is skipped while missing harness plugins can still require installation or manual setup. An exit 0 with `manual` or `handled-by-bot` entries leaves those actions outstanding. `--dry-run` reads and verifies but never swaps, quits, installs plugins, or opens anything. Verification failures move the downloaded DMG to Trash; the external source artifact is preserved. Removal keeps user data and Keychain items.

The signing team is pinned to `9UPQL479Z5`. Test-only path overrides are accepted only with `AGENT_PLUGINS_TEST=1`: `AGENT_PLUGINS_MANIFEST_URL` (including `file://`), `AGENT_PLUGINS_CACHE_DIR`, `AGENT_PLUGINS_APP_DIR`, and `AGENT_PLUGINS_LOG`. The test app-directory override restricts app lookup to that directory. It does not disable any signature, notarization, checksum, architecture, or team check.

Codex and Cursor plugin installation/removal is reported as `manual` when the current public documentation supplies no noninteractive plugin lifecycle command. See [Codex packaging](https://developers.openai.com/plugins/build/plugins) and [Cursor plugins](https://cursor.com/docs/plugins). Cursor's marketplace must be refreshed/updated, or removed and re-added, to re-index new catalog rows. Claude uses its documented marketplace and plugin CLI. Grok Bot is `handled-by-bot`. `context-ledger` is selected only with `--plugins context-ledger`; `comet-control` is selected only when `/Applications/Comet.app` exists.

## Proof per harness

`finish` waits up to ten minutes for the installed app's read-only `CUAService status --json` to report Accessibility, Screen Recording and Microphone granted, runs the checks below, and opens `acu-island://unlock` after successful CLI checks. `bin/acu` locates the installed app by bundle ID. Full `status --json` never requests a permission or unlock and exits 0 after printing; its `ok` requires the service and all three permissions, including Microphone. `status --short` requires only the running service, Accessibility and Screen Recording, and exits nonzero otherwise. Island unlock is separate.

| Harness | Exact noninteractive check used by `finish` | Required output | Evidence |
| --- | --- | --- | --- |
| Codex | `codex plugin list --json` | An enabled installed `agent-computer-use` record with a nonempty `version` | Plugin listing; does not prove an MCP tool call |
| Cursor | `agent mcp list-tools agent-computer-use` (or `cursor-agent mcp list-tools agent-computer-use`) | Both `state` and `act` tools | Live MCP tool enumeration |
| Claude Code | `claude plugin list --json` | An enabled `agent-computer-use@…` record with a nonempty `version` | Plugin listing; does not prove an MCP tool call |
| Grok Bot | No documented noninteractive CLI command; bot must call ACU `state` | Successful tool response from the bot | `finish` reports `ok:false`, `handled-by-bot`; bot proof remains outstanding |

A nonzero command exit or missing required record/tool means failure. Listing is not a successful MCP tool call. MCP has no standalone `status` or `version` tool; prove Codex/Claude end-to-end with a successful ACU `state` in a new enabled-plugin session. See [Codex plugin docs](https://developers.openai.com/plugins/build/plugins), [Cursor MCP CLI](https://cursor.com/docs/cli/reference/mcp), and [Claude plugin CLI](https://code.claude.com/docs/en/plugins-reference#cli-commands-reference).

Claude Code discovers `hooks/hooks.json` from the installed plugin. Cursor's manifest explicitly selects `hooks/cursor-hooks.json`. The standalone `bin/acu-claude-hook --install` remains a fallback: it leaves settings untouched when an enabled installed ACU plugin receipt points to a package with its own Claude hooks, including when the fallback is invoked from another checkout.
