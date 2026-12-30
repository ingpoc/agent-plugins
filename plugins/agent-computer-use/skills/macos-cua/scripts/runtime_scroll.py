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
_WHEEL_MISS: set[tuple[int, int]] = set()


def _page_scroll_ax(pid, window_id, element_index, direction, amount, observation=None):
    """Page-scroll the native AX ancestor that advertises the page action."""
    action = {
        "down": "AXScrollDownByPage",
        "up": "AXScrollUpByPage",
        "left": "AXScrollLeftByPage",
        "right": "AXScrollRightByPage",
    }.get(str(direction).lower())
    if action is None:
        return {"ok": False, "error": f"unsupported page direction: {direction}"}
    try:
        count = max(1, int(amount))
    except (TypeError, ValueError):
        return {"ok": False, "error": "scroll amount must be an integer"}
    snap = observation if observation is not None else snapshot(
        pid, window_id, max_elements=max(80, int(element_index) + 1)
    )
    if not isinstance(snap, dict) or snap.get("error"):
        return snap if isinstance(snap, dict) else {"ok": False, "error": "no page-scroll observation"}
    snap["window_id"] = snap.get("window_id") or window_id
    resolved, error = _resolve_native_ax_element(pid, snap, element_index)
    if error:
        return {"ok": False, "error": error}
    element, services = resolved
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
            return {"ok": False, "error": "native AX page scroll is unavailable"}
        result = services.AXUIElementPerformAction(current, action)
        if result != 0:
            return {"ok": False, "error": f"{action} failed with {result}"}
    return {"ok": True, "accepted": True, "path": "native_ax_scroll", "action": action}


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
    cache_key = (int(pid), int(window_id or 0))

    def moved():
        if not measurable:
            return None
        now = _visible_marker(pid, window_id, element_index, snap, direction, visible_set)
        if now is not None and now != before:
            return True
        # Event-driven wait (AX observer / changed-signal), capped at 150 ms.
        # Return as soon as the marker changes; do not poll for 0.6 s.
        _wait_for_scroll_change(pid, window_id, SCROLL_EFFECT_BUDGET_S)
        now = _visible_marker(pid, window_id, element_index, snap, direction, visible_set)
        return bool(now is not None and now != before)

    def done(result, path):
        out = {**result, "ok": True, "path": path, "attempts": attempts,
               "moved": attempts[-1]["moved"], "cursor_landing": landing}
        _log_scroll_path(out)
        return out

    # AX scroll bar / AX page action first: instant and works in the background.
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
    skip_wheel = cache_key in _WHEEL_MISS
    gestured = {"ok": False, "error": "wheel skipped after earlier miss"}
    wheel_ok = False
    if not skip_wheel:
        gestured = cua_scroll(
            pid, direction, amount, by=by, element_index=element_index, x=x, y=y,
            window_id=window_id,
        )
        landing = gestured.get("cursor_landing")
        horizontal = str(direction).lower() in ("left", "right")
        wheel_ok = gestured.get("ok") is not False and not gestured.get("error")
        if not wheel_ok and not (horizontal and "Invalid direction" in str(gestured.get("error"))):
            return gestured
        attempts.append({"path": "service_scroll", "ok": wheel_ok, "error": gestured.get("error"),
                         "moved": moved() if wheel_ok else False})
        if attempts[-1]["moved"]:
            return done(gestured, "service_scroll")
        _WHEEL_MISS.add(cache_key)
    else:
        attempts.append({"path": "service_scroll", "ok": False, "error": "cached wheel miss",
                         "moved": False})
    key = {"down": "pagedown", "up": "pageup"}.get(str(direction).lower())
    background = str(delivery_mode or "background").lower() != "foreground"
    frontmost = False
    try:
        frontmost = _frontmost_pid() == int(pid)
    except Exception:
        frontmost = False
    if key and (not background or frontmost):
        pressed = press_key(pid, window_id, key, "background")
        key_ok = pressed.get("ok") is not False and not pressed.get("error")
        attempts.append({"path": "page-key", "ok": key_ok, "error": pressed.get("error"),
                         "moved": moved() if key_ok else False})
        if key_ok and (attempts[-1]["moved"] or not measurable):
            return done(pressed, "page-key")
    if not measurable:
        return done(gestured, "service_scroll")
    out = {"ok": False, "accepted": True, "error": "page scroll did not move the visible range",
           "error_code": "scroll_no_effect", "path": None, "attempts": attempts,
           "moved": False, "cursor_landing": landing, "engine": "CUAService"}
    _log_scroll_path(out)
    return out


def _ax_scroll(pid, window_id, element_index, direction, amount, observation=None):
    """Set the AX scroll bar, else perform the AX page-scroll action."""
    barred = _set_scroll_bar(pid, window_id, element_index, direction, amount, observation)
    if barred.get("ok"):
        return barred
    return _page_scroll_ax(pid, window_id, element_index, direction, amount, observation=observation)


def _set_scroll_bar(pid, window_id, element_index, direction, amount, observation=None):
    """Nudge AXScrollArea/AXScrollBar AXValue. Instant and background-safe."""
    snap = observation if observation is not None else snapshot(
        pid, window_id, max_elements=max(80, int(element_index) + 1)
    )
    if not isinstance(snap, dict) or snap.get("error"):
        return {"ok": False, "error": "no scroll-bar observation"}
    snap["window_id"] = snap.get("window_id") or window_id
    try:
        resolved, error = _resolve_native_ax_element(pid, snap, element_index)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if error:
        return {"ok": False, "error": error}
    element, services = resolved
    horizontal = str(direction).lower() in ("left", "right")
    current = element
    bar = None
    for _ in range(8):
        bar = _ax_value(current, "AXHorizontalScrollBar" if horizontal else "AXVerticalScrollBar", services)
        if bar is not None:
            break
        current = _ax_value(current, "AXParent", services)
        if current is None:
            break
    if bar is None:
        return {"ok": False, "error": "no AX scroll bar"}
    value = _ax_value(bar, "AXValue", services)
    if value is None:
        return {"ok": False, "error": "scroll bar value unreadable"}
    try:
        step = 0.1 * max(1, int(amount))
    except (TypeError, ValueError):
        step = 0.1
    delta = step if str(direction).lower() in ("down", "right") else -step
    nxt = min(1.0, max(0.0, float(value) + delta))
    try:
        err = services.AXUIElementSetAttributeValue(bar, "AXValue", nxt)
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
    if err not in (0, None):
        return {"ok": False, "error": f"AX scroll bar set failed: {err}"}
    return {"ok": True, "accepted": True, "path": "ax-scroll-bar", "value": nxt}


def _wait_for_scroll_change(pid, window_id=None, timeout_s=SCROLL_EFFECT_BUDGET_S):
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
            _pin_window({"timeout": timeout_s, "poll_ms": 50}, window_id),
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
