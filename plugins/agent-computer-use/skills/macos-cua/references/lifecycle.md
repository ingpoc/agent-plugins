# Lifecycle

> **Native-action loop:** `state` + `act` over CUAService. `voice_control` and `sessions` are separate capabilities. No
> `start_session` / `verify` / `end_session`. See `SKILL.md` and
> [`observe-feedback.md`](observe-feedback.md).
>
> The rest of this file is **maintainer / bench** lifecycle (workflow.py,
> migration, live gates). Do not treat it as the default agent path.

```text
workflow.py preflight     # once, start: CUAService, TCC
  MCP state + act         # middle: act-first per app (compact deltas)
workflow.py closeout      # once, end: cache, cursors
```

Preflight never launches or focuses an app. On-screen window readiness is
native resolve (cold launch uses `open -n`; PID-live is not proof).

## Setup (once)

```bash
python3 $SKILL_DIR/scripts/macos-cua.py doctor   # deeper check: CUAService and TCC
python3 $SKILL_DIR/scripts/workflow.py preflight
```

Read-only status: [quickstart](../../../README.md#quickstart). `doctor` never exercises an app; a `false` grant fails closed.
For missing Accessibility or Screen Recording, use the existing onboarding/Settings Grant row and owner approval; relaunch only when authorized and safe, then recheck doctor.

`doctor` and maintainer preflight are not read-only: `doctor` may recover CUAService; both may retire the legacy operator by unloading its launch agent and moving its files to Trash. Use only with appropriate authorization. CUAService owns the visible cursor.
Healthy preflight prints a compact readiness packet; add `--verbose` only when
diagnosing a failed component.

Full local acceptance gate (safe native app plus isolated temporary TextEdit):

```bash
python3 $SKILL_DIR/tests/test_live_computer_parity.py
python3 $SKILL_DIR/scripts/validate-macos-cua.py --live --progress
```

Production hardening gate (static checks plus both live graders and ledger):

```bash
python3 ~/.agents/skills/elon-algorithm/scripts/run_gate.py \
  --contract $SKILL_DIR/hardening-contract.json \
  --label iteration-1
```

Run it twice without source changes for closeout. The second report must have
`ok`, `source_unchanged_during_gate`, `unchanged_from_previous_green`, and
`empty_iteration` all set to `true`; enforce that with `--require-empty`.
Logs and the append-only local ledger live under
`~/.cache/elon-algorithm/macos-cua/`.

## Act loop (single app session)

```
state <app> --compact → asserted act/plan → conditional independent readback
```

- CUAService owns the visible cursor and handles pointer movement and landing before actions.
- `scripts/mcp_runtime.py` holds one facade and driver socket for MCP lifecycle,
  state, and act calls. `scripts/macos-cua.py` remains the stable diagnostic
  compatibility facade. Cohesive `scripts/runtime_*.py` modules own
  coexistence, transport, app resolution, capture, actions, accessibility,
  plans, and CLI dispatch. Validation rejects production Python modules over
  600 lines so the monolith cannot return.
- Drag mechanics, native text readback, and targeted key delivery live in
  `scripts/native_input.py`; coordinate text selection lives in
  `scripts/native_text_pointer.py`. Drag tries
  native AX slider control first, then an explicitly reported system-cursor
  fallback while mirroring the trajectory with the signed agent pointer.
- Label clicks try the live native AX tree first, then the driver AX snapshot,
  then visual grounding. A plan reuses a successful postcondition snapshot for
  the next action while it remains fresh.
- `macos-cua.py reset` after app rebuild or wrong window.
- Use `run` for 3+ actions so fresh indices, assertions, cursor proof, and one
  final capture stay in a single bounded process.
- A verified plan already contains independent post-mutation readback. Do not
  follow it with another `verify`; reserve that re-read for unverified actions
  or external state changes.
- App-owned wrappers remain responsible for app-specific routes and assertions.

## Comet browser handoff

Ordinary native apps and a Comet lease may run concurrently only on disjoint, exact PIDs. Comet owns page DOM and JS dialogs; CUAService owns OS-native sheets and shell admin. Follow Comet Control's `references/native-coexistence.md` and `multi-agent.md` for a same-lease atomic `cua_slice.py` claim → CUA → release. Do not dual-drive the browser, inspect its profile, invent a second lease, or pass lease tokens.

Admin (extension repair, launch/quit, geometry) requires verified-empty inventory and owner authorization. Never close another caller's lease. A Google sign-in sheet is not a bypass of app sign-in or consent; select only the authorized, exact identity or hand off. Verify the settled result in the same lease.

## Closeout

`workflow.py closeout` clears cached app/window resolution JSON, ends cursor sessions, prunes proof screenshots by age and size, and verifies the daemon.
Healthy closeout prints only the compact cleanup proof; use `--verbose` for the
full component report.

## Storage

Cache and proof screenshots live under `~/.cache/macos-cua/`. Retention defaults to 30 days or 256 MB; override with `MACOS_CUA_PROOF_MAX_AGE_SECONDS` and `MACOS_CUA_PROOF_MAX_BYTES`.

## Test-app hygiene

Live probes may launch Apple test apps or other fixtures. Open them in the background, small, and away from the frontmost user window, or on a secondary display when one exists. Quit each one immediately after its final assertion, before the next app can inherit its foreground window. Do not quit Cursor, the user's messenger, or a browser
that still has the user's tabs.
