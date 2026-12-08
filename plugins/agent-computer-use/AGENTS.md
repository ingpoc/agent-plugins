# agent-computer-use — install

This directory is the portable [Agent Plugin](https://agent-plugins.org/specification). Load this folder (`plugin.json` here). Do not load the collection root.

## After the client has loaded this package

1. Cursor loads `.cursor-plugin/mcp.json`: `command` `${CURSOR_PLUGIN_ROOT}/bin/agent-computer-use-mcp`, `cwd` `${CURSOR_PLUGIN_ROOT}`. Portable root `mcp.json` stays `./bin/agent-computer-use-mcp`. `python3 skills/macos-cua/scripts/install_harness.py cursor-plugin` never copies into Cursor dirs: it moves the stale `~/.cursor/plugins/local/agent-computer-use` copy to the Trash, points `~/.local/bin/agent-computer-use-mcp` at this plugin root and drops the `~/.cursor/mcp.json` entry. Optional override: `AGENT_COMPUTER_USE_PYTHON`.
2. `python3 skills/macos-cua/service/install_service.py` builds the packaged `runtime/voice-cua/` helper, nests and signs it inside the app, then installs `/Applications/Agent Computer Use.app` (`~/.cache/macos-cua/CUAService.app` stays as a compat symlink). Release builds: `--release` (Developer ID via `service/release/sign-notarize.sh`, notarized). No sibling Voice CUA checkout is required.
3. Grant consents in the **onboarding window** (opens on first launch and whenever a required one is missing; also ACU Settings › Computer Use): Accessibility, Screen Recording, Microphone, then Automation per app. Agent RPCs return `PERMISSION_MISSING:<name>` while one is off. Relaunch the service after Screen Recording.
4. Client lists `agent-computer-use` tools **`state`**, **`act`**, **`voice_control`** and read-only **`sessions`** (local agent sessions for agents; the island shows only what a person acts on).
   Verified `act` returns a compact AX delta (+ failure `error_type`); see
   `skills/macos-cua/SKILL.md` (observe via act delta / typed failures). Do not dump full AX trees.
   Shared Dynamic Island helpers for shell-capable harnesses are
   `bin/island-post` (status/approval/choice) and `bin/island-credential`
   (metadata-only secure Keychain capture); follow
   `skills/macos-cua/SKILL.md` and `docs/island-plugin-hooks.md`.

Published scores: this plugin's `README.md`. Refresh only from a warm `python3 skills/macos-cua/scripts/run_benchmarks.py --repeat 5 --rate`.

Behavior: `skills/macos-cua/SKILL.md`. WhatsApp send/attach: `$whatsapp`, not this package.
