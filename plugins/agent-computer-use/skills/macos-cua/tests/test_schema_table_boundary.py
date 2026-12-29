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


def run_sequential(preflight, *, opening=False):
    """Run a sequential plan whose preflight reply is `preflight`; return (result, dispatched log)."""
    log = []

    class Backend(compact_mcp.CUABackend):
        def __init__(self):
            pass

        def _show_app_window(self, app):
            log.append("open")
            return {"ok": True}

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

    steps = [dict(s) for s in SEQ_STEPS]
    if opening:
        steps.insert(0, {"op": "open"})
    out = Backend().act("App", {"steps": steps, "allow_unverified": True})
    return out, log


def dispatched(log):
    return [x for x in log if x != "preflight"]


class PreflightFailsClosed(unittest.TestCase):
    def test_cli_rejects_ambiguous_and_invalid_plans_before_focus(self):
        from compact_backend import _cli_facade
        cli = _cli_facade()
        for plan in ('{"steps":[],"actions":[]}', '{"actions":[],"resume_from":1}',
                     '{"actions":[null]}', '{"app":"Other","steps":[{"method":"wait"}]}'):
            client = mock.Mock()
            client.call.return_value = {"ok": False, "dispatched": False, "error_type": "invalid_argument"}
            with self.subTest(plan=plan), mock.patch("sys.argv", ["macos-cua", "run", "Finder", plan]), \
                 mock.patch.object(cli, "_cuaservice_client", return_value=client), \
                 mock.patch.object(cli, "_acquire_visual_focus", side_effect=AssertionError("focus acquired")), \
                 mock.patch.object(cli, "_emit_json") as emit:
                cli._main()
                self.assertIs(emit.call_args.args[0]["dispatched"], False)

    def test_staged_socket_and_identity_are_required(self):
        if __package__:
            from . import integration_execute_plan_entry_points as entry
        else:
            import integration_execute_plan_entry_points as entry
        with mock.patch.object(entry, "raw_rpc", return_value={"result": {"version": "2378"}}) as rpc:
            for sock in ("", str(Path.home() / ".cache/macos-cua/cua-service.sock")):
                with mock.patch.object(entry, "SOCK", sock), self.assertRaises(RuntimeError):
                    entry.verify_stage()
            rpc.assert_not_called()
            with mock.patch.object(entry, "SOCK", "/tmp/staged-test.sock"), self.assertRaises(RuntimeError):
                entry.verify_stage()

    def test_plan_fixture_imports_in_both_discovery_modes(self):
        import subprocess
        import sys
        names = [p.stem for p in (ROOT / "tests").glob("test_*.py")
                 if "import PlanRPCFixture" in p.read_text() and p.name != Path(__file__).name]
        for prefix, cwd in (("tests.", ROOT), ("", ROOT / "tests")):
            proc = subprocess.run([sys.executable, "-c", "import " + ", ".join(prefix + n for n in names)],
                                  cwd=cwd, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)

    def assert_refused(self, preflight):
        out, log = run_sequential(preflight)
        self.assertIn("preflight", log)
        self.assertEqual(dispatched(log), [], (out, log))
        self.assertIs(out.get("dispatched"), False, out)
        self.assertIs(out.get("ok"), False, out)
        self.assertEqual(out.get("error_type"), "preflight_failed", out)

    def test_cli_validates_before_resolving_or_launching_app(self):
        from compact_backend import _cli_facade
        cli = _cli_facade()
        client = mock.Mock()
        client.call.side_effect = TimeoutError("timed out")
        with mock.patch("sys.argv", ["macos-cua", "run", "Finder", '{"steps":[{"method":"wait"}]}']), \
             mock.patch.object(cli, "_cuaservice_client", return_value=client), \
             mock.patch.object(cli, "_acquire_visual_focus", side_effect=AssertionError("focus acquired")), \
             mock.patch.object(cli, "_emit_json") as emit:
            cli._main()
        self.assertTrue(client.call.call_args.args[1]["validate_only"])
        self.assertIs(emit.call_args.args[0]["dispatched"], False)
        client.close.assert_called_once()

    def test_timeout_refuses_without_dispatch(self):
        def boom():
            raise TimeoutError("timed out")
        self.assert_refused(boom)

    def test_timeout_before_open_does_not_launch(self):
        def timeout():
            raise TimeoutError("timed out")
        out, log = run_sequential(timeout, opening=True)
        self.assertEqual(log, ["preflight"])
        self.assertIs(out.get("dispatched"), False)

    def test_error_refuses_without_dispatch(self):
        def boom():
            raise RuntimeError("socket closed")
        self.assert_refused(boom)

    def test_reply_without_validated_refuses(self):
        self.assert_refused(lambda: {"ok": True})

    def test_contradictory_or_incomplete_verdict_refuses(self):
        for change in ({"ok": False}, {"dispatched": True}, {"error": "timeout"},
                       {"error_type": "timeout"}, {"ok": 1}, {"dispatched": 0}):
            with self.subTest(change=change):
                self.assert_refused(lambda: dict({"ok": True, "validated": True, "dispatched": False}, **change))
        self.assert_refused(lambda: {"validated": True})

    def test_validated_reply_lets_plan_run(self):
        out, log = run_sequential(lambda: {"ok": True, "validated": True, "dispatched": False})
        self.assertIn("preflight", log)
        self.assertNotEqual(out.get("error_type"), "preflight_failed", out)


class McpNoCoercion(unittest.TestCase):
    def test_non_string_app_refused_for_act_and_state(self):
        for bad in (None, "", "   ", 5, True, 1.5, ["TextEdit"], {"a": 1}):
            with self.subTest(app=bad):
                with mock.patch.object(compact_mcp, "_backend", side_effect=AssertionError("backend reached")):
                    out = compact_mcp.handle_act({"app": bad, "steps": [{"wait": 0.01}]})
                    self.assertEqual(out.get("error_type"), "invalid_argument", out)
                    self.assertIs(out.get("dispatched"), False, out)
                    st = compact_mcp._state_payload({"app": bad})
                    self.assertEqual(st.get("error_type"), "invalid_argument", st)

    def test_malformed_fields_never_reach_backend(self):
        with mock.patch.object(compact_mcp, "_backend", side_effect=AssertionError("backend reached")):
            for key, value in (("max", True), ("max", "5"), ("max", 201), ("diff", 1),
                               ("screenshot", "yes"), ("query", 2), ("bogus", True)):
                with self.subTest(state=key):
                    out = compact_mcp._state_payload({"app": "Finder", key: value})
                    self.assertEqual(out.get("error_type"), "invalid_argument")
            schema = next(t["inputSchema"] for t in compact_mcp.tool_schemas() if t["name"] == "act")
            for field in schema["properties"]["steps"]["items"]["properties"]:
                with self.subTest(field=field):
                    out = compact_mcp.handle_act({"app": "Finder", "steps": [{"op": "open"}, {field: []}]})
                    self.assertIs(out.get("dispatched"), False)
            for steps in ([], "x", [None], [{"wait": 0}] * 51, [{"wait": 0}, {"x": 1}]):
                with self.subTest(steps=steps):
                    out = compact_mcp.handle_act({"app": "Finder", "steps": steps})
                    self.assertEqual(out.get("error_type"), "invalid_argument")

    def test_incomplete_local_steps_cannot_follow_launch(self):
        for step in ({"action": "set_checked", "label": "Option"},
                     {"action": "set_checked", "checked": True},
                     {"action": "set_value", "label": "Name"}):
            with self.subTest(step=step), mock.patch.object(compact_mcp, "_backend") as backend:
                result = compact_mcp.handle_act({"app": "Finder", "steps": [{"op": "open"}, step]})
                backend.assert_not_called()
                self.assertEqual(result["error_type"], "invalid_argument")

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
