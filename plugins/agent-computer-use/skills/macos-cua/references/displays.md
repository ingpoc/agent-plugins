# Displays + agent cursor

## Problem (validated 2026-07-06)

| Fact | Implication |
| --- | --- |
| AX frames use **global Quartz** coords | Secondary-display targets may have large or negative origins |
| CUAService cursor uses global Quartz coords | It follows targets across displays without moving the physical pointer |
| Stage Manager can move only the Quartz thumbnail off-screen | Monitor proof must fall back to the exact logical AX frame |
| System Events can report `NO_WIN` while native AX still exposes the window | Placement must fall back to direct AX size/position without activating the app |
| `screencapture` omits overlay | Screenshots never show agent cursor ([cua#1902](https://github.com/trycua/cua/issues/1902)) |

## Fix contract

CUAService owns the visible cursor and handles movement and target landing for pointer actions. It resolves the live target window and fails closed if the target cannot be reached. AX actions leave the physical pointer alone.

For a pinned lab run, set `MACOS_CUA_DISPLAY` and move the app only. `ensure-display` uses native AX if System Events cannot resolve the window; it verifies placement against the active display.

## Detect displays

```bash
python3 $SKILL_DIR/scripts/macos-cua.py displays
```

`displays` and `workflow.py preflight` return one packet.
Do not attach it to every `state` / `run` observe.

| Field | Meaning |
| --- | --- |
| `display_count_active` | CG/NSScreen started and awake |
| `display_count_configured` | CG online (attached; may include asleep/clamshell) |
| `displays[]` | Active only: id, main, frame, scale. No vendor pick |
| `target_window_display` | Set when a window bounds hint is passed to `display_packet` |

Topology: 1 active = valid. 2+ active = act on the window's display. 2
configured / 1 active = do not move onto the sleeping screen. The elon
secondary-display gate is lab-only; session preflight must not require it.

Set `MACOS_CUA_DISPLAY` to any unique display-name substring. If unset,
`ensure-display` selects the first secondary display (or the main display when
only one is connected) and preserves the current window size unless explicit
width/height are supplied. App-specific placement remains repository-owned.

## Agent vs user mouse

CUAService moves the agent cursor. AX element clicks do not move the user's pointer. Coordinate actions can use the system pointer and are user-interruptive. `--preserve-pointer` restores its position but does not isolate the action.

## Cursor visibility

CUAService owns the overlay, movement, and landing gate. The agent cursor stays visible from the first pointer action until session end, MCP disconnect, `cursor hide`, or the 120 s idle safety net. Island idle redraws do not hide it. Each later action glides from the last position; only the first appearance of a session fades in at the target. Balanced and fast dispatch the real action as soon as the target is resolved; the overlay trails and never sits on the act's critical path. Those results report the landing as pending until the overlay is drawn. Every press, including fast mode and later plan steps, must prove the on-screen target window and hit identity; unknown or mismatched hits refuse CURSOR_NOT_LANDED. Deliberate still glides, dwells, then presses, and reports landed only with render evidence. Coordinate clicks convert window-relative points only after the window frame is known. The pointer keeps the 0.2.174 Hermes drawing: a 21 pt dark arrow with a cyan glow and depth shadow. Speed comes from `ACU_SPEED` or request `speed` (`deliberate`, `balanced`, `fast`). Background scroll does not raise the target app. Only one service draws the pointer: a second live CUAService logs `overlay_suppressed` and does not show an overlay. The default service outranks a staged socket. Click, typing, scroll, and drag show feedback on the overlay; verified native AX scroll cues never send another scroll. Page actions use the native AX page action or one wheel dispatch, never a fixed fraction of the document; when an accepted scroll has no observable movement, report unverified rather than firing another input. Verification waits remain pinned to the original window. The user's real pointer is never warped or hidden. Check live captures when visual proof is required.

## Do not

- Treat action dispatch alone as proof of the intended outcome.
- Use stale window geometry for coordinate actions.
