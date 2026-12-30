#!/usr/bin/env python3
"""Action speed profiles for compact MCP act. Default is balanced."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

SPEEDS = ("deliberate", "balanced", "fast")
DEFAULT_SPEED = "balanced"

# Verify poll fallback is always <= 50 ms. Balanced keeps the 2.0 s overall
# timeout that used to poll every 200 ms. Fast shortens waits, never skips verify.
_PROFILES = {
    "deliberate": {
        "verify_timeout_s": 2.5,
        "poll_s": 0.05,
        "settle_timeout_s": 0.8,
        "settle_min_quiet_s": 0.12,
        "new_document_settle_s": 0.8,
    },
    "balanced": {
        "verify_timeout_s": 2.0,
        "poll_s": 0.05,
        "settle_timeout_s": 0.6,
        "settle_min_quiet_s": 0.08,
        "new_document_settle_s": 0.6,
    },
    "fast": {
        "verify_timeout_s": 1.0,
        "poll_s": 0.05,
        "settle_timeout_s": 0.25,
        "settle_min_quiet_s": 0.04,
        "new_document_settle_s": 0.25,
    },
}

_SPEED_METHODS = frozenset({
    "click", "press_key", "hold_key", "type_text", "scroll", "set_value",
    "select_text", "perform_secondary_action", "drag", "open_item",
    "execute_plan", "wait_for_ui_change",
})


def normalize_speed(raw: Any) -> str | None:
    if raw is None:
        return None
    if not isinstance(raw, str):
        return None
    value = raw.strip().lower()
    return value if value in SPEEDS else None


def resolve_speed(arguments: dict[str, Any] | None = None) -> tuple[str | None, str | None]:
    """Return (speed, error). Act param wins over ACU_SPEED; default balanced."""
    args = arguments if isinstance(arguments, dict) else {}
    if "speed" in args and args.get("speed") is not None:
        speed = normalize_speed(args.get("speed"))
        if speed is None:
            return None, "invalid speed: expected deliberate, balanced, or fast"
        return speed, None
    env = os.environ.get("ACU_SPEED")
    if env is not None and str(env).strip():
        speed = normalize_speed(env)
        if speed is None:
            return None, "invalid ACU_SPEED: expected deliberate, balanced, or fast"
        return speed, None
    return DEFAULT_SPEED, None


def profile(speed: str) -> dict[str, float]:
    return dict(_PROFILES.get(speed) or _PROFILES[DEFAULT_SPEED])


def inject_speed(client: Any, speed: str, restore: Any) -> None:
    """Stamp speed onto service request params without changing typed signatures."""
    raw_call = getattr(client, "call", None)
    if not callable(raw_call):
        return

    def speed_call(method, params=None, *a, _raw=raw_call, **kw):
        payload = dict(params or {})
        if method in _SPEED_METHODS:
            payload.setdefault("speed", speed)
        return _raw(method, payload, *a, **kw)

    restore.callback(setattr, client, "call", raw_call)
    client.call = speed_call


def wait_for_ui_change(
    client: Any,
    app: str,
    *,
    timeout_s: float,
    baseline: str,
    speed: str,
    poll_s: float = 0.05,
    window_id: int | None = None,
) -> dict[str, Any] | None:
    """Ask the service to return as soon as the AX tree changes.

    Falls back to a <=50 ms sleep when the service method is missing.
    """
    timeout_s = max(0.0, float(timeout_s))
    poll_s = min(0.05, max(0.01, float(poll_s)))
    call = getattr(client, "call", None)
    if callable(call) and timeout_s > 0:
        try:
            waited = call(
                "wait_for_ui_change",
                {
                    "app": app,
                    "timeout": timeout_s,
                    "poll_ms": int(round(poll_s * 1000)),
                    "baseline": baseline,
                    "includeElements": True,
                    "speed": speed,
                    **({"windowId": window_id} if window_id is not None else {}),
                },
                retry=False,
            )
        except Exception:
            waited = None
        if isinstance(waited, dict) and waited.get("error_type") != "invalid_argument":
            if waited.get("text") is not None or waited.get("changed") is not None:
                return waited
    if timeout_s > 0:
        time.sleep(min(poll_s, timeout_s))
    return None


def log_act_timings(app: str, speed: str, payload: dict[str, Any]) -> None:
    """Append compact timings to the existing ACU cache log."""
    timings = payload.get("timings_ms")
    if not isinstance(timings, dict):
        return
    root = Path(os.environ.get("MACOS_CUA_CACHE_DIR") or os.path.expanduser("~/.cache/macos-cua"))
    try:
        root.mkdir(parents=True, exist_ok=True)
        row = {
            "ts": time.time(),
            "event": "act_timings",
            "app": app,
            "speed": speed,
            "ok": payload.get("ok") is True,
            "verified": payload.get("verified") is True,
            "timings_ms": {
                "resolve": int(timings.get("resolve") or 0),
                "dispatch": int(timings.get("dispatch") or 0),
                "settle": int(timings.get("settle") or 0),
                "verify": int(timings.get("verify") or 0),
                "delta": int(timings.get("delta") or 0),
                "total": int(timings.get("total") or 0),
            },
        }
        with (root / "acu-act.jsonl").open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row, separators=(",", ":"), ensure_ascii=True) + "\n")
    except OSError:
        return
