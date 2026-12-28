# Comet Control operation reference

> **One path:** `durable_lease_controller.py send` + `actions[]`. Optional Browser Use is never a concurrent owner — see [`browser-use.md`](browser-use.md). Speed / observe thrash: [`speed-bar.md`](speed-bar.md). Typed failures: [`observe-feedback.md`](observe-feedback.md).

Load this file for routine bridge actions. Leased window sessions are required;
[`multi-agent.md`](multi-agent.md) owns the socket client and complete lease
protocol. Load
[`advanced.md`](advanced.md) only for its named
capabilities.

The plugin socket is `run/comet-control.sock` under the plugin root. Override with
`COMET_CONTROL_BRIDGE_SOCKET` only when pointing at that same plugin tree.

Screenshots land under `run/cache/comet-control/`. The bridge must not create
legacy artifacts under `~/.comet-control`.

## Campaign controller

One controller per session via `durable_lease_controller.py` — see
[`fast-path.md`](fast-path.md). Do **not** launch `lease_driver.py` separately;
NDJSON driver is not the primary campaign path.

Start → `send` action batches → closeout once on the same workdir. The
controller retains the opaque lease token, redacts private values, and renews
the same leased window while alive. TTL is crash-cleanup grace, not a reason to
rotate leases.

When the Codex wrapper reports `Script running with cell ID ...` after a driver
write, the command is still pending: resume that exact cell with `wait`. Do not
resend the JSON, open another lease, or classify the absence of immediate output
as a browser failure.

Never print, persist, or ask the reviewer to copy the private token. If a run
fails, the driver automatically returns the filtered session inventory and any
lease-removal tombstone before the reviewer freezes its verdict.

A command failure is not a campaign boundary. Diagnose and retry through the
same driver and leased window; never silently create a replacement lease.

Viewport screenshots abort after ~8s (`SCREENSHOT_TIMEOUT`). A hung `captureVisibleTab` must not block the lease. Skip an opening screenshot on first paint if you only need URL/title.
A visual claim requires a `screenshot` action and an actual read of the returned
image file. `cursor_status` alone is state, not operator-visible proof.
Sticky unique names click the card rect, not the stuck inset. Checkbox/radio activation uses the native input click, not only a synthetic MouseEvent.
Missing locators fail fast (`ACTIONABILITY_*` / `ELEMENT_NOT_FOUND`) and do not reload the leased tab.
In-page commands and screenshots must not foreground Comet or steal the human's
macOS key focus. A true OS sheet may be foregrounded only through the CUA handoff.

## Routine action map

Actions below belong inside one `run.actions` list.

| Need | Action | Notes |
| --- | --- | --- |
| Compact orientation | `page_context` | Default is **compact** (role/name, primary nav, short same-origin hrefs). Use `sections:[…]` for selective full fields, or `compact:false` for legacy discovery caps. Top frame only; ad iframes are not the page. |
| Full visible text | `text` | Articles, tables, or long form content |
| Element inventory | `snapshot` | Use only when a selector is unknown |
| Navigate | `goto` (alias: `navigate`) | Pair with `wait_for_selector` or `wait_for_url_change` |
| Wait for UI | `wait_for_selector` | Prefer an observable element over a fixed delay |
| Click by label | `click_text` | Preferred when text is unique; unique sticky names use the card rect, not the stuck inset; header chips skipped when an in-page match exists; checkbox/radio need native `HTMLElement.click()`, not only synthetic MouseEvent; may return `dialog_opened` |
| Click by CSS | `click_selector` | Use when text is missing or ambiguous; searches open shadow roots; 16px icons count if the hit is a descendant or button ancestor |
| JS dialog | `dialog_handle` | Comet Control owns `alert`/`confirm`/`prompt`; batch after click with `promptText` when needed — see [`advanced.md`](advanced.md). OS sheets → `$macos-cua` |
| Fill input | `fill_selector` | Scripted set-value (same as `locator` fill); pair `expect: {value: ...}`; do not screenshot the field |
| DOM postcondition | `expect` on the action or `page_context` | `text` / `not_text` / `heading` / `url` / `url_contains` / `value`; capability `action-expect` |
| Visual proof | `screenshot` | Layout, focus ring, cursor, image, canvas — not page identity or typed values |
| Region image | `zoom` | Use only for a small region; bytes are inline |
| Page diagnostics | `console_tail`, network actions | Follow [`devtools.md`](devtools.md) |
| Read-only expression | `evaluate` | Never click, submit, or mutate with it |

Common payloads:

```python
{"type": "page_context"}  # compact default; compact:false for full caps
{"type": "text"}
{"type": "snapshot"}
{"type": "goto", "url": "https://example.com/"}
{"type": "wait_for_selector", "selector": "main", "timeout": 5000}
{"type": "wait_for_url_change", "from_url": "https://example.com/login",
 "timeout": 5000}
{"type": "click_text", "text": "Submit"}
{"type": "click_selector", "selector": "#submit"}
{"type": "fill_selector", "selector": "#email", "value": "user@example.com"}
{"type": "screenshot", "format": "png"}
{"type": "zoom", "x0": 0, "y0": 0, "x1": 800, "y1": 300}
{"type": "evaluate", "expression": "document.title"}
```

Locator clicks fail closed when layout movement or an overlay changes the hit
target during the visible cursor glide. The bridge re-resolves once and reports
`retried: true`; a continuously moving, detached, hidden, or occluded target is
an action failure, never permission to click the element now under stale coordinates.

## Cursor actions

Semantic clicks still move the labeled cursor. Use coordinate actions only for
canvas, drag, hover, or other geometry-dependent interaction.

`nav_click_text` / `nav_click_selector` confirm URL/title after click but stay
**watchable by default** (lease `watchable: true` unless preflight/start requests silent; labeled cursor glides target→target and stays visible for the whole lease → brief linger → on-demand click ring via `pulseClick`/`showClickRing` → CDP click while still visible → no park between chained acts; `parkIdle`/hide only on silent/`navigation_only` or session closeout). After reinject/pageshow, `setIdentity`/`ensureSessionCursorWarm` force-visible at last (x,y) or viewport center — no opacity-0 offscreen debut waiting for the next `moveTo`. Opt into silent/bench with `navigation_only`, `silent`, or
`visual_cursor: false`; set `visual_cursor: true` with `navigation_only` when
you want intentional nav theater.

```python
{"type": "cursor_move", "x": 400, "y": 200}
{"type": "cursor_click"}
{"type": "cursor_right_click"}
{"type": "cursor_double_click"}
{"type": "cursor_triple_click"}
{"type": "cursor_type", "text": "hello"}
{"type": "cursor_key", "key": "Enter", "modifiers": []}
{"type": "cursor_drag", "x": 600, "y": 300, "duration": 500}
{"type": "cursor_scroll", "deltaX": 0, "deltaY": 300}
{"type": "cursor_status"}
```

Use `cursor_scroll` (alias: `scroll`) for viewport paging — not bare `evaluate` scrolls.
`navigate` is an alias for `goto`.

For keyboard-focus evidence, put a short renderer settle between the native key
and the readback in the same run. Use the focus-settle duration in [`scripts/config.json`](../scripts/config.json) before `screenshot`,
`page_context`, or the next focus judgment:

```json
{"actions":[{"type":"cursor_key","key":"Tab","modifiers":[]},{"type":"wait","ms":300},{"type":"screenshot","format":"png"}]}
```

An immediate screenshot may still show the previous focus ring even though the
native key dispatch succeeded. Do not repeat the key or report a keyboard
failure until the settled readback is captured.

Do not add `cursor_hide` or park the cursor at a corner during normal agent
work. Leave it on the last meaningful target so the operator can read intent.

## Reliable task slice

Orient once, batch the mutation with an observable wait, then read back the
result. Do not repeat `page_context` or take screenshots between every action.

```json
{"actions":[{"type":"page_context"},{"type":"click_text","text":"Save","expect":{"text":"Saved"}},{"type":"page_context","expect":{"text":"Saved"}}]}
```

If a click target is not yet rendered, put `wait_for_selector` immediately
before the click. If a selector fails, refresh `snapshot` once before deciding
the selector is wrong. Repeated blind retries mask the owning defect.

`click_*` checks the enabled state once and fails fast with
`ACTIONABILITY_DISABLED`. It does not poll. When a control enables later (for
example a dialog's Apply button after an upload), wait for the enabled form
first:
`{"type":"wait_for_selector","selector":"<sel>:not([disabled]):not([aria-disabled=\"true\"])","timeout":15000}`.
Clicks also need a visible page. When the displays are asleep or the lease
window is covered, `document.visibilityState` is `hidden`, animation frames
arrive about once a second, and every click fails `ACTIONABILITY_UNSTABLE`.

A `goto` to the tab's current URL is a hard reload that bypasses the cache.
After a settle has already proved the target page, check the ready selector
first and skip the reload when the selector is present. If `wait_for_selector`
times out after a `goto` and `evaluate` of `document.readyState` still returns
`loading`, the document stalled before parsing finished. Waiting longer does
not help. Issue one fresh `goto`, then report the stall to ACU if it repeats.

## Failure boundary

On a socket drop, record the failed action, check `run/comet-control.sock`, and follow
[`optimize.md`](optimize.md). Stop mutations, invalidate stale refs/tokens/selectors,
and follow platform recovery on the **same** session. If recovery fails, hand off to
**ACU**; do not autonomously mint a replacement lease.

## Closeout

Leased session:

1. Add `screenshot` only when the result includes a UI claim; read the file.
2. After all setup, tests, retests, and proof, run durable-controller closeout
   once (`durable_lease_controller.py closeout` — see [`fast-path.md`](fast-path.md)).
3. Require `verified_absent: true`. Otherwise report cleanup incomplete.
4. Report the host browser, final URL if relevant, and clean lease state.

## Operator pause and stale-state rules

The popup Pause control is the emergency stop. While paused, active runs are
cancelled and new browser mutations return `CONTROL_PAUSED`; status, renewal,
closeout, and native-control release remain available for safe cleanup.

After `EXTENSION_DISCONNECTED`, `EXTENSION_REPLACED`, navigation, or a changed
`page_revision`, discard prior refs and re-read `page_context`/`snapshot` on the
same leased tab. Never reuse coordinates or fall back to another tab.

## Screen checks
For yes/no visual checks (error dialog, toast, cart count, disabled button, logged-in), call the `mini-brain` MCP tool `screen_check(image_path, question)` before a cloud vision check. If it returns `yes` or `no`, use that answer. If it returns `unsure` with `fallback: "cloud"`, do your own screenshot vision check. It uses the local Perplexity Decider (127.0.0.1:8080, no key); yes if p ≥ 0.8, no if p ≤ 0.2. Decider starts on demand and quits after 10 idle minutes.

## Further detail when needed

[Locator misses](locator-misses.md) · [Observe feedback](observe-feedback.md) · [Advanced](advanced.md) · [DevTools](devtools.md) · [Repair](optimize.md) · [Speed](speed-bar.md) · [Product wrapper](wrapper-skills.md) · [Secure capture](secure-copy-keychain.md).
