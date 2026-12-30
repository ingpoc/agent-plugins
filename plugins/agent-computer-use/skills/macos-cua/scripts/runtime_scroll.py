# Runtime dependencies are injected by the compatibility facade.
# ruff: noqa: F401, F821
"""Page/line scroll through CUAService with native AX and page-key fallbacks."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

# AX scroll-bar / AX scroll action first. Wheel only when AX cannot move.
# Decide "no effect" within this budget, then fall back.
SCROLL_EFFECT_BUDGET_S = 0.15


def _page_scroll_ax(pid, window_id, element_index, direction, amount, observation=None):
    """Page-scroll the native AX ancestor that advertises the page action."""
    action = {
        "down": "AXScrollDownByPage",
        "up": "AXScrollUpByPage",
        "left": "AXScrollLeftByPage",
        "right": "AXScrollRightByPage",
    }.get(str(direction).lower())
    if action is None:
        return {"ok": False, "dispatched": False, "error": f"unsupported page direction: {direction}"}
    try:
        count = max(1, int(amount))
    except (TypeError, ValueError):
        return {"ok": False, "dispatched": False, "error": "scroll amount must be an integer"}
    snap = observation if observation is not None else snapshot(
        pid, window_id, max_elements=max(80, int(element_index) + 1)
    )
    if not isinstance(snap, dict) or snap.get("error"):
        return {**snap, "dispatched": False} if isinstance(snap, dict) else {"ok": False, "dispatched": False, "error": "no page-scroll observation"}
    snap["window_id"] = snap.get("window_id") or window_id
    resolved, error = _resolve_native_ax_element(pid, snap, element_index)
    if error:
        return {"ok": False, "dispatched": False, "error": error}
    element, services = resolved
    completed = 0
    for _ in range(count):
        current = element
        names = []
        for _ in range(8):
            copy_error, names = services.AXUIElementCopyActionNames(current, None)
            names = list(names or ()) if copy_error == 0 else []
            if action in names:
                break
            parent = _ax_value(current, "AXParent", services)
            if parent is None:
                current = None
                break
            current = parent
        else:
            current = None
        if current is None or action not in names:
            return {"ok": False, "dispatched": completed > 0, "completed_pages": completed,
                    "error": "native AX page scroll is unavailable"}
        try:
            result = services.AXUIElementPerformAction(current, action)
        except Exception as exc:
            return {"ok": False, "dispatched": True, "completed_pages": completed,
                    "error": f"{action} outcome unknown: {exc}"}
        if result != 0:
            # AX errors may be transport failures after the action was accepted.
            # Conservatively report possible dispatch and never repeat the input.
            return {"ok": False, "dispatched": True, "completed_pages": completed,
                    "error": f"{action} failed with {result}"}
        completed += 1
    return {"ok": True, "accepted": True, "dispatched": True, "path": "native_ax_scroll", "action": action}


def scroll(
    pid,
    window_id,
    direction="down",
    amount=3,
    *,
    by="line",
    element_index=None,
    x=None,
    y=None,
    delivery_mode="background",
    visible_set=False,
):
    if x is not None or y is not None:
        return {"ok": False, "error": "CUAService scroll targets an element or the window; use --element N",
                "engine": "CUAService"}
    bound = max(80, int(element_index) + 1) if element_index is not None else 80
    snap = None
    if window_id is not None:
        snap = cua_snapshot(pid, window_id, bound, retries=0)
        if snap.get("error"):
            return {"ok": False, "accepted": False, "error": snap["error"],
                    "error_code": snap.get("error_code") or "window_mismatch",
                    "window_id": window_id, "engine": "CUAService"}
    page = by == "page" and element_index is not None and snap is not None
    before = (_visible_marker(pid, window_id, element_index, snap, direction, visible_set)
                  if page else None)
    if not page:
        return cua_scroll(
            pid, direction, amount, by=by, element_index=element_index, x=x, y=y,
            window_id=window_id,
        )
    landing = None
    measurable = before is not None
    attempts = []

    def moved():
        if not measurable:
            return None
        now = _visible_marker(pid, window_id, element_index, snap, direction, visible_set)
        if now is not None and now != before:
            return True
        # Event-driven wait (AX observer / changed-signal), capped at 150 ms.
        # Return as soon as the marker changes; do not poll for 0.6 s.
        _wait_for_scroll_change(pid, window_id, SCROLL_EFFECT_BUDGET_S,
                                baseline=snap.get("tree_markdown"), max_elements=bound)
        now = _visible_marker(pid, window_id, element_index, snap, direction, visible_set)
        return bool(now is not None and now != before)

    def done(result, path):
        out = {**result, "ok": True, "path": path, "attempts": attempts,
               "moved": attempts[-1]["moved"], "cursor_landing": landing}
        _log_scroll_path(out)
        return out

    # AX page action first: works in the background.
    ax = _ax_scroll(pid, window_id, element_index, direction, amount, observation=snap)
    attempts.append({"path": "native_ax_scroll", "ok": bool(ax.get("ok")),
                     "error": ax.get("error"), "moved": moved() if ax.get("ok") else False})
    if ax.get("ok") and attempts[-1]["moved"]:
        # Do not send a second wheel/AX action just to draw the pointer.
        # Feedback failure is separate: the AX movement is already verified.
        try:
            cue = cua_scroll_feedback(pid, window_id, element_index, direction)
        except Exception:
            cue = {"ok": False}
        if isinstance(cue, dict):
            landing = cue.get("cursor_landing")
            ax = {**ax, "cursor_feedback": cue.get("ok") is True}
        return done(ax, "native_ax_scroll")
    # An accepted input may be delayed. Do not issue another input solely
    # because the effect is not yet observable; report an unverified scroll.
    if ax.get("ok") or ax.get("dispatched") is not False:
        return no_effect(ax, attempts, landing)
    gestured = cua_scroll(
        pid, direction, amount, by=by, element_index=element_index, x=x, y=y,
        window_id=window_id,
    )
    landing = gestured.get("cursor_landing")
    wheel_ok = gestured.get("ok") is not False and not gestured.get("error")
    attempts.append({"path": "service_scroll", "ok": wheel_ok, "error": gestured.get("error"),
                     "moved": moved() if wheel_ok else False})
    if attempts[-1]["moved"]:
        return done(gestured, "service_scroll")
    # A wheel refusal or unknown dispatch outcome must not fall through to a
    # different input. Preserve the original safety/error receipt.
    return no_effect(gestured, attempts, landing)


def no_effect(result, attempts, landing):
    unknown = not result.get("ok") and result.get("dispatched") is None
    error = result.get("error") or "page scroll did not move the visible range"
    if unknown:
        error += "; dispatch outcome unknown; do not retry automatically"
    out = {"ok": False, "accepted": bool(result.get("ok") or result.get("accepted")),
           "dispatched": bool(result.get("ok") or result.get("dispatched") is not False),
           "error": error,
           "error_code": result.get("error_code") or "scroll_no_effect", "path": None, "attempts": attempts,
           "moved": False, "cursor_landing": landing, "engine": "CUAService"}
    _log_scroll_path(out)
    return out


def _ax_scroll(pid, window_id, element_index, direction, amount, observation=None):
    """Use an actual accessibility page action, not a percentage of content."""
    return _page_scroll_ax(pid, window_id, element_index, direction, amount, observation=observation)


def _wait_for_scroll_change(pid, window_id=None, timeout_s=SCROLL_EFFECT_BUDGET_S, *, baseline=None, max_elements=80):
    """Ask CUAService to return when the AX tree changes, within timeout_s."""
    timeout_s = min(max(float(timeout_s), 0.0), SCROLL_EFFECT_BUDGET_S)
    sock = Path(
        os.environ.get("MACOS_CUA_TEST_SOCKET")
        or os.path.expanduser("~/.cache/macos-cua/cua-service.sock")
    )
    if not sock.exists():
        return
    try:
        _cuaservice_rpc(
            pid,
            "wait_for_ui_change",
            _pin_window({"timeout": timeout_s, "poll_ms": 50, "maxElements": max_elements,
                         **({"baseline": baseline} if baseline is not None else {})}, window_id),
        )
    except Exception:
        return


def _visible_marker(pid, window_id, element_index, snap, direction="down", visible_set=False):
    """Visible character range (or scroll bar value) of the target, or None.

    Left/right read the horizontal scroll bar; up/down read the visible
    character range, else the vertical scroll bar.
    """
    try:
        snap = {**snap, "window_id": snap.get("window_id") or window_id}
        resolved, error = _resolve_native_ax_element(pid, snap, element_index)
        if error:
            return _visible_elements_marker(pid, window_id) if visible_set else None
        element, services = resolved
        horizontal = str(direction).lower() in ("left", "right")
        if not horizontal:
            raw = _ax_value(element, getattr(services, "kAXVisibleCharacterRangeAttribute",
                                             "AXVisibleCharacterRange"), services)
            if raw is not None:
                ok, value = services.AXValueGetValue(raw, services.kAXValueCFRangeType, None)
                if ok:
                    location = int(value[0] if isinstance(value, tuple) else value.location)
                    length = int(value[1] if isinstance(value, tuple) else value.length)
                    return ("range", location, location + max(length, 0))
        current = element
        for _ in range(8):
            bar = _ax_value(current, "AXHorizontalScrollBar" if horizontal else "AXVerticalScrollBar", services)
            if bar is not None:
                value = _ax_value(bar, "AXValue", services)
                if value is not None:
                    return ("bar", round(float(value), 4))
                if not visible_set:
                    return None
                break
            current = _ax_value(current, "AXParent", services)
            if current is None:
                break
    except Exception:
        pass
    return _visible_elements_marker(pid, window_id) if visible_set else None


def _visible_elements_marker(pid, window_id):
    """Frames of the window's elements, for targets with no range or scroll bar."""
    fresh = cua_snapshot(pid, window_id, 200, retries=0)
    if not isinstance(fresh, dict) or fresh.get("error"):
        return None
    frames = tuple(
        (e.get("element_index"), e.get("role"), (e.get("frame") or {}).get("x"),
         (e.get("frame") or {}).get("y"))
        for e in fresh.get("elements") or []
    )
    return ("frames", frames) if frames else None


def _log_scroll_path(result):
    print(json.dumps({"scroll_path": result.get("path"), "moved": result.get("moved"),
                      "attempts": result.get("attempts")}, default=str), file=sys.stderr)
