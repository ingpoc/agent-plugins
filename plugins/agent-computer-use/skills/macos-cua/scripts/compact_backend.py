#!/usr/bin/env python3
"""CUAService backend used by the compact MCP adapter."""
from __future__ import annotations

from contextlib import ExitStack
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

# RPCs that never post input; the takeover check waits for the first that can.
_TAKEOVER_READ_METHODS = frozenset({
    "get_app_state", "list_apps", "runtime_contract", "takeover_probe", "hide_agent_cursor",
    "cursor_status", "list_windows", "screenshot",
})
_TAKEOVER_READ_METHODS_TYPED = ("get_app_state", "list_apps")
_TAKEOVER_ACTION_METHODS = (
    "click", "press_key", "hold_key", "type_text", "scroll", "set_value", "select_text",
    "perform_secondary_action", "drag", "open_item", "execute_plan",
)

from state_delta import action_state_text, compact_ax_text, scroll_delta_text
from compact_verification import (
    apply_screenshot_policy,
    expect_is_new,
    expect_verified,
    expectation_is_new,
    expectation_is_supported,
)
from fail_feedback import apply_failure_feedback, VERIFICATION_REQUIRED
import visual_diff
from visual_diff import VisualCheck, apply_visual_result, visual_request, without_visual
from compact_form_fills import (
    compile_error_payload,
    compile_native_step,
    dispatch_labeled_set_value,
    dispatch_set_checked,
    fill_value_from_step,
    has_ui_effect,
    is_app_open_step,
    new_document_split,
    is_label_fill_step,
    observed_window_id,
    plan_must_be_sequential,
    plan_newline_refusal,
)
from acu_speed import (
    inject_speed,
    log_act_timings,
    profile as speed_profile,
    resolve_speed,
    wait_for_ui_change,
)

SCRIPT_DIR = Path(__file__).resolve().parent
PLUGIN_ROOT = next(parent for parent in (SCRIPT_DIR, *SCRIPT_DIR.parents) if (parent / "plugin.json").is_file())
SERVICE_DIR = SCRIPT_DIR.parent / "service"
DEFAULT_MAX = 80
MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SUPPORTED_VERSIONS = (MODERN_VERSION,) + LEGACY_VERSIONS
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_CLIENT_CAPS = "io.modelcontextprotocol/clientCapabilities"
META_SERVER_INFO = "io.modelcontextprotocol/serverInfo"
INSTRUCTIONS = (SCRIPT_DIR / "compact_instructions.txt").read_text()
NEW_DOCUMENT_SETTLE_S = 0.6
_CLI_FACADE: Any = None
_STEP_DROP = frozenset({
    "cursor_landing", "pid", "engine", "app", "render", "wait_ms", "timings_ms",
})


def _drop_nulls(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: _drop_nulls(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_drop_nulls(item) for item in value]
    return value


def _slim_step(item: Any) -> Any:
    if not isinstance(item, dict):
        return item
    return {key: value for key, value in item.items() if key not in _STEP_DROP and value is not None}


def slim_mcp_payload(payload: Any, *, geometry: bool = False) -> Any:
    """Drop nulls, bulky per-step native detail, and default AX frames."""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    if isinstance(out.get("results"), list):
        out["results"] = [_slim_step(item) for item in out["results"]]
    if isinstance(out.get("text"), str):
        out["text"] = compact_ax_text(out["text"], geometry=geometry)
    out.pop("timings_ms", None)
    if out.get("ok") is True:
        for key in ("error", "error_type", "expect", "completion", "method", "dispatched"):
            out.pop(key, None)
        results = out.get("results")
        if isinstance(results, list) and len(results) == 1 and isinstance(results[0], dict) and results[0].get("ok") is True:
            out.pop("results", None)
    if out.get("error_type") == "no_visual_change":
        visual = out.get("visual")
        if isinstance(visual, dict):
            visual = dict(visual)
            visual.pop("compared", None)
            out["visual"] = visual
        failure = out.get("failure")
        completed = None
        if isinstance(failure, dict):
            completed = failure.get("completed_steps")
        out["failure"] = {"completed_steps": completed or 0}
        out["text"] = "no_visual_change: region unchanged; do not claim done."
    return _drop_nulls(out)


def _cli_facade() -> Any:
    """The macos-cua CLI facade, which owns the verified scroll ladder."""
    global _CLI_FACADE
    if _CLI_FACADE is None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("macos_cua_mcp_cli", SCRIPT_DIR / "macos-cua.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _CLI_FACADE = module
    return _CLI_FACADE


NO_WINDOW_HINT = "App has no open window: cua_act op=open with just app shows it (no path), then act."


def _is_new_document_key(step: dict[str, Any]) -> bool:
    return str(step.get("key") or "").lower().replace(" ", "") in {
        "cmd+n", "command+n", "cmd+t", "command+t",
    }


def preflight_plan(client, params):
    try:
        verdict = client.call("execute_plan", {**params, "validate_only": True}, retry=False)
    except Exception as exc:
        verdict = {"error": f"preflight failed: {exc}"}
    # Fail closed: only an explicit validated verdict lets the plan run.
    if not (isinstance(verdict, dict) and verdict.get("validated") is True
            and verdict.get("ok") is True and verdict.get("dispatched") is False
            and not verdict.get("error_type") and not verdict.get("error")):
        invalid = isinstance(verdict, dict) and verdict.get("error_type") == "invalid_argument"
        return {
            "ok": False, "verified": False, "dispatched": False,
            "error": (verdict.get("error") if isinstance(verdict, dict) else None)
                     or "preflight did not validate the plan",
            "error_type": "invalid_argument" if invalid else "preflight_failed",
        }
    return None


class CUABackend:
    """Lazy JSON-RPC client. Tests replace compact_mcp._BACKEND."""

    def __init__(self) -> None:
        if str(SERVICE_DIR) not in sys.path:
            sys.path.insert(0, str(SERVICE_DIR))
        from cua_client import CUAClient  # noqa: WPS433

        self._client = CUAClient()

    def _cua(self):
        if self._client._sock is None:
            self._client.connect()
        return self._client

    def _reset(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass
        self._client.connect()

    def _rpc(self, fn, *, retry: bool = True):
        try:
            return fn(self._cua())
        except (ConnectionError, OSError, TimeoutError, socket.timeout):
            self._reset()
            if not retry:
                raise
            return fn(self._cua())

    def volume(self, direction: str) -> dict[str, Any]:
        return self._rpc(lambda client: client.call("system_volume", {"direction": direction}, retry=False), retry=False)

    def credential(self, operation: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._rpc(lambda client: client.call("credential_" + operation, arguments, retry=False), retry=False)

    def sessions(self, arguments: dict[str, Any]) -> dict[str, Any]:
        return self._rpc(lambda client: client.call("local_sessions", arguments))

    def voice_control(self, operation: str) -> dict[str, Any]:
        return self._rpc(lambda client: client.call("voice_control", {"operation": operation}, retry=False), retry=False)

    def state(self, app: str, **kwargs: Any) -> dict[str, Any]:
        from cua_client import RPCError

        max_elements = int(kwargs.get("max_elements") or DEFAULT_MAX)
        disable_diff = not bool(kwargs.get("diff"))
        want_shot = kwargs.get("screenshot") is True

        def _call(client):
            return client.get_app_state(
                app,
                disableDiff=disable_diff,
                maxElements=max_elements,
                includeScreenshot=want_shot,
            )

        try:
            result = self._rpc(_call)
            if not isinstance(result, dict) or not result.get("text"):
                self._reset()
                result = _call(self._cua())
        except RPCError as exc:
            if exc.code != -32001:
                raise
            return {"ok": False, "app": app, "running": False, "error_type": "app_not_running",
                    "error": "App is not running"}
        if not isinstance(result, dict):
            return {"ok": False, "error": "empty CUAService state", "app": app}
        text = str(result.get("text") or "")
        query = kwargs.get("query")
        if query:
            lines = [ln for ln in text.splitlines() if str(query) in ln]
            text = "\n".join(lines) if lines else text
        want_geometry = kwargs.get("geometry") is True
        out = {
            "ok": True,
            "app": result.get("app") or app,
            "text": compact_ax_text(text, geometry=want_geometry),
            "elementCount": result.get("elementCount"),
            "pid": result.get("pid"),
        }
        if want_shot:
            out["screenshot"] = result.get("screenshot")
        if result.get("elementCount") == 0:
            # Running but windowless (closed/hidden): acting blind here only burns retries.
            out["hint"] = NO_WINDOW_HINT
        return _drop_nulls(out)

    def _show_app_window(self, app: str) -> dict[str, Any]:
        """Launch the app, or send a running windowless app the reopen event, then observe it.

        ``open -a`` is what Dock/Finder do: launches when needed and makes a running app with
        no window show its main window (Calendar, Music, Notes...). Absolute path: the voice
        helper runs under launchd's minimal PATH.
        """
        try:
            proc = subprocess.run(
                ["/usr/bin/open", "-a", app],
                capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return {"ok": False, "error": f"could not open {app}: {exc}"[:240], "error_type": "app_not_found"}
        if proc.returncode != 0:
            reason = (proc.stderr or proc.stdout or "").strip().splitlines()
            return {
                "ok": False,
                "error": (reason[-1] if reason else f"open -a {app} failed")[:240],
                "error_type": "app_not_found",
                "hint": f"{app} is not installed under that name; tell the user.",
                "retryable": False,
            }
        state: dict[str, Any] = {}
        deadline = time.monotonic() + 6.0
        while True:
            try:
                state = self.state(app)
            except Exception as exc:  # noqa: BLE001 - app still launching
                state = {"ok": False, "error": str(exc)[:240],
                         "error_type": getattr(exc, "error_type", None), "hint": getattr(exc, "hint", None)}
            if state.get("error_type") in {"screen_locked", "display_asleep"}:
                return {key: state[key] for key in ("ok", "error", "error_type", "hint") if state.get(key) is not None}
            if state.get("ok") and state.get("elementCount"):
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.4)
        shown = bool(state.get("ok") and state.get("elementCount"))
        return {
            "ok": shown,
            "verified": shown,
            "dispatched": True,
            "completion": "verified" if shown else "unverified",
            "method": "open-app",
            "app": state.get("app") or app,
            "text": state.get("text") or "",
            "elementCount": state.get("elementCount"),
            **({} if shown else {"error_type": "observation_incomplete", "hint": NO_WINDOW_HINT}),
        }

    @staticmethod
    def _preflight(client, app, steps, arguments):
        """Validate sequential or mixed open plans before the first UI effect."""
        check_steps = []
        for step in steps:
            if is_app_open_step(step):
                check_steps.append({"method": "get_app_state", "params": {"raiseForInput": True}})
                continue
            try:
                native = compile_native_step(step)
            except (KeyError, TypeError, ValueError) as exc:
                return {"ok": False, "verified": False, "dispatched": False,
                        "error_type": "invalid_argument", "error": str(exc)}
            if native.get("compile_error"):
                if not is_label_fill_step(step):
                    return compile_error_payload(native["compile_error"], arguments.get("expect"))
                # Resolve the label after navigation. Validate its value now.
                native = {"method": "set_value", "params": {
                    "element_index": 0, "value": fill_value_from_step(step)}}
            check_steps.append(native)
        probe_params = {"app": app, "steps": check_steps}
        if arguments.get("resume_from") is not None:
            probe_params["resume_from"] = arguments.get("resume_from")
        return preflight_plan(client, probe_params)

    def act(self, app: str, arguments: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        self._verify_ms = 0
        self._verify_ran = False
        self._phases = {
            "resolve": 0, "dispatch": 0, "settle": 0, "verify": 0, "delta": 0,
        }
        self._act_started = started
        self._act_speed = "balanced"
        raw = self._act_raw(app, arguments)
        delta_started = time.perf_counter()
        slim = slim_mcp_payload(
            raw,
            geometry=isinstance(arguments, dict) and arguments.get("geometry") is True,
        )
        self._phases["delta"] = max(1, int(round((time.perf_counter() - delta_started) * 1000)))
        if self._verify_ran and self._verify_ms <= 0:
            self._verify_ms = 1
        self._phases["verify"] = int(self._verify_ms)
        timings = {
            "resolve": max(0, int(self._phases.get("resolve") or 0)),
            "dispatch": max(0, int(self._phases.get("dispatch") or 0)),
            "settle": max(0, int(self._phases.get("settle") or 0)),
            "verify": int(self._phases.get("verify") or 0),
            "delta": int(self._phases.get("delta") or 0),
            "total": max(1, int(round((time.perf_counter() - started) * 1000))),
        }
        if isinstance(slim, dict):
            log_act_timings(app, getattr(self, "_act_speed", "balanced"), {"timings_ms": timings, **slim})
            want = isinstance(arguments, dict) and (
                arguments.get("timings") is True or arguments.get("debug") is True
            )
            if want:
                slim["timings_ms"] = timings
            else:
                slim.pop("timings_ms", None)
        return slim

    def _act_raw(self, app: str, arguments: dict[str, Any]) -> dict[str, Any]:
        speed, speed_error = resolve_speed(arguments)
        if speed_error:
            return {"ok": False, "verified": False, "dispatched": False,
                    "error_type": "invalid_argument", "error": speed_error}
        self._act_speed = speed or "balanced"
        pace = speed_profile(self._act_speed)
        steps = arguments.get("steps", [arguments])
        if not isinstance(steps, list) or not 1 <= len(steps) <= 50 or not all(isinstance(s, dict) for s in steps):
            return {"ok": False, "verified": False, "dispatched": False,
                    "error_type": "invalid_argument", "error": "expected 1...50 step objects"}
        resume_from = arguments.get("resume_from", 0)
        if (
            not isinstance(resume_from, int) or isinstance(resume_from, bool)
            or resume_from < 0 or resume_from >= len(steps)
        ):
            valid = f"0..{len(steps) - 1}"
            return {
                "ok": False, "verified": False, "dispatched": False,
                "error": (
                    f"invalid resume_from {json.dumps(resume_from)}: must be an integer "
                    f"step index in {valid} (0-based, less than the {len(steps)} steps)"
                ),
                "error_type": "invalid_argument",
            }
        refused = plan_newline_refusal(steps)
        if refused is not None:
            return refused
        if len(steps) == 1 and is_app_open_step(steps[0]):
            return self._show_app_window(app)
        opening = any(map(is_app_open_step, steps))
        # cmd+n/cmd+t followed by more steps: run the whole plan as ONE sequential
        # plan. A native execute_plan pins every step to the window observed before
        # the plan (the old document), so typing would be refused as
        # type_refused_stale_document; the sequential loop re-observes the window
        # before each step. Splitting into two act() calls lost plan state across
        # the split (resume numbering, the takeover baseline during the settle
        # wait, earlier results on a later refusal), so the plan is never split.
        new_document_plan = new_document_split(arguments) is not None
        effectful = has_ui_effect({"steps": [step for step in steps if not is_app_open_step(step)]})
        expect = arguments.get("expect")
        allow_unverified = arguments.get("allow_unverified") is True
        visual = visual_request(expect) if effectful else None
        if visual is not None:
            bad_region = visual_diff.region_error(visual)
            if bad_region:
                return {"ok": False, "verified": False, "dispatched": False,
                        "error": bad_region, "error_type": "invalid_expect"}
        # AX predicates only; visual_change is checked on captures after dispatch.
        ax_expect = without_visual(expect) if visual is not None else expect
        ax_supported = expectation_is_supported(ax_expect)
        if effectful and not expectation_is_supported(expect) and not allow_unverified:
            early = {
                "ok": False,
                "verified": False,
                "dispatched": False,
                "error": "verification_required: mutating act needs expect",
                "error_type": VERIFICATION_REQUIRED,
            }
            return apply_failure_feedback(
                early, arguments=arguments, before_text="", after_text=""
            )

        check = None

        def _run(client):
            nonlocal check
            inject_speed(client, self._act_speed, restore)
            # Keep one slot per caller step, including local opens. A leading
            # launch is already complete when the native suffix starts.
            start = resume_from
            prefix = []
            if opening:
                refused = self._preflight(client, app, steps, arguments)
                if refused:
                    return refused
                if is_app_open_step(steps[start]):
                    shown = self._show_app_window(app)
                    if not shown.get("ok") or start + 1 == len(steps):
                        return shown
                    prefix.append(shown)
                    start += 1
            takeover: dict[str, Any] | None = None
            # Label fills after nav/click/type must not compile against a stale
            # pre-plan snapshot — sequential _one re-resolves each fill (r9 #3).
            use_execute_plan = (
                hasattr(client, "execute_plan")
                and not plan_must_be_sequential(steps)
                and not any(map(is_app_open_step, steps[start:]))
                and not new_document_plan
            )
            native_steps: list[dict[str, Any]] = []
            after_new = arguments.get("_after_new_document") is True
            elements_state: dict[str, Any] | None = None
            plan_window = None
            for step in steps:
                if is_app_open_step(step):
                    native_steps.append({"method": "get_app_state", "params": {"raiseForInput": True}})
                    continue
                if use_execute_plan and is_label_fill_step(step):
                    # Re-resolve immediately before each fill compile.
                    elements_state = self._get_app_state(
                        client, app, includeElements=True, disableDiff=True
                    )
                    seen = observed_window_id(elements_state)
                    if seen is not None:
                        plan_window = seen
                native = compile_native_step(
                    step,
                    after_new_document=after_new,
                    elements_state=elements_state,
                )
                if native.get("compile_error"):
                    if not use_execute_plan:
                        native_steps = []; break  # _dispatch resolves labels
                    return compile_error_payload(native["compile_error"], expect)
                native_steps.append(native)
                key = str(step.get("key") or "").lower().replace(" ", "")
                if key in {"cmd+n", "command+n", "cmd+t", "command+t"}:
                    after_new = True
                elif step.get("wait") is None:
                    after_new = False

            if visual is not None:
                # A foreground click can itself change window chrome/focus.
                # Capture only after activation, before dispatch, and compare
                # the very same window. Background-only scrolls never raise.
                foreground = any(
                    str(s.get("op") or s.get("action") or "").lower() not in {"scroll", "focus"}
                    and s.get("wait") is None
                    for s in steps[start:] if not is_app_open_step(s)
                )

                def shot(*, before_capture=False):
                    pin = {"window_id": plan_window} if plan_window is not None else {}
                    return self._get_app_state(
                        client, app, disableDiff=True, includeScreenshot=True,
                        raiseForInput=before_capture and foreground, **pin
                    )
                check = VisualCheck(visual, keep_files=arguments.get("screenshot") is True)
                check.take_before(lambda: shot(before_capture=True))
                if check.window_before is not None:
                    observed = observed_window_id(check.window_before)
                    if observed is None or (plan_window is not None and observed != plan_window):
                        check.cleanup()
                        return {"ok": False, "verified": False, "dispatched": False,
                                "error_type": "visual_capture_unavailable",
                                "error": "before capture did not identify the intended window"}
                    plan_window = observed
                if check.error:
                    check.cleanup()
                    return {"ok": False, "verified": False, "dispatched": False,
                            "error_type": "visual_capture_unavailable", "error": check.error}

            if not (native_steps and use_execute_plan) and not opening:
                refused = self._preflight(client, app, steps, arguments)
                if refused:
                    return refused
            dispatch_started = time.perf_counter()
            resolve_started = getattr(self, "_act_started", dispatch_started)
            self._phases["resolve"] = max(1, int(round((dispatch_started - resolve_started) * 1000)))
            if native_steps and use_execute_plan:
                # Pin keyboard plans to the observed window so press_key /
                # type_text children cannot land in a sibling window after a
                # focus switch (Codex r11 confirm major 3). Click-only plans
                # keep prior behavior (label fills already set plan_window).
                needs_keyboard_pin = any(
                    isinstance(s, dict)
                    and (
                        s.get("key")
                        or (
                            s.get("text") is not None
                            and not s.get("label")
                            and s.get("element") is None
                        )
                    )
                    for s in steps
                )
                if plan_window is None and needs_keyboard_pin:
                    elements_state = self._get_app_state(
                        client, app, includeElements=True, disableDiff=True
                    )
                    plan_window = observed_window_id(elements_state)
                if start:
                    plan = client.execute_plan(app, native_steps, window_id=plan_window, resume_from=start)
                elif plan_window is None:
                    plan = client.execute_plan(app, native_steps)
                else:
                    plan = client.execute_plan(app, native_steps, window_id=plan_window)
                if isinstance(plan, dict) and plan.get("error_type") == "invalid_argument":
                    return {
                        "ok": False, "verified": False, "dispatched": False,
                        "error": plan.get("error"), "error_type": "invalid_argument",
                    }
                takeover = plan if isinstance(plan, dict) and plan.get("error_type") == "user_takeover" else None
                before = plan.get("before") if isinstance(plan, dict) else {}
                after = plan.get("after") if isinstance(plan, dict) else {}
                raw_results = plan.get("results") if isinstance(plan, dict) else []
                results = [
                    self._normalize_step_result(item)
                    for item in (raw_results if isinstance(raw_results, list) else [])
                ]
                if (
                    len(native_steps) == 1
                    and native_steps[0].get("method") == "type_text"
                    and len(results) == 1
                    and results[0].get("ok") is not True
                ):
                    failure = results[0]
                    failure_text = " ".join(
                        str(failure.get(key) or "").lower()
                        for key in ("error", "error_type", "message", "reason")
                    )
                    if (
                        failure.get("dispatched") is False
                        and plan.get("dispatched") is not True
                        and plan_window is not None
                        and any(token in failure_text for token in ("stale", "detached", "out of range"))
                    ):
                        current = self._get_app_state(
                            client, app, includeElements=True, disableDiff=True
                        )
                        if observed_window_id(current) == plan_window:
                            before = after = current
                            results = [self._normalize_step_result(client.type_text(
                                app, **native_steps[0]["params"], window_id=plan_window
                            ))]
            else:
                before = self._get_app_state(
                    client, app, disableDiff=True, includeScreenshot=False, includeElements=True
                )
                results = []
                after_new = arguments.get("_after_new_document") is True
                for skipped in steps[:start]:
                    if not isinstance(skipped, dict):
                        continue
                    if _is_new_document_key(skipped):
                        after_new = True
                    elif skipped.get("wait") is None:
                        after_new = False
                probe = len(steps) > 1 and hasattr(client, "call")
                # Check for user input right before the step's first action RPC,
                # not at loop start: the step's own observation RPCs (state,
                # list_apps) sit between the previous mark and its dispatch, and
                # a check at loop start lands < slack (50 ms) after the mark, so
                # the guard ignored any input there.
                gate = {"armed": False, "index": 0, "hit": None}
                raw_call = getattr(client, "call", None)
                if probe and callable(raw_call):
                    def check_now():
                        checked = raw_call("takeover_probe", {"op": "check"}, retry=False)
                        if isinstance(checked, dict) and checked.get("user_takeover") is True:
                            gate["hit"] = gate["index"]
                            return True
                        return False

                    def gated_call(method, params=None, *a, _raw=raw_call, **kw):
                        if gate["hit"] is not None and method not in _TAKEOVER_READ_METHODS:
                            return {"ok": False, "dispatched": False, "error_type": "user_takeover",
                                    "error": "user_takeover"}
                        if gate["armed"] and method not in _TAKEOVER_READ_METHODS:
                            gate["armed"] = False
                            if check_now():
                                return {"ok": False, "dispatched": False, "error_type": "user_takeover",
                                        "error": "user_takeover"}
                        result = _raw(method, params, *a, **kw)
                        if gate["armed"] and method in _TAKEOVER_READ_METHODS and method != "takeover_probe":
                            if check_now():
                                gate["armed"] = False
                        return result
                    # A persistent MCP client must not carry a paused plan's
                    # takeover guard into the next call.
                    restore.callback(setattr, client, "call", raw_call)
                    client.call = gated_call
                    # Typed client methods call self.call; wrap them too for
                    # clients whose typed methods bypass call.
                    for name in _TAKEOVER_READ_METHODS_TYPED:
                        fn = getattr(client, name, None)
                        if not callable(fn):
                            continue

                        def gated_read(*a, _fn=fn, **kw):
                            result = _fn(*a, **kw)
                            if gate["armed"] and check_now():
                                gate["armed"] = False
                            return result
                        restore.callback(setattr, client, name, fn)
                        setattr(client, name, gated_read)
                    for name in _TAKEOVER_ACTION_METHODS:
                        fn = getattr(client, name, None)
                        if not callable(fn) or name == "call":
                            continue

                        def gated_method(*a, _fn=fn, **kw):
                            if gate["hit"] is not None:
                                return {"ok": False, "dispatched": False, "error_type": "user_takeover",
                                        "error": "user_takeover"}
                            if gate["armed"]:
                                gate["armed"] = False
                                if check_now():
                                    return {"ok": False, "dispatched": False, "error_type": "user_takeover",
                                            "error": "user_takeover"}
                            return _fn(*a, **kw)
                        restore.callback(setattr, client, name, fn)
                        setattr(client, name, gated_method)
                for index, step in enumerate(steps):
                    if index < start:
                        continue
                    if probe and index > start:
                        gate["armed"], gate["index"] = True, index
                        if is_app_open_step(step) or step.get("wait") is not None:
                            # A local open or wait sends no action RPC: check just before it.
                            gate["armed"] = False
                            if check_now():
                                takeover = {"completed_steps": index}
                                break
                    is_wait = step.get("wait") is not None
                    if probe and is_wait and index == start:
                        client.call("takeover_probe", {"op": "mark"}, retry=False)
                    item = self._normalize_step_result(
                        self._show_app_window(app) if is_app_open_step(step) else
                        self._one(client, app, step, after_new_document=after_new)
                    )
                    if gate["hit"] is not None:
                        takeover = {"completed_steps": gate["hit"]}
                        break
                    results.append(item)
                    if gate["armed"] and item.get("ok") is True:
                        # Step posted no input (e.g. checkbox already set): check
                        # now and keep the baseline so the window stays open.
                        gate["armed"] = False
                        if check_now():
                            takeover = {"completed_steps": index + 1}
                            break
                        continue
                    gate["armed"] = False
                    # A wait posts no input: keep the baseline so input during the
                    # wait still counts at the next check.
                    if probe and not is_wait:
                        client.call("takeover_probe", {"op": "mark"}, retry=False)
                    if item.get("ok") is not True:
                        break
                    if _is_new_document_key(step):
                        after_new = True
                        if new_document_plan and item.get("ok") is True and index + 1 < len(steps):
                            # Let the new window settle. No takeover mark here:
                            # input during the settle stays "since cmd+n" and the
                            # next step's check pauses before dispatching it.
                            time.sleep(pace["new_document_settle_s"])
                    elif step.get("wait") is None:
                        after_new = False
                after = self._get_app_state(
                    client, app, disableDiff=True, includeScreenshot=False, includeElements=True
                )

            results = prefix + results
            dispatch_ms = int(round((time.perf_counter() - dispatch_started) * 1000)) if "dispatch_started" in locals() else 0
            settle_ms = 0
            for item in results:
                settled = item.get("settled") if isinstance(item, dict) else None
                if isinstance(settled, dict):
                    settle_ms += int(settled.get("elapsed_ms") or 0)
            self._phases["dispatch"] = max(1, dispatch_ms)
            self._phases["settle"] = settle_ms
            if takeover is not None:
                if check is not None:
                    check.cleanup()
                stopped = int(takeover.get("completed_steps") or 0)
                return {
                    "ok": False,
                    "verified": False,
                    "dispatched": stopped > 0,
                    "completion": "unverified",
                    "error_type": "user_takeover",
                    "error": f"user_takeover: paused before step {stopped}",
                    "completed_steps": stopped,
                    "stopped_step": stopped,
                    "resume_from": stopped,
                    "hint": (
                        f"User mouse or keyboard input since the previous step; paused before step {stopped} "
                        "(0-based). Do not continue automatically. When the user is done, re-send the same "
                        f"steps with resume_from={stopped}."
                    ),
                    "results": results,
                }
            before_text = str(before.get("text") or "") if isinstance(before, dict) else ""
            all_success = all(item.get("ok") is True for item in results) and bool(results)
            # A failed receipt can still have posted input. Keep completion
            # separate from dispatch; never authorize automatic replay.
            dispatched = bool(all_success or any(
                item.get("dispatched") is True or item.get("ok") is True for item in results
            ))
            partial = not all_success and any(item.get("ok") is True for item in results[:-1])
            verify_started = time.perf_counter()
            verification_window_invalid = False
            self._verify_ran = bool(all_success and effectful and ax_supported)
            if all_success and effectful and ax_supported:
                # AX trees can lag shell and TextEdit updates. Wait on the
                # service AX observer / changed-signal, with a <=50 ms fallback
                # poll, and return as soon as the expected change is observed.
                verify_window = plan_window or observed_window_id(after) or observed_window_id(before)
                deadline = time.monotonic() + pace["verify_timeout_s"]
                while True:
                    text = str(after.get("text") or "") if isinstance(after, dict) else ""
                    if verify_window is not None and observed_window_id(after) not in (None, verify_window):
                        verification_window_invalid = True
                        after = {}
                        break
                    if expectation_is_new(ax_expect, before_text, text, results, after if isinstance(after, dict) else {}):
                        break
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    waited = wait_for_ui_change(
                        client, app,
                        timeout_s=remaining,
                        baseline=text,
                        speed=self._act_speed,
                        poll_s=pace["poll_s"],
                        window_id=verify_window,
                    )
                    if isinstance(waited, dict) and waited.get("running") is False:
                        after = waited
                        break
                    if isinstance(waited, dict) and waited.get("text") is not None:
                        if verify_window is None or observed_window_id(waited) != verify_window:
                            verification_window_invalid = True
                            after = {}
                            break
                        after = waited
                        # Service already waited the remaining timeout with no change.
                        if waited.get("changed") is False:
                            break
                        continue
                    try:
                        after = self._get_app_state(
                            client, app, disableDiff=True, includeScreenshot=False, includeElements=True,
                            maxElements=1000,
                            **({"windowId": verify_window} if verify_window is not None else {}),
                        )
                        if verify_window is None or observed_window_id(after) != verify_window:
                            verification_window_invalid = True
                            after = {}
                            break
                    except Exception as exc:
                        if getattr(exc, "code", None) == -32001:
                            after = {"running": False}
                        break
            elapsed_verify = (time.perf_counter() - verify_started) * 1000
            self._verify_ms = max(1, int(round(elapsed_verify))) if self._verify_ran else 0
            text = str(after.get("text") or "") if isinstance(after, dict) else ""
            if not all_success or verification_window_invalid:
                verified = False
            elif effectful and visual is None and expectation_is_supported(expect):
                verified = expectation_is_new(expect, before_text, text, results)
                if isinstance(expect, (list, dict)):
                    verified = expectation_is_new(expect, before_text, text, results, after if isinstance(after, dict) else {})
            elif effectful and visual is not None and ax_supported:
                verified = expectation_is_new(ax_expect, before_text, text, results, after if isinstance(after, dict) else {})
            elif effectful and visual is not None:
                verified = dispatched  # visual_change decides below
            else:
                verified = bool(dispatched and not effectful and text)
            ok = bool(dispatched and verified and not partial)
            last = results[-1] if results else {}
            payload = {
                "ok": ok,
                "verified": verified,
                "dispatched": dispatched,
                "completion": "verified" if verified else "unverified",
                "method": last.get("method"),
                "text": self._success_text(steps, results, before_text, text, ok, effectful),
                "results": results,
                "expect": expect,
                "error": (
                    "completion_unverified: action was dispatched; read error_type/nearby (or one state) and do not claim done"
                    if dispatched and not verified
                    else last.get("error")
                ),
                "error_type": "completion_unverified" if dispatched and not verified else None,
            }
            if results and last.get("ok") is not True:
                payload["failed_step"] = resume_from + len(results)
            if partial:
                # Report the failing step's own error, not "completion_unverified".
                payload["partial"] = True
                payload["error"] = last.get("error")
                payload["error_type"] = last.get("error_type")
            if isinstance(after, dict) and after.get("running") is False:
                payload["app_running"] = False
                payload.update(error_type="app_not_running", error="App is not running",
                               hint="Tell the user the app is not running or not installed; do not retry by bundle ID.",
                               retryable=False)
            if check is not None:
                if all_success and payload.get("app_running") is not False:
                    visual_started = time.perf_counter()
                    payload = apply_visual_result(payload, check.compare_after(shot), ax_ok=bool(verified))
                    self._verify_ran = True
                    self._verify_ms = max(1, int(round((time.perf_counter() - visual_started) * 1000)))
                    ok = bool(payload.get("ok"))
                else:
                    check.cleanup()
            def fetch():
                from cua_client import RPCError
                try:
                    return self._get_app_state(
                        client, app, disableDiff=True, includeScreenshot=True
                    )
                except RPCError as exc:
                    if exc.code != -32001:
                        raise
                    payload["app_running"] = False
                    return {"running": False}
            policy = dict(before=before, after=after, arguments=arguments, fetch=fetch)
            if not ok:
                # allow_unverified without expect: dispatch-only; keep compact delta, not expect_unverified spam
                if (
                    allow_unverified
                    and dispatched
                    and not expectation_is_supported(expect)
                ):
                    payload["error_type"] = "allow_unverified"
                    payload["completion"] = "unverified"
                    delta = action_state_text(before_text, text) if effectful else ""
                    prefix = "allow_unverified: dispatched; do not claim done."
                    if delta.startswith("Δ") or delta.startswith("Changes during action") or delta.startswith("No changes during action"):
                        body = prefix + "\n" + delta
                    else:
                        body = prefix + " One fresh state only if labels unknown; else retry act."
                    payload["text"] = body
                    payload["full_text_omitted"] = True
                else:
                    payload = apply_failure_feedback(
                        payload,
                        arguments=arguments,
                        before_text=before_text,
                        after_text=text,
                    )
            if payload.get("app_running") is False:
                policy["fetch"] = None
            if not ok and last.get("error_code"):
                payload["error_code"] = last["error_code"]
            payload = apply_screenshot_policy(payload, **policy)
            if check is not None:
                attached = {visual_diff._shot_path({"screenshot": payload.get(k)})
                            for k in ("screenshot", "screenshot_before", "screenshot_after")}
                check.owned = [path for path in check.owned if path not in attached]
                check.cleanup()
            return payload

        try:
            with ExitStack() as restore:
                return self._rpc(_run, retry=False)
        except Exception as exc:
            if check is not None:
                check.cleanup()  # before capture must not outlive a failed act
            err = str(exc)
            if getattr(exc, "code", None) == -32001:
                return {"ok": False, "app": app, "running": False, "error": "App is not running",
                        "error_type": "app_not_running", "retryable": False,
                        "hint": "Tell the user the app is not running or not installed; do not retry by bundle ID."}
            # Native RPC may raise before a structured step result exists.
            after = ""
            try:
                st = self.state(app)
                after = str(st.get("text") or "") if isinstance(st, dict) else ""
            except Exception:
                after = ""
            payload = {
                "ok": False,
                "verified": False,
                "dispatched": False,
                "completion": "unverified",
                "text": after,
                "results": [{"ok": False, "error": err}],
                "expect": arguments.get("expect"),
                "error": err,
                "error_type": getattr(exc, "error_type", None),
            }
            return apply_failure_feedback(
                payload, arguments=arguments, before_text="", after_text=after
            )

    def focus(self, app: str) -> dict[str, Any]:
        """Raise and activate ``app`` (AX raise through CUAService; never moves the real mouse)."""
        try:
            return self._rpc(lambda client: self._focus_app(client, app))
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200]}

    def frontmost_app(self) -> str | None:
        """Name of the active regular app per CUAService ``list_apps``; None when unknown."""
        try:
            apps = self._rpc(lambda client: client.call("list_apps", {}))
        except Exception:
            return None
        if isinstance(apps, dict):
            apps = apps.get("apps")
        for item in apps if isinstance(apps, list) else []:
            if isinstance(item, dict) and item.get("isActive") is True:
                return str(item.get("name") or "") or None
        return None

    def hide_agent_cursor(self) -> dict[str, Any]:
        def _run(client):
            return client.hide_agent_cursor()

        try:
            result = self._rpc(_run)
            return result if isinstance(result, dict) else {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _one(
        self, client: Any, app: str, step: dict[str, Any], after_new_document: bool = False
    ) -> dict[str, Any]:
        try:
            return self._dispatch(client, app, step, after_new_document)
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def _dispatch(
        self,
        client: Any,
        app: str,
        step: dict[str, Any],
        after_new_document: bool = False,
    ) -> dict[str, Any]:
        if step.get("wait") is not None:
            seconds = min(max(float(step["wait"]), 0.0), 45.0)
            time.sleep(seconds)
            return {"ok": True, "method": "wait", "wait": seconds}
        op = str(step.get("op") or "").lower()
        action_name = str(step.get("action") or "")
        if not op and action_name.lower() in {
            "open", "reveal", "scroll", "drag", "select_text",
        }:
            op = action_name.lower()
        if op in {"focus", "raise", "activate"}:
            return self._focus_app(client, app)
        if op in {"open", "reveal"}:
            kwargs = {
                key: step[key] for key in ("path", "url") if step.get(key) is not None
            }
            if op == "reveal":
                kwargs["reveal"] = True
            return client.open_item(app, **kwargs)
        if op == "scroll":
            return self._verified_scroll(client, app, step)
        if op == "drag":
            return client.drag(
                app,
                *[float(step[key]) for key in ("from_x", "from_y", "to_x", "to_y")],
            )
        if op == "select_text":
            kwargs = {
                key: step[key]
                for key in ("prefix", "suffix", "selection_type")
                if step.get(key) is not None
            }
            return client.select_text(
                app, int(step["element"]), str(step.get("text") or ""), **kwargs
            )
        key = step.get("key")
        if key:
            # Pin keyboard to the observed window (Codex r11 confirm major 3).
            state = self._get_app_state(
                client, app, includeElements=True, disableDiff=True
            )
            wid = observed_window_id(state)
            if wid is not None:
                return client.press_key(app, str(key), window_id=wid)
            return client.press_key(app, str(key))
        text = step.get("text")
        element = step.get("element")
        action = step.get("action")
        action_name = str(action or "").lower()
        fill_value = fill_value_from_step(step)
        if action_name == "set_checked":
            return dispatch_set_checked(
                client, app, step,
                lambda: self._get_app_state(client, app, includeElements=True, disableDiff=True),
            )
        if action_name == "set_value" and fill_value is not None:
            return dispatch_labeled_set_value(
                client, app, step, element, fill_value,
                lambda: self._get_app_state(client, app, includeElements=True, disableDiff=True),
            )
        if text is not None and element is not None and step.get("label") is None:
            state = self._get_app_state(
                client, app, includeElements=True, disableDiff=True
            )
            wid = observed_window_id(state)
            if wid is not None:
                return client.set_value(app, int(element), str(text), window_id=wid)
            return client.set_value(app, int(element), str(text))
        if text is not None and step.get("label") is None and element is None:
            state = self._get_app_state(
                client, app, includeElements=True, disableDiff=True
            )
            wid = observed_window_id(state)
            if wid is not None:
                return client.type_text(
                    app, str(text), after_new_document=after_new_document, window_id=wid
                )
            return client.type_text(
                app, str(text), after_new_document=after_new_document
            )
        element = step.get("element")
        if action and element is not None and action_name not in {"click", "set_value", "type"}:
            return client.perform_secondary_action(app, int(element), str(action))
        kwargs: dict[str, Any] = {}
        if step.get("label"):
            kwargs["label"] = str(step["label"])
        if element is not None:
            kwargs["element_index"] = int(element)
        # Fail closed: never attach coordinate fallback alongside a label target.
        if not step.get("label") and step.get("x") is not None and step.get("y") is not None:
            kwargs["x"] = float(step["x"])
            kwargs["y"] = float(step["y"])
        if not kwargs:
            action = str(step.get("action") or "").lower()
            if step.get("focus") is True or action in {"focus", "raise", "activate"}:
                return self._focus_app(client, app)
            # App-only act (launch + raise) — common for "bring X to front".
            meta = {
                "step_label",
                "expect",
                "risky",
                "app",
                "steps",
                "action",
                "focus",
            }
            if not any(k not in meta and step.get(k) is not None for k in step):
                return self._focus_app(client, app)
            return {"ok": False, "error": "act needs label, element, text, key, or x/y"}
        return client.click(app, **kwargs)

    def _success_text(self, steps, results, before_text, text, ok, effectful):
        scroll_result = next(
            (item for item in reversed(results or [])
             if isinstance(item, dict) and (
                 item.get("scroll_direction") or item.get("path") in {
                     "native_ax_scroll", "service_scroll", "page-key", "ax-scroll-bar",
                 }
             )),
            None,
        )
        if scroll_result is not None and ok:
            summary = scroll_delta_text(
                scroll_result.get("scroll_direction") or "down",
                scroll_result.get("scroll_before"),
                scroll_result.get("scroll_after"),
            )
            if scroll_result.get("cursor_feedback") is False:
                summary += "; pointer feedback unavailable"
            return summary
        if ok and effectful:
            return action_state_text(before_text, text)
        return text

    def _focus_app(self, client: Any, app: str) -> dict[str, Any]:
        result = self._get_app_state(
            client, app, disableDiff=True, raiseForInput=True
        )
        if isinstance(result, dict) and result.get("app"):
            return {"ok": True, "method": "focus", "app": result.get("app")}
        return {"ok": False, "error": f"could not focus {app}"}

    def _verified_scroll(self, client: Any, app: str, step: dict[str, Any]) -> dict[str, Any]:
        """MCP scroll through the CLI's verified ladder (runtime_scroll.scroll).

        Native AX page action, then wheel only if AX did not dispatch.
        Accepted but unobserved movement fails closed without replay.
        """
        state = self._get_app_state(client, app, includeElements=True, disableDiff=True)
        pid, wid = state.get("pid"), observed_window_id(state)
        if pid is None or wid is None:
            return {"ok": False, "error": "scroll needs the target pid and window",
                    "error_code": "window_mismatch"}
        elements = [e for e in state.get("elements") or [] if isinstance(e, dict)]
        if step.get("element") is not None:
            index = int(step["element"])
        else:
            # No element: measure from a scroll area / text area, else the window.
            preferred = ("AXScrollArea", "AXTextArea", "AXList", "AXTable", "AXOutline", "AXWebArea")
            pick = next((e for role in preferred for e in elements if e.get("role") == role), None)
            pick = pick or next((e for e in elements if e.get("role") == "AXWindow"), None)
            if pick is None or pick.get("element_index") is None:
                return {"ok": False, "error": "scroll found no element to measure",
                        "error_code": "scroll_no_effect"}
            index = int(pick["element_index"])
        facade = _cli_facade()
        before_marker = None
        try:
            before_marker = facade._visible_marker(
                int(pid), int(wid), index, state, str(step.get("direction") or "down"), True
            )
        except Exception:
            before_marker = None
        result = facade.scroll(
            int(pid), int(wid), str(step.get("direction") or "down"),
            int(step.get("pages") or 1), by="page", element_index=index,
            visible_set=True,
        )
        after_marker = None
        try:
            after_marker = facade._visible_marker(
                int(pid), int(wid), index, state, str(step.get("direction") or "down"), True
            )
        except Exception:
            after_marker = None
        if isinstance(result, dict):
            result["scroll_before"] = before_marker
            result["scroll_after"] = after_marker
            result["scroll_direction"] = str(step.get("direction") or "down")
        if result.get("ok") is True and result.get("moved") is not True:
            # MCP must not report ok unmeasured.
            result = {**result, "ok": False, "dispatched": True, "moved": result.get("moved"),
                      "error": "scroll movement could not be measured",
                      "error_code": "scroll_no_effect"}
        return result

    def _get_app_state(self, client: Any, app: str, **kwargs: Any) -> dict[str, Any]:
        for attempt in range(3):
            try:
                return client.get_app_state(app, **kwargs)
            except Exception as exc:
                if "No window for app:" not in str(exc) or attempt == 2:
                    raise
                time.sleep(0.4)
        raise AssertionError("unreachable")

    def _normalize_step_result(self, result: Any) -> dict[str, Any]:
        if not isinstance(result, dict):
            return {"ok": False, "error": "step result must be an object"}
        if result.get("method") != "cgevent-click":
            return result
        point = result.get("point")
        if not isinstance(point, dict):
            return {**result, "ok": False, "error": "nonfinite click point"}
        if point.get("x") is None or point.get("y") is None:
            return {**result, "ok": False, "error": "nonfinite click point"}
        return result
