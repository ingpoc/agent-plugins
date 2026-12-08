---
name: macos-cua
description: Use when operating or validating native macOS apps through CUAService or its shared Dynamic Island.
allowed-tools: Bash, Read
---

# macos-cua

Editing this skill? Read [principles.md](principles.md) first so edits pass it.

CUAService is the only visible-cursor owner; its MCP exposes `state` and `act`.

## Critical path

**Act-first** when labels or outcomes are known: one batched `act` per app, then verify from the act result. Compact `state` is for discovery or after a miss. Reuse the returned delta.

**Two wall clocks.** Within-app: one batched `act`. Cross-app: one `act` per surface then switch.

**Encode friction.** Extra `state`, leftover verify/start_session, unbatched same-app acts, or chat-only recovery → app-agnostic `scripts/fast_path.py` linter/grader that **fails the old trace**, then retry. Handle in-place label changes such as Clear → All Clear from the delta. Ambiguous targets: at most one compact state call, build candidate acts, allow abstain/reobserve via `scripts/jev_act.py`, never blind-retry.

**Input delivery (any app).** Prefer AX; expect must be a **new** value versus the before-tree (a needle already in the body is not proof).

Failed Samantha starts stay visible in the menu and Dynamic Island until a new attempt or a successful start clears them.

## Hard bans

Never use browser DOM or terminal-only commands for native-app actions. Never stop another user's active voice session.

## Load map

| Step | When | Load | Run |
| --- | --- | --- | --- |
| Operate | App action, miss recovery, or service health | — | `scripts/fast_path.py`, `scripts/jev_act.py`, `scripts/bench_jev_act.py` |
| MCP / parity | Backend, displays, special surfaces, hardening gate | `references/entry-contract.json` | `scripts/bench_mcp_runtime.py`, `scripts/gate_cleanup.py` |
| Island / lifecycle | Task status, approval, credential, Samantha verify | `../../docs/island-plugin-hooks.md`, `../../runtime/voice-cua/verify/SKILL.md` | — |
| Preference | Durable site/app choice | Context Ledger skill | — |

WhatsApp send/attach → `$whatsapp`; this skill does not send messages.
