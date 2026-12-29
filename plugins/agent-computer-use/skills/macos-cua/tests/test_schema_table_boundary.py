#!/usr/bin/env python3
"""Schema-table boundary: MCP does not coerce app, unknown act fields are refused,
and the sequential validate_only preflight fails closed. No live apps."""
from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("compact_mcp", ROOT / "scripts" / "compact_mcp.py")
compact_mcp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compact_mcp)

SEQ_STEPS = [{"action": "set_checked", "label": "Bacon", "checked": False},
             {"action": "set_value", "label": "City", "value": "Pune"}]


def run_sequential(preflight):
    """Run a sequential plan whose preflight reply is `preflight`; return (result, dispatched log)."""
    log = []

    class Backend(compact_mcp.CUABackend):
        def __init__(self):
            pass

        def _rpc(self, fn, *, retry=True):
            class Client:
                def get_app_state(self, app, **kwargs):
                    return {"app": app, "windowId": 44, "text": "", "elements": []}

                def execute_plan(self, app, steps, **kwargs):
                    raise AssertionError("sequential plan must not execute_plan")

                def set_value(self, app, element, value, window_id=None):
                    log.append(f"set_value:{element}")
                    return {"ok": True, "method": "ax-set-value"}

                def click(self, app, **kwargs):
                    log.append("click")
                    return {"ok": True, "method": "ax-press"}

                def call(self, method, params=None, **kwargs):
                    if method == "execute_plan" and (params or {}).get("validate_only"):
                        log.append("preflight")
                        return preflight()
                    return {"ok": True, "user_takeover": False}

            return fn(Client())

    out = Backend().act("App", {"steps": [dict(s) for s in SEQ_STEPS], "allow_unverified": True})
    return out, log


def dispatched(log):
    return [x for x in log if x != "preflight"]


class PreflightFailsClosed(unittest.TestCase):
    def assert_refused(self, preflight):
        out, log = run_sequential(preflight)
        self.assertIn("preflight", log)
        self.assertEqual(dispatched(log), [], (out, log))
        self.assertIs(out.get("dispatched"), False, out)
        self.assertIs(out.get("ok"), False, out)
        self.assertEqual(out.get("error_type"), "preflight_failed", out)

    def test_timeout_refuses_without_dispatch(self):
        def boom():
            raise TimeoutError("timed out")
        self.assert_refused(boom)

    def test_error_refuses_without_dispatch(self):
        def boom():
            raise RuntimeError("socket closed")
        self.assert_refused(boom)

    def test_reply_without_validated_refuses(self):
        self.assert_refused(lambda: {"ok": True})

    def test_validated_reply_lets_plan_run(self):
        out, log = run_sequential(lambda: {"ok": True, "validated": True, "dispatched": False})
        self.assertIn("preflight", log)
        self.assertNotEqual(out.get("error_type"), "preflight_failed", out)


class McpNoCoercion(unittest.TestCase):
    def test_non_string_app_refused_for_act_and_state(self):
        for bad in (5, True, 1.5, ["TextEdit"], {"a": 1}):
            with self.subTest(app=bad):
                with mock.patch.object(compact_mcp, "_backend", side_effect=AssertionError("backend reached")):
                    out = compact_mcp.handle_act({"app": bad, "steps": [{"wait": 0.01}]})
                    self.assertEqual(out.get("error_type"), "invalid_argument", out)
                    self.assertIs(out.get("dispatched"), False, out)
                    st = compact_mcp._state_payload({"app": bad})
                    self.assertEqual(st.get("error_type"), "invalid_argument", st)

    def test_unknown_fields_refused(self):
        cases = [
            {"app": "TextEdit", "steps": [{"wait": 0.01}], "no_such_field": 1},
            {"app": "TextEdit", "steps": [{"wait": 0.01, "no_such_field": 1}]},
        ]
        for args in cases:
            with self.subTest(args=args):
                with mock.patch.object(compact_mcp, "_backend", side_effect=AssertionError("backend reached")):
                    out = compact_mcp.handle_act(args)
                self.assertEqual(out.get("error_type"), "invalid_argument", out)
                self.assertIs(out.get("dispatched"), False, out)


if __name__ == "__main__":
    unittest.main()
