#!/usr/bin/env python3
"""MCP act surfaces execute_plan user_takeover and resumes from resume_from. No live apps."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("compact_mcp", ROOT / "scripts" / "compact_mcp.py")
compact_mcp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compact_mcp)

STEPS = [{"key": "a"}, {"key": "b"}, {"key": "c"}, {"key": "d"}]


def backend(plan_reply, calls):
    class Backend(compact_mcp.CUABackend):
        def __init__(self):
            pass

        def _rpc(self, fn, *, retry=True):
            class Client:
                def get_app_state(self, app, **kwargs):
                    return {"windowId": 7, "text": '[0] AXWindow "Doc"'}

                def execute_plan(self, app, steps, **kwargs):
                    calls.append({"steps": len(steps), **kwargs})
                    return plan_reply(kwargs)

            return fn(Client())

    return Backend()


class UserTakeoverMcpTests(unittest.TestCase):
    def test_takeover_result_is_typed_and_not_rewritten(self):
        calls = []
        reply = {
            "ok": False, "error_type": "user_takeover", "completed_steps": 2,
            "stopped_step": 2, "resume_from": 2,
            "before": {"text": "x"}, "after": {"text": "x"},
            "results": [{"ok": True}, {"ok": True}],
        }
        out = backend(lambda k: reply, calls).act("TextEdit", {"steps": STEPS, "expect": "z"})
        self.assertIs(out["ok"], False)
        self.assertEqual(out["error_type"], "user_takeover")
        self.assertEqual(out["completed_steps"], 2)
        self.assertEqual(out["stopped_step"], 2)
        self.assertEqual(out["resume_from"], 2)
        self.assertIn("resume_from=2", out["hint"])
        self.assertNotIn("resume_from", calls[0])

    def test_resume_from_is_forwarded_to_execute_plan(self):
        calls = []
        reply = {"ok": True, "before": {"text": "x"}, "after": {"text": "x z"},
                 "results": [{"ok": True}, {"ok": True}], "resumed_from": 2}
        out = backend(lambda k: reply, calls).act(
            "TextEdit", {"steps": STEPS, "expect": "z", "resume_from": 2, "allow_unverified": True})
        self.assertEqual(calls[0].get("resume_from"), 2)
        self.assertIs(out["dispatched"], True, out)
        self.assertNotEqual(out.get("error_type"), "user_takeover")

    def test_invalid_resume_from_is_refused_before_dispatch(self):
        calls = []
        out = backend(lambda k: {}, calls).act(
            "TextEdit", {"steps": STEPS, "expect": "z", "resume_from": 9})
        self.assertEqual(out["error_type"], "invalid_resume_from")
        self.assertEqual(calls, [])

    def test_schema_advertises_resume_from(self):
        act = next(t for t in compact_mcp.tool_schemas() if t["name"] == "act")
        self.assertIn("resume_from", act["inputSchema"]["properties"])



SEQ_STEPS = [
    {"op": "focus"},
    {"wait": 0},
    {"action": "set_checked", "label": "Bacon", "checked": False},
    {"action": "set_value", "label": "City", "value": "Pune"},
]


def seq_backend(takeover_before_check, log):
    """Sequential MCP plan (set_checked forces per-step dispatch). The fake
    service reports user_takeover on the Nth takeover_probe check."""
    checks = {"n": 0}

    class Backend(compact_mcp.CUABackend):
        def __init__(self):
            pass

        def _rpc(self, fn, *, retry=True):
            class Client:
                def __init__(self):
                    self.snaps = [
                        {"text": "", "elements": []},
                        {"text": "", "elements": [
                            {"element_index": 1, "role": "AXCheckBox", "label": "Bacon", "value": 0},
                            {"element_index": 9, "role": "AXTextField", "label": "City", "value": ""},
                        ]},
                        {"text": "", "elements": [
                            {"element_index": 4, "role": "AXTextField", "label": "City", "value": ""},
                        ]},
                        {"text": '[4] AXTextField value="Pune"', "elements": [
                            {"element_index": 4, "role": "AXTextField", "label": "City", "value": "Pune"},
                        ]},
                    ]

                def get_app_state(self, app, **kwargs):
                    if kwargs.get("raiseForInput"):
                        return {"app": app, "text": "front", "windowId": 44, "elements": []}
                    snap = self.snaps.pop(0) if self.snaps else {"text": "", "elements": []}
                    return {"app": app, "windowId": 44, **snap}

                def execute_plan(self, app, steps, **kwargs):
                    raise AssertionError("sequential plan must not execute_plan")

                def click(self, app, **kwargs):
                    log.append("click")
                    return {"ok": True, "method": "ax-press"}

                def set_value(self, app, element, value, window_id=None):
                    log.append(f"set_value:{element}")
                    return {"ok": True, "method": "ax-set-value"}

                def call(self, method, params=None, **kwargs):
                    log.append(f"{method}:{params.get('op')}")
                    if params.get("op") == "check":
                        checks["n"] += 1
                        return {"ok": True, "user_takeover": checks["n"] == takeover_before_check}
                    return {"ok": True}

            return fn(Client())

    return Backend()


class SequentialTakeoverTests(unittest.TestCase):
    def test_sequential_plan_pauses_before_step_k(self):
        log = []
        # Checks run before steps 1, 2, 3: the 2nd check (before step 2) reports takeover.
        out = seq_backend(2, log).act("App", {
            "steps": SEQ_STEPS,
            "expect": [{"value": {"label": "City", "equals": "Pune"}}],
        })
        self.assertEqual(out.get("error_type"), "user_takeover", out)
        self.assertEqual(out.get("completed_steps"), 2)
        self.assertEqual(out.get("stopped_step"), 2)
        self.assertIn("resume_from=2", out.get("hint", ""))
        self.assertNotIn("set_value:1", log)
        self.assertNotIn("set_value:4", log)

    def test_sequential_resume_skips_completed_steps_and_first_check(self):
        log = []
        out = seq_backend(None, log).act("App", {
            "steps": SEQ_STEPS,
            "resume_from": 2,
            "expect": [{"value": {"label": "City", "equals": "Pune"}}],
        })
        self.assertNotEqual(out.get("error_type"), "user_takeover", out)
        self.assertIn("set_value:4", log)
        # No check before the first resumed step (step 2); one check before step 3.
        self.assertEqual(log.count("takeover_probe:check"), 1, log)


class FakeGuard:
    """Mirrors UserTakeoverGuard: baseline = mark time; takeover when the newest
    input is younger than the time since the baseline (slack 0.05)."""

    def __init__(self):
        self.now = 1000.0
        self.last_input = 0.0
        self.baseline = None

    def advance(self, dt):
        self.now += dt

    def input_now(self):
        self.last_input = self.now

    def mark(self):
        self.baseline = self.now

    def check(self):
        if self.baseline is None:
            return False
        elapsed = self.now - self.baseline
        if elapsed <= 0.05:
            return False
        return (self.now - self.last_input) + 0.05 < elapsed


def wait_backend(guard, log):
    """Sequential MCP plan (set_checked forces per-step dispatch); takeover_probe
    drives a faithful fake of the service guard."""

    class Backend(compact_mcp.CUABackend):
        def __init__(self):
            pass

        def _rpc(self, fn, *, retry=True):
            class Client:
                def __init__(self):
                    self.snaps = [
                        {"text": "", "elements": []},
                        {"text": "", "elements": [
                            {"element_index": 1, "role": "AXCheckBox", "label": "Bacon", "value": 0},
                        ]},
                        {"text": "", "elements": [
                            {"element_index": 4, "role": "AXTextField", "label": "City", "value": ""},
                        ]},
                        {"text": '[4] AXTextField value="Pune"', "elements": [
                            {"element_index": 4, "role": "AXTextField", "label": "City", "value": "Pune"},
                        ]},
                    ]

                def get_app_state(self, app, **kwargs):
                    if kwargs.get("raiseForInput"):
                        return {"app": app, "text": "front", "windowId": 44, "elements": []}
                    snap = self.snaps.pop(0) if self.snaps else {"text": '[4] AXTextField value="Pune"', "elements": []}
                    return {"app": app, "windowId": 44, **snap}

                def execute_plan(self, app, steps, **kwargs):
                    raise AssertionError("sequential plan must not execute_plan")

                def click(self, app, **kwargs):
                    log.append("click")
                    guard.advance(0.3)
                    return {"ok": True, "method": "ax-press"}

                def set_value(self, app, element, value, window_id=None):
                    log.append(f"set_value:{element}")
                    guard.advance(0.3)
                    return {"ok": True, "method": "ax-set-value"}

                def call(self, method, params=None, **kwargs):
                    op = (params or {}).get("op")
                    log.append(f"{method}:{op}")
                    if method == "takeover_probe" and op == "mark":
                        guard.mark()
                    if method == "takeover_probe" and op == "check":
                        return {"ok": True, "user_takeover": guard.check()}
                    return {"ok": True}

            return fn(Client())

    return Backend()


class WaitStepTakeoverTests(unittest.TestCase):
    # focus, wait 1.5s, set_checked Bacon, set_value City (set_checked => sequential).
    STEPS = [SEQ_STEPS[0], {"wait": 1.5}, SEQ_STEPS[2], SEQ_STEPS[3]]

    def _act(self, during_wait, **extra):
        import sys
        guard = FakeGuard()
        log = []
        backend = wait_backend(guard, log)
        holder = next(m for m in list(sys.modules.values())
                      if str(getattr(m, "__file__", "") or "").endswith("compact_backend.py"))
        orig = holder.time.sleep

        def fake_sleep(sec):
            guard.advance(sec / 2)
            if during_wait:
                guard.input_now()
            guard.advance(sec / 2)

        holder.time.sleep = fake_sleep
        try:
            out = backend.act("App", {"steps": self.STEPS, "allow_unverified": True, **extra})
        finally:
            holder.time.sleep = orig
        return out, log

    def test_input_during_wait_pauses_before_next_step(self):
        out, log = self._act(True)
        self.assertEqual(out.get("error_type"), "user_takeover", (out, log))
        self.assertEqual(out.get("stopped_step"), 2, out)
        self.assertEqual(out.get("resume_from"), 2, out)
        self.assertFalse(any(x.startswith("set_value") for x in log), log)

    def test_quiet_wait_runs_all_steps(self):
        out, log = self._act(False)
        self.assertNotEqual(out.get("error_type"), "user_takeover", (out, log))


if __name__ == "__main__":
    unittest.main()
