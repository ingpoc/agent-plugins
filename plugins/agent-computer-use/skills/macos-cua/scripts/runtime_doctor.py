# Runtime dependencies are supplied by macos-cua.py.
# ruff: noqa: F821
"""`doctor`: is this CUAService instance worth driving?

Reports service health and TCC grants. May recover CUAService and retire the
legacy operator; never drives an app or calls the retired cua-driver.
For read-only status use `bin/acu status --short`.
"""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

_LEGACY = Path(__file__).resolve().parent / "legacy_operator_migration.py"
_spec = importlib.util.spec_from_file_location("legacy_operator_migration", _LEGACY)
_legacy = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(_legacy)
retire_legacy_operator = _legacy.retire_legacy_operator


def cuaservice_tcc_status():
    """Read Accessibility and Screen Recording from CUAService `status --json`.

    These grants belong to the service process. They do not depend on Finder,
    or any other app, having an on-screen window.
    """
    service_dir = str(Path(__file__).resolve().parents[1] / "service")
    if service_dir not in sys.path:
        sys.path.insert(0, service_dir)
    import cua_client  # noqa: WPS433

    binary = Path(cua_client.SERVICE_BIN)
    if not binary.is_file():
        return {"error": f"CUAService binary missing: {binary}"}
    try:
        proc = subprocess.run(
            [str(binary), "status", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"error": str(exc)}
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "status failed").strip()[:200]
        return {"error": detail or "CUAService status failed"}
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {"error": "CUAService status returned invalid JSON"}
    perms = payload.get("permissions") if isinstance(payload, dict) else None
    if not isinstance(perms, dict):
        return {"error": "CUAService status omitted permissions"}
    return {
        "accessibility": perms.get("accessibility"),
        "screen_recording": perms.get("screen_recording"),
    }


def _doctor_permissions():
    status = cuaservice_tcc_status() or {}
    perms = {
        "accessibility": status.get("accessibility"),
        "screen_recording": status.get("screen_recording"),
    }
    ok = all(value is True for value in perms.values())
    error = status.get("error")
    result = {"ok": ok, **perms}
    if error:
        result["error"] = error
    elif not ok:
        missing = [name for name, value in perms.items() if value is not True]
        result["error"] = "PERMISSION_MISSING:" + ",".join(missing)
    return result


def _doctor_legacy_operator():
    retirement = retire_legacy_operator()
    return {
        "ok": retirement.get("ok") is True,
        "already_retired": retirement.get("already_retired"),
        "unloaded": retirement.get("unloaded"),
        "trashed": retirement.get("trashed"),
        "required": False,
        **({"reason": retirement["reason"]} if retirement.get("reason") else {}),
    }


def doctor():
    """Return {"ok", "failed", "checks"}; ok only when every required check is True."""
    checks = {}
    health = cuaservice_health() or {}
    checks["cuaservice"] = {"ok": health.get("ok") is True, **{
        key: health[key] for key in ("socket", "error", "recovery") if key in health
    }}
    for name, probe in (
        ("permissions", _doctor_permissions),
        ("legacy_operator", _doctor_legacy_operator),
    ):
        if not checks["cuaservice"]["ok"] and name == "permissions":
            checks[name] = {"ok": False, "error": "skipped: CUAService not healthy"}
            continue
        try:
            checks[name] = probe()
        except Exception as exc:  # doctor reports, never raises
            checks[name] = {"ok": False, "error": str(exc)}
    if "legacy_operator" in checks:
        checks["legacy_operator"]["required"] = False
    failed = [
        name
        for name, check in checks.items()
        if check.get("required", True) and not check["ok"]
    ]
    return {"ok": not failed, "failed": failed, "checks": checks}
