#!/usr/bin/env python3
"""Speed mode, event-driven verify, batching, and timings. No live apps."""
from __future__ import annotations

import importlib.util
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SERVICE = ROOT / "service"


def _load(name: str, directory: Path = SCRIPTS):
    spec = importlib.util.spec_from_file_location(name, directory / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compact_mcp = _load("compact_mcp")
compact_backend = _load("compact_backend")
acu_speed = _load("acu_speed")


BEFORE = 'Window: "Form"\n  [1] AXTextField "Name" value=""\n  [2] AXButton "Save"'
AFTER = 'Window: "Form"\n  [1] AXTextField "Name" value="Ada"\n  [2] AXButton "Save"'
ELEMENTS_AFTER = [
    {"element_index": 1, "role": "AXTextField", "label": "Name", "value": "Ada"},
    {"element_index": 2, "role": "AXButton", "label": "Save", "value": None},
]


class SpeedResolveTests(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("ACU_SPEED", None)

    def test_default_is_balanced(self):
        os.environ.pop("ACU_SPEED", None)
        speed, err = acu_speed.resolve_speed({})
        self.assertIsNone(err)
        self.assertEqual(speed, "balanced")

    def test_act_param_wins_over_env(self):
        os.environ["ACU_SPEED"] = "deliberate"
        speed, err = acu_speed.resolve_speed({"speed": "fast"})
        self.assertIsNone(err)
        self.assertEqual(speed, "fast")

    def test_env_used_when_param_omitted(self):
        os.environ["ACU_SPEED"] = "fast"
        speed, err = acu_speed.resolve_speed({})
        self.assertIsNone(err)
        self.assertEqual(speed, "fast")

    def test_invalid_speed_is_refused(self):
        speed, err = acu_speed.resolve_speed({"speed": "turbo"})
        self.assertIsNone(speed)
        self.assertIn("deliberate, balanced, or fast", err)

    def test_fast_profile_shortens_waits_but_keeps_verify(self):
        balanced = acu_speed.profile("balanced")
        fast = acu_speed.profile("fast")
        self.assertLess(fast["verify_timeout_s"], balanced["verify_timeout_s"])
        self.assertLess(fast["settle_timeout_s"], balanced["settle_timeout_s"])
        self.assertLessEqual(fast["poll_s"], 0.05)
        self.assertGreater(fast["verify_timeout_s"], 0)
        source = (SCRIPTS / "compact_backend.py").read_text()
        self.assertNotIn("time.sleep(min(0.2, remaining))", source)
        self.assertIn("wait_for_ui_change", source)
        self.assertIn("never skips verify", (SCRIPTS / "acu_speed.py").read_text())


class _PlanClient:
    def __init__(self, after_text=AFTER, delay_reads=0):
        self.calls = []
        self.after_text = after_text
        self.delay_reads = delay_reads
        self.reads = 0
        self.plans = []

    def call(self, method, params=None, *a, **kw):
        params = dict(params or {})
        self.calls.append((method, params))
        if method == "wait_for_ui_change":
            changed = self.after_text != (params.get("baseline") or "")
            return {
                "ok": True,
                "changed": changed,
                "text": self.after_text,
                "windowId": 9,
                "elements": ELEMENTS_AFTER,
            }
        if method == "execute_plan" and params.get("validate_only"):
            return {"ok": True, "validated": True, "dispatched": False}
        return {"ok": True}

    def execute_plan(self, app, steps, **kwargs):
        self.plans.append((app, steps, kwargs))
        self.call("execute_plan", {"app": app, "steps": steps, **kwargs})
        return {
            "ok": True,
            "before": {"text": BEFORE, "windowId": 9},
            "after": {"text": BEFORE, "windowId": 9},
            "results": [{"ok": True, "method": "ax-press"} for _ in steps],
        }

    def get_app_state(self, app, **kwargs):
        self.reads += 1
        text = BEFORE if self.reads <= self.delay_reads else self.after_text
        return {"app": app, "text": text, "elements": ELEMENTS_AFTER, "windowId": 9}


class SpeedActTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = mock.patch.dict(os.environ, {
            "MACOS_CUA_CACHE_DIR": self.tmp.name,
            "ACU_SPEED": "",
        })
        self.env.start()
        os.environ.pop("ACU_SPEED", None)

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def _backend(self, client):
        class Backend(compact_backend.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                return fn(client)

        return Backend()

    def test_speed_is_passed_on_execute_plan_params(self):
        client = _PlanClient()
        payload = self._backend(client).act("Form", {
            "steps": [
                {"op": "click", "label": "Name"},
                {"text": "Ada"},
                {"key": "Return"},
            ],
            "expect": "Ada",
            "speed": "fast",
        })
        self.assertTrue(payload.get("ok"), payload)
        self.assertTrue(payload.get("verified"), payload)
        plan_calls = [params for method, params in client.calls if method == "execute_plan"]
        self.assertTrue(plan_calls, client.calls)
        self.assertEqual(plan_calls[0].get("speed"), "fast")
        self.assertEqual(len(client.plans), 1)
        self.assertEqual(len(client.plans[0][1]), 3)

    def test_verify_returns_as_soon_as_change_is_observed(self):
        client = _PlanClient(delay_reads=0)
        started = time.monotonic()
        payload = self._backend(client).act("Form", {
            "steps": [{"text": "Ada"}],
            "expect": "Ada",
            "speed": "balanced",
        })
        elapsed = time.monotonic() - started
        self.assertTrue(payload.get("verified"), payload)
        waits = [params for method, params in client.calls if method == "wait_for_ui_change"]
        self.assertTrue(waits, client.calls)
        self.assertLessEqual(waits[0].get("poll_ms"), 50)
        self.assertLess(elapsed, 0.5, elapsed)

    def test_waited_sibling_or_unknown_window_cannot_verify(self):
        for wid in (10, None):
            class Sibling(_PlanClient):
                def call(self, method, params=None, *args, **kwargs):
                    result = super().call(method, params, *args, **kwargs)
                    if method == "wait_for_ui_change":
                        result["windowId"] = wid
                    return result
            client = Sibling(delay_reads=100)
            payload = self._backend(client).act("Form", {
                "steps": [{"text": "Ada"}], "expect": "Ada", "speed": "fast",
            })
            self.assertFalse(payload.get("verified"), payload)
            self.assertFalse(payload.get("ok"), payload)
            waits = [params for method, params in client.calls if method == "wait_for_ui_change"]
            self.assertEqual(waits[0].get("windowId"), 9)

    def test_fast_mode_still_verifies(self):
        client = _PlanClient()
        client.after_text = BEFORE
        payload = self._backend(client).act("Form", {
            "steps": [{"text": "Ada"}],
            "expect": "Ada",
            "speed": "fast",
        })
        self.assertFalse(payload.get("ok"), payload)
        self.assertFalse(payload.get("verified"), payload)
        self.assertTrue(payload.get("dispatched"), payload)

    def test_timings_ms_are_compact_and_logged(self):
        client = _PlanClient()
        payload = self._backend(client).act("Form", {
            "label": "Save",
            "expect": "Ada",
        })
        self.assertNotIn("timings_ms", payload)
        log = Path(self.tmp.name) / "acu-act.jsonl"
        self.assertTrue(log.is_file(), log)
        row = json.loads(log.read_text().splitlines()[-1])
        self.assertEqual(row["event"], "act_timings")
        self.assertEqual(
            set(row["timings_ms"]),
            {"resolve", "dispatch", "settle", "verify", "delta", "total"},
        )
        self.assertGreater(row["timings_ms"]["verify"], 0)
        self.assertGreater(row["timings_ms"]["resolve"], 0)
        self.assertGreater(row["timings_ms"]["dispatch"], 0)
        self.assertGreater(row["timings_ms"]["delta"], 0)
        asked = self._backend(_PlanClient()).act("Form", {
            "label": "Save",
            "expect": "Ada",
            "timings": True,
        })
        self.assertIn("timings_ms", asked)
        source = (SCRIPTS / "compact_backend.py").read_text()
        self.assertIn("max(1, int(round(elapsed_verify)))", source)

    def test_batched_click_type_enter_is_one_plan(self):
        client = _PlanClient()
        payload = self._backend(client).act("Form", {
            "steps": [
                {"op": "click", "label": "Name"},
                {"text": "Ada"},
                {"key": "Return"},
            ],
            "expect": "Ada",
        })
        self.assertTrue(payload.get("ok"), payload)
        self.assertTrue(payload.get("verified"), payload)
        self.assertEqual(len(client.plans), 1)
        methods = [step["method"] for step in client.plans[0][1]]
        self.assertEqual(methods, ["click", "type_text", "press_key"])
        self.assertIn("Ada", payload.get("text") or "")

    def test_batch_plan_skips_per_step_settle(self):
        router = (SERVICE / "Sources" / "CUAService" / "MethodRouter.swift").read_text()
        self.assertIn('params["skip_settle"] = true', router)
        self.assertNotIn("skip_cursor", router)
        self.assertIn("try requireSafeTarget(", router)
        self.assertIn("let aimPoint = try await syncCursorToPoint(", router)
        self.assertIn("try await syncCursorToFocusedInput(", router)
        self.assertIn("try await syncCursorToWindow(", router)
        self.assertIn('reason": "plan-step"', router)

    def test_schema_accepts_speed_and_instructions_prefer_batching(self):
        act = next(tool for tool in compact_mcp.tool_schemas() if tool["name"] == "act")
        self.assertEqual(
            act["inputSchema"]["properties"]["speed"]["enum"],
            ["deliberate", "balanced", "fast"],
        )
        self.assertIn("timings_ms", act["outputSchema"]["properties"])
        self.assertIn("click field, type, Enter", compact_mcp.INSTRUCTIONS)
        refused = compact_mcp.handle_act({"app": "Form", "label": "Save", "speed": "turbo"})
        self.assertEqual(refused.get("error_type"), "invalid_argument")
        self.assertIs(refused.get("dispatched"), False)
        self.assertNotIn("type", act["inputSchema"]["properties"]["speed"])


class ScrollFallbackBudgetTests(unittest.TestCase):
    def test_accepted_wheel_no_effect_fails_closed_within_150ms_budget(self):
        facade = compact_backend._cli_facade()
        fallback_at = {}

        def wait(pid, window_id=None, timeout_s=0.15, *, baseline=None, max_elements=80):
            time.sleep(min(float(timeout_s), 0.15))

        def wheel(*_a, **_k):
            fallback_at["wheel"] = time.monotonic()
            return {"ok": True, "cursor_landing": {"landed": True}}

        def key(*_a, **_k):
            fallback_at["t"] = time.monotonic()
            return {"ok": True}

        patches = [
            mock.patch.object(facade, "cua_snapshot", return_value={"elements": [], "window_id": 20}),
            mock.patch.object(facade, "cua_scroll", side_effect=wheel),
            mock.patch.object(facade, "_visible_marker", return_value=("range", 0)),
            mock.patch.object(facade, "_wait_for_scroll_change", side_effect=wait),
            mock.patch.object(facade, "_ax_scroll", return_value={"ok": False, "dispatched": False, "error": "no AX scroll bar"}),
            mock.patch.object(facade, "_page_scroll_ax", return_value={"ok": False, "error": "unavailable"}),
            mock.patch.object(facade, "_frontmost_pid", return_value=10),
            mock.patch.object(facade, "press_key", side_effect=key),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        started = time.monotonic()
        result = facade.scroll(10, 20, "down", 1, by="page", element_index=3, visible_set=True)
        decided = fallback_at.get("t", time.monotonic()) - fallback_at.get("wheel", started)
        self.assertLessEqual(decided, 0.20, decided)
        self.assertFalse(result["ok"])
        self.assertNotIn("t", fallback_at)
        self.assertEqual(result.get("attempts", [{}])[0].get("path"), "native_ax_scroll")
        self.assertFalse(result["attempts"][0]["moved"])
        source = (SCRIPTS / "runtime_scroll.py").read_text()
        self.assertIn("SCROLL_EFFECT_BUDGET_S = 0.15", source)
        self.assertNotIn("deadline = time.monotonic() + 0.6", source)
        self.assertIn("wait_for_ui_change", source)


class ServicePlumbingTests(unittest.TestCase):
    def test_swift_accepts_speed_and_wait_for_ui_change(self):
        router = (SERVICE / "Sources" / "CUAService" / "MethodRouter.swift").read_text()
        tables = (SERVICE / "Sources" / "CUAService" / "PlanArgumentValidation.swift").read_text()
        settle = (SERVICE / "Sources" / "CUAService" / "SettleEngine.swift").read_text()
        self.assertIn('Field("speed"', tables)
        self.assertIn("wait_for_ui_change", router)
        self.assertIn("waitForChange", settle)
        self.assertIn("pollInterval", settle)
        self.assertIn("timeout: 0.6", router)
        self.assertIn("minQuiet: 0.08", router)
        self.assertNotIn("CursorOverlay.swift", router)
        self.assertIn('raiseForInput: Self.raisesTargetApp(for: "scroll")', router.split("private func handleScroll", 1)[1][:800])
        self.assertIn('method != "scroll"', router)


class ReverseAssertionTests(unittest.TestCase):
    """Each assertion names the live contract a revert would break."""

    def test_speed_default_is_not_fast(self):
        speed, _ = acu_speed.resolve_speed({})
        self.assertEqual(speed, "balanced")
        self.assertNotEqual(speed, "fast")

    def test_scroll_fallback_budget_is_not_600ms(self):
        source = (SCRIPTS / "runtime_scroll.py").read_text()
        self.assertIn("SCROLL_EFFECT_BUDGET_S = 0.15", source)
        self.assertNotIn("deadline = time.monotonic() + 0.6", source)

    def test_verify_poll_is_not_200ms(self):
        source = (SCRIPTS / "compact_backend.py").read_text()
        self.assertNotIn("min(0.2, remaining)", source)
        self.assertIn("poll_s", source)

    def test_batch_path_is_not_one_step_only(self):
        act = next(tool for tool in compact_mcp.tool_schemas() if tool["name"] == "act")
        self.assertEqual(act["inputSchema"]["properties"]["steps"]["maxItems"], 50)

    def test_success_payload_omits_timings_unless_asked(self):
        slim = compact_backend.slim_mcp_payload({
            "ok": True, "verified": True, "dispatched": True,
            "text": "Changes during action.",
            "timings_ms": {"total": 12, "verify": 3},
            "results": [{"ok": True}],
        })
        self.assertNotIn("timings_ms", slim)
        self.assertNotIn("dispatched", slim)
        self.assertNotIn("results", slim)
        self.assertNotIn("timings_ms", slim)


if __name__ == "__main__":
    unittest.main()
