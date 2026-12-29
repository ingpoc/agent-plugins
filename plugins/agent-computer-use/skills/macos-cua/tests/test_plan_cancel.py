"""Mid-plan cancel stops further step dispatch and reports what ran."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("compact_mcp", ROOT / "scripts" / "compact_mcp.py")
compact_mcp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compact_mcp)

STEPS = [{"key": "a"}, {"key": "b"}, {"key": "c"}]


class PlanCancelTests(unittest.TestCase):
    def test_native_plan_cancel_reports_completed_steps_and_stops(self):
        dispatched = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def cancel_action(self, op="status"):
                        return {"ok": True, "cancelled": False}

                    def get_app_state(self, app, **kwargs):
                        return {"windowId": 7, "text": '[0] AXWindow "Doc"'}

                    def execute_plan(self, app, steps, **kwargs):
                        dispatched.append(len(steps))
                        return {
                            "ok": False, "cancelled": True, "error_type": "cancelled",
                            "completed_steps": 1, "stopped_step": 1, "dispatched": True,
                            "results": [{"ok": True, "method": "press_key"}],
                            "before": {"text": "x"}, "after": {"text": "x"},
                        }

                return fn(Client())

        out = Backend().act("TextEdit", {"steps": STEPS, "expect": "z"})
        self.assertIs(out["ok"], False)
        self.assertEqual(out["error_type"], "cancelled")
        self.assertEqual(out["completed_steps"], 1)
        self.assertEqual(dispatched, [3])
        self.assertEqual(len(out["results"]), 1)

    def test_sequential_plan_does_not_dispatch_after_cancel(self):
        log = []
        cancelled = {"on": False}
        clicks = {"n": 0}

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def get_app_state(self, app, **kwargs):
                        return {"app": app, "windowId": 44, "text": "", "elements": [
                            {"element_index": 1, "role": "AXCheckBox", "label": "Bacon",
                             "value": 1 if clicks["n"] else 0},
                        ]}

                    def execute_plan(self, app, steps, **kwargs):
                        raise AssertionError("sequential plan must not execute_plan")

                    def click(self, app, **kwargs):
                        log.append("click")
                        clicks["n"] += 1
                        cancelled["on"] = True
                        return {"ok": True, "method": "ax-press"}

                    def call(self, method, params=None, **kwargs):
                        if method == "execute_plan" and (params or {}).get("validate_only"):
                            return {"ok": True, "validated": True, "dispatched": False}
                        if method == "cancel_action":
                            return {"ok": True, "cancelled": cancelled["on"]}
                        if method == "takeover_probe":
                            return {"ok": True, "user_takeover": False}
                        return {"ok": True}

                return fn(Client())

        out = Backend().act("App", {
            "steps": [
                {"action": "set_checked", "label": "Bacon", "checked": True},
                {"label": "Save"},
            ],
            "expect": "Bacon",
        })
        self.assertEqual(out["error_type"], "cancelled")
        self.assertEqual(log, ["click"])
        self.assertEqual(out["completed_steps"], 1)


if __name__ == "__main__":
    unittest.main()
