#!/usr/bin/env python3
"""MCP act typing uses the CLI newline guard. No live apps."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

if __package__:
    from .plan_rpc_fixture import PlanRPCFixture
else:
    from plan_rpc_fixture import PlanRPCFixture

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import compact_mcp  # noqa: E402


def load(name, filename):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Client(PlanRPCFixture):
    def __init__(self, role, label):
        self.role = role
        self.label = label
        self.value = ""
        self.writes = []
        self.calls = []

    def get_app_state(self, app, **kwargs):
        self.calls.append("get_app_state")
        shown = self.value.replace("\n", " ")
        return {
            "app": app,
            "pid": 4242,
            "windowId": 77,
            "text": (
                f'[0] AXWindow "{app}"\n'
                f'  [1] {self.role} "{self.label}" value="{shown}"'
            ),
            "elements": [{
                "element_index": 1,
                "role": self.role,
                "label": self.label,
                "value": self.value,
                "focused": True,
            }],
        }

    def _write(self, method, text):
        self.writes.append((method, text))
        self.value += text
        return {"ok": True, "method": method}

    def type_text(self, app, text, after_new_document=False, window_id=None):
        return self._write("type_text", text)

    def set_value(self, app, element_index, value, window_id=None):
        assert element_index == 1
        return self._write("set_value", value)

    def click(self, app, **kwargs):
        self.calls.append("click")
        return {"ok": True, "method": "ax-press"}

    def press_key(self, app, key, window_id=None):
        self.calls.append("press_key")
        return {"ok": True, "method": "press_key"}


class NativeClient(Client):
    def execute_plan(self, app, steps, window_id=None):
        before = self.get_app_state(app)
        self.calls.append("execute_plan")
        results = []
        for step in steps:
            method, params = step["method"], dict(step["params"])
            if method == "type_text":
                results.append(self.type_text(app, **params, window_id=window_id))
            elif method == "set_value":
                params.pop("windowId", None)
                results.append(self.set_value(app, **params))
            elif method == "click":
                results.append(self.click(app, **params))
            elif method == "press_key":
                results.append(self.press_key(app, **params, window_id=window_id))
            else:
                results.append({"ok": True, "method": method})
        return {"ok": True, "before": before, "after": self.get_app_state(app), "results": results}


class McpNewlineGuardTests(unittest.TestCase):
    def setUp(self):
        activity = patch.object(compact_mcp, "_ACTIVITY", None)
        activity.start()
        self.addCleanup(activity.stop)

    def modes(self):
        return (("native", NativeClient), ("sequential", Client))

    def setup_client(self, cls, role="AXTextField", label="Search"):
        client = cls(role, label)

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                return fn(client)

        backend = patch.object(compact_mcp, "_BACKEND", Backend())
        backend.start()
        self.addCleanup(backend.stop)
        return client

    def call(self, arguments, app="Safari"):
        response = compact_mcp.handle_rpc({
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "act", "arguments": {"app": app, **arguments}},
        })
        result = response["result"]
        payload = result["structuredContent"]
        self.assertEqual(json.loads(result["content"][0]["text"]), payload)
        return result, payload

    def cli_refusal(self, text):
        cli = load("newline_cli", "runtime_accessibility.py")
        return cli.type_text(4242, 77, None, text)

    def assert_refused(self, result, payload, text):
        self.assertTrue(result["isError"], payload)
        self.assertIs(payload.get("ok"), False, payload)
        self.assertEqual(payload.get("error_code"), "newline_may_submit", payload)
        self.assertEqual(payload.get("error_type"), "newline_may_submit", payload)
        self.assertIs(payload.get("accepted"), False, payload)
        self.assertIs(payload.get("dispatched"), False, payload)
        expected = self.cli_refusal(text)
        self.assertEqual({key: payload.get(key) for key in expected}, expected)

    def test_single_line_field_newline_is_refused(self):
        for mode, cls in self.modes():
            for text, extra in (
                ("weather\n", {}),
                ("weather\r", {}),
                ("first\r\nsecond", {}),
                ("weather\n", {"allow_newline": False}),
            ):
                for batched in (False, True):
                    with self.subTest(mode=mode, text=text, extra=extra, batched=batched):
                        client = self.setup_client(cls)
                        step = {"op": "type_text", "text": text, **extra}
                        args = {"steps": [step]} if batched else dict(step)
                        args["expect"] = "weather"
                        result, payload = self.call(args)
                        self.assert_refused(result, payload, text)
                        self.assertEqual(client.writes, [])
                        self.assertEqual(client.calls, [])

    def test_refused_plan_has_no_earlier_side_effects(self):
        text = "send this\n"
        typing = {"op": "type_text", "text": text}
        plans = [
            [{"op": "click", "label": "Search"}, typing],
            [{"op": "open"}, typing],
            [{"op": "key", "key": "cmd+n"}, typing],
            [{"action": "focus", "text": text}],
        ]
        for mode, cls in self.modes():
            for plan in plans:
                if mode == "native" and plan[0].get("action") == "focus":
                    continue  # Native planning focuses without typing for this legacy shape.
                with self.subTest(mode=mode, plan=plan):
                    client = self.setup_client(cls)
                    with patch("compact_backend.subprocess.run") as run, patch("time.sleep"):
                        result, payload = self.call({
                            "steps": plan + ([{"action": "set_checked", "label": "Remember", "checked": True}]
                                             if mode == "sequential" else []),
                            "allow_unverified": True,
                        })
                    self.assert_refused(result, payload, text)
                    self.assertEqual(client.writes, [])
                    self.assertEqual(client.calls, [])
                    run.assert_not_called()

    def test_multiline_area_accepts_newlines_through_set_value(self):
        text = "First line\nSecond line\n"
        for mode, cls in self.modes():
            for step in (
                {"action": "set_value", "label": "Body", "value": text},
                {"action": "set_value", "element": 1, "value": text},
                {"op": "type_text", "element": 1, "text": text},
            ):
                with self.subTest(mode=mode, step=step):
                    client = self.setup_client(cls, "AXTextArea", "Body")
                    result, payload = self.call({**step, "expect": "First line"}, app="TextEdit")
                    self.assertFalse(result["isError"], payload)
                    self.assertTrue(payload["ok"], payload)
                    self.assertEqual(client.writes, [("set_value", text)])

    def test_explicit_allow_newline_dispatches_typing(self):
        text = "First line\nSecond line"
        for mode, cls in self.modes():
            for batched in (False, True):
                with self.subTest(mode=mode, batched=batched):
                    client = self.setup_client(cls, "AXTextArea", "Body")
                    step = {"op": "type_text", "text": text, "allow_newline": True}
                    args = {"steps": [step]} if batched else dict(step)
                    result, payload = self.call({**args, "expect": "First line"}, app="TextEdit")
                    self.assertFalse(result["isError"], payload)
                    self.assertTrue(payload["ok"], payload)
                    self.assertEqual(client.writes, [("type_text", text)])

        listed = compact_mcp.handle_rpc({
            "jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {},
        })
        act = next(t for t in listed["result"]["tools"] if t["name"] == "act")
        props = act["inputSchema"]["properties"]
        self.assertIn("allow_newline", props)
        self.assertEqual(props["allow_newline"]["type"], "boolean")
        self.assertEqual(
            props["steps"]["items"]["properties"].get("allow_newline"),
            props["allow_newline"],
        )

    def test_opt_in_does_not_apply_to_other_steps(self):
        for mode, cls in self.modes():
            with self.subTest(mode=mode):
                client = self.setup_client(cls)
                result, payload = self.call({
                    "steps": [
                        {"op": "type_text", "text": "first\n", "allow_newline": True},
                        {"op": "type_text", "text": "second\n"},
                    ],
                    "expect": "second",
                })
                self.assert_refused(result, payload, "second\n")
                self.assertEqual(client.writes, [])

    def test_text_without_newline_is_unaffected(self):
        for mode, cls in self.modes():
            for text in ("hello world", "नमस्ते 🌷", r"literal \n"):
                with self.subTest(mode=mode, text=text):
                    client = self.setup_client(cls)
                    result, payload = self.call({
                        "op": "type_text", "text": text, "expect": text,
                    })
                    self.assertFalse(result["isError"], payload)
                    self.assertTrue(payload["ok"], payload)
                    self.assertEqual(client.writes, [("type_text", text)])


    def test_plan_newline_refusal_names_one_based_failed_step(self):
        class B(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, **kw):
                raise AssertionError("newline refusal must not dispatch")

        for steps, expected in (
            ([{"text": "first"}, {"text": "a\nb"}], 2),
            ([{"text": "a\nb"}], 1),
            ([{"key": "cmd+n"}, {"text": "first"}, {"text": "a\nb"}], 3),
        ):
            with self.subTest(steps=steps):
                out = B().act("TextEdit", {"steps": steps, "expect": "first"})
                self.assertEqual(out.get("error_type"), "newline_may_submit", out)
                self.assertIs(out.get("dispatched"), False, out)
                self.assertEqual(out["failure"]["failed_step"], expected, out)

if __name__ == "__main__":
    unittest.main()
