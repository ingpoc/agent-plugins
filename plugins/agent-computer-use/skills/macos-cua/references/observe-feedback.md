# Observe feedback (agent-computer-use ≥ 0.2.18)

How `act` / `state` speak to the model. **One path:** reuse act deltas; call
`state` only for discovery or after a miss. Never dump full AX into chat.

## Success

Verified effectful `act` returns a **compact AX delta**; its size follows the response serializer in `scripts/compact_mcp.py` and `slim_mcp_payload`:

- Header: `Changes during action…` / `No changes during action…`
- Current IDs only on changed lines; omitted IDs are **stale** — resolve by
  label or one fresh `state`
- Long text edits: range + short **excerpt**, not the full `AXTextArea` value
- Screenshots: omitted on verified `expect` and typed failures. Attached only when pixels are the evidence (empty AX, Stage Manager thumb, or `screenshot:true`)
- Verification still uses full internal before/after trees (not returned)

## Failure taxonomy

Failed / incomplete acts set `error_type` and `failure` (target, candidates, observation).
`text` is `reason` plus `hint` only.

| `error_type` | Meaning |
| --- | --- |
| `target_missing` | Label/control not found |
| `stale_id` | Element index/id no longer valid |
| `observation_incomplete` | Empty/partial settled observation |
| `action_failed` | Native step failed |
| `expect_unverified` | Dispatched but expect not new in settled observation |
| `verification_required` | Mutating act missing `expect` |
| `allow_unverified` | Dispatch-only escape; do not claim done |

Missing after-state discards old IDs.

Failure results include the expected target, any target facts the failed native call returned, and
a small settled observation summary (window, line counts, matching/near-miss candidates). They do
not include whole AX trees; the local activity record carries the step ref and full non-secret act
arguments for diagnosis.

## Window selection

CUAService prefers the **AX focused** window over the largest CGWindow
(multi-window TextEdit / proof fixtures). After `cmd+n`, type in the same
batched `act` so focus stays on the new document. If `state` shows the wrong
title, stop — do not mutate another document.

## Install roots

Read the installed `plugin.json` for the actual version; do not infer it from this historical guide. Live roots (resolve the installed version and client):

- `~/.agents/plugins/agent-computer-use`
- Codex: `~/.codex/plugins/cache/personal/agent-computer-use/<version>`

Engine: `/Applications/Agent Computer Use.app` (`~/.cache/macos-cua/CUAService.app` is a
compat symlink; rebuild via `python3 service/install_service.py`, release builds add `--release`).
