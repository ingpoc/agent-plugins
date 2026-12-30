---
name: macos-cua
description: Use when operating or validating native macOS apps through CUAService or its shared Dynamic Island.
allowed-tools: Bash, Read
---

# macos-cua

Editing? Read [principles.md](principles.md) first.

CUAService alone owns visible cursor; MCP: `state`, `act`. First use: [quickstart](../../README.md#quickstart).

## Critical path

**Act-first** when labels/outcomes are known: one batched `act` per app (every known same-app step, up to 50), verify from its delta. Compact `state` only for discovery or miss. Default `state` omits coordinates; pass `geometry:true` only for pixel work.

**Two wall clocks.** One batched `act` per app surface; then switch apps.

**Encode friction.** Extra `state`, leftover verify/start_session, unbatched same-app acts, or chat-only recovery → app-agnostic `scripts/fast_path.py` linter/grader that **fails the old trace**, then retry. Reuse delta for retitles (Clear → All Clear). Ambiguous targets: at most one compact state call, build candidate acts, allow abstain/reobserve via `scripts/jev_act.py`, never blind-retry.

**Input delivery (any app).** Prefer AX; expect must be a **new** value versus the before-tree (a needle already in the body is not proof).

Failed Samantha starts stay in menu and Dynamic Island until new attempt or successful start.

## Hard bans

Never use browser DOM or terminal-only commands for native-app actions. Never stop another user's active voice session.

## Load map

Load on demand.

| Step | When | Load | Run |
| --- | --- | --- | --- |
| Operate | Action detail/miss/safety/special surfaces | [workflow](references/fast-workflow.md) | `scripts/fast_path.py`, `scripts/jev_act.py`, `scripts/bench_jev_act.py` |
| MCP / parity | Backend/display/bench | [architecture](references/architecture.md), `references/entry-contract.json` | `scripts/bench_mcp_runtime.py`, `scripts/gate_cleanup.py` |
| Island / lifecycle | Status, approvals, credentials, Samantha | [island](references/dynamic-island.md) | — |
| Preference | Durable choice | [preferences](references/context-ledger.md) | — |

WhatsApp send/attach → `$whatsapp` only.
