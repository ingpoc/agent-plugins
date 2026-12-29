# macos-cua — Architecture boundary

Load when changing MCP/CUAService schema or understanding the native-action surface. Keep [SKILL.md](../SKILL.md) thin.

MCP follows stable `2026-07-28`: stateless requests, per-request `_meta`, `server/discover`, structured results, and legacy fallback only at the adapter. Samantha's `LiveSession` uses the same two operations through local function calling; it does not create a second native engine or expose the Mac as a remote MCP server.

Keep the native-action surface at `state` + `act`. The full MCP catalog also has `voice_control` (authorized Samantha lifecycle) and read-only `sessions`. Neither belongs in the native app action loop. New macOS capability is an `act` step, not another model tool. CUAService serializes desktop requests and owns one native `execute_plan` RPC: before-state → all same-app steps → settle → after-state. `cancel_action` is out-of-band: it marks the current task cancelled so the in-flight plan stops at the next safe boundary and returns `cancelled` with completed steps. The compact adapter evaluates the canonical structured postcondition against that native evidence and is the only completion gate.

Reuse the native operations CUAService already has: scroll, text selection, secondary AX actions, and drag. File, directory, URL, and application opening belongs in CUAService as an `act` step backed by `NSWorkspace` plus `FileManager` validation—not Finder keystroke choreography. Use AX first and one-shot ScreenCaptureKit vision only after an AX miss.

`compact_mcp.py` owns the canonical MCP input/output schema. Live voice tool schemas must be derived from it or parity-tested. Use explicit operation variants and structured `expect` predicates; never an unconstrained action string. Long or deferred work may use the MCP tasks extension only after ordinary bounded plans prove insufficient.

## On-demand contract detail

[Driver/MCP](cua-driver-mcp.md) · [Parity](computer-parity.md) · [Displays](displays.md) · [Entry contract](entry-contract.json).
