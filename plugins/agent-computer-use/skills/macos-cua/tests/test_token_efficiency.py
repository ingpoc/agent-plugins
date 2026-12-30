#!/usr/bin/env python3
"""Token-budget and reverse-assertion tests for ACU MCP efficiency. No live apps."""

from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


compact_mcp = _load("compact_mcp")
compact_backend = _load("compact_backend")
state_delta = _load("state_delta")
fail_feedback = _load("fail_feedback")


def token_count(text: str) -> int:
    try:
        import tiktoken
        return len(tiktoken.get_encoding("o200k_base").encode(text))
    except Exception:
        return (len(text.encode("utf-8")) + 3) // 4


def compact(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True)


SUCCESS = {
    "ok": True,
    "verified": True,
    "dispatched": True,
    "text": "Δ\n~ [7] AXStaticText value=\"56\"",
    "results": [{"ok": True, "method": "ax-press", "dispatched": True}],
    "timings_ms": {"resolve": 12, "dispatch": 140, "settle": 0, "verify": 8, "delta": 2, "total": 162},
}

LIVE_SUCCESS = {
    "ok": True,
    "verified": True,
    "dispatched": True,
    "text": (
        "Δ\n~ [12] AXTextArea: text changed; new[0:24]; length 18 -> 24; "
        "excerpt=\"The quick brown fox ju\""
    ),
    "results": [{"ok": True, "dispatched": True, "method": "ax-press"}],
}

LIVE_FAILURE = {
    "ok": False,
    "verified": False,
    "dispatched": True,
    "error_type": "no_visual_change",
    "text": "reason: no_visual_change\nhint: Dispatched but the target region looks unchanged",
    "visual": {"changed": False, "changed_ratio": 0.0, "compared": {"w": 1440, "h": 900}},
    "failure": {
        "completed_steps": 1,
        "expected_target": {"op": "click", "label": "Save", "app": "TextEdit", "expect": {"visual_change": True}},
    },
}

FAILURE = fail_feedback.apply_failure_feedback(
    {
        "ok": False,
        "verified": False,
        "dispatched": False,
        "error": "Label not found: Save",
        "results": [{"ok": False, "error": "Label not found: Save", "method": "ax-press"}],
    },
    arguments={"app": "TextEdit", "steps": [{"op": "click", "label": "Save"}]},
    before_text='Window: "Doc"\n  [1] AXButton "Save draft"\n  [2] AXButton "Cancel"',
    after_text='Window: "Doc"\n  [1] AXButton "Save draft"\n  [2] AXButton "Cancel"',
)

_CONTEXT = '  [9] AXStaticText value="' + ("x" * 300) + '"'
MULTILINE_BEFORE = (
    'Window: "Doc"\n'
    + _CONTEXT + "\n"
    '  [0] AXTextField "Title" value="Notes"\n'
    '  [1] AXTextArea value="alpha\nbeta"'
)
MULTILINE_AFTER = (
    'Window: "Doc"\n'
    + _CONTEXT + "\n"
    '  [0] AXTextField "Title" value="Notes"\n'
    '  [8] AXTextArea value="alpha\ngamma"'
)


class TokenBudgetTests(unittest.TestCase):
    def test_tools_list_and_act_schemas_stay_within_budget(self):
        tools = compact_mcp.tool_schemas()
        listed = compact({"tools": tools})
        act = next(tool for tool in tools if tool["name"] == "act")
        self.assertLessEqual(token_count(listed), 1900, token_count(listed))
        self.assertLessEqual(token_count(compact(act["inputSchema"])), 950)
        self.assertNotIn("type", act["inputSchema"]["properties"]["speed"])
        self.assertLessEqual(token_count(compact(act["outputSchema"])), 220)
        self.assertLessEqual(token_count(compact(act)), 1300)

    def test_recorded_success_failure_and_multiline_delta_stay_within_budget(self):
        success = compact_backend.slim_mcp_payload(LIVE_SUCCESS)
        failure = compact_backend.slim_mcp_payload(LIVE_FAILURE)
        delta = state_delta.action_state_text(MULTILINE_BEFORE, MULTILINE_AFTER)
        self.assertLessEqual(token_count(compact(success)), 70, compact(success))
        self.assertNotIn("timings_ms", success)
        self.assertLessEqual(token_count(compact(failure)), 180, compact(failure))
        self.assertTrue(delta.startswith("Δ"), delta)
        self.assertNotIn("IDs shown are current", compact(success))
        self.assertNotIn("results", success)
        self.assertNotIn("dispatched", success)
        self.assertNotIn("compared", compact(failure))
        self.assertNotIn("expected_target", compact(failure))
        self.assertLessEqual(token_count(delta), 150, delta)
        self.assertLess(len(delta), 400)
        scroll = state_delta.scroll_delta_text("down", ("range", 1, 40), ("range", 41, 80))
        self.assertLessEqual(token_count(scroll), 80, scroll)
        self.assertIn("visible characters 41-80", scroll)


class EfficiencyFixTests(unittest.TestCase):
    def tearDown(self):
        compact_mcp._CLIENT["name"] = ""

    def test_multiline_delta_parser_does_not_fall_back_to_full_tree(self):
        result = state_delta.action_state_text(MULTILINE_BEFORE, MULTILINE_AFTER)
        self.assertTrue(result.startswith("Δ"), result)
        self.assertNotEqual(result, MULTILINE_AFTER)
        self.assertLess(len(result), 400)

    def test_success_payload_drops_nulls_and_cursor_landing(self):
        before = 'Window: "Calc"\n  [1] AXStaticText value="0" {1,2 3x4}'
        after = 'Window: "Calc"\n  [1] AXStaticText value="7" {1,2 3x4}'

        class Backend(compact_backend.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def execute_plan(self, app, steps):
                        return {
                            "before": {"text": before},
                            "after": {"text": after},
                            "results": [{
                                "ok": True,
                                "method": "ax-press",
                                "cursor_landing": {"render": "snap", "wait_ms": 12},
                                "pid": 99,
                                "engine": "CUAService",
                                "app": "Calculator",
                            }],
                        }
                return fn(Client())

        payload = Backend().act("Calc", {"label": "7", "expect": "7"})
        encoded = compact(payload)
        self.assertTrue(payload["ok"], payload)
        self.assertNotIn("null", encoded)
        self.assertNotIn("cursor_landing", encoded)
        self.assertNotIn("{1,2 3x4}", payload["text"])
        self.assertNotIn("results", payload)
        self.assertNotIn("dispatched", payload)

    def test_failure_text_does_not_repeat_structured_failure(self):
        self.assertEqual(
            FAILURE["text"],
            "reason: target_missing\nhint: " + fail_feedback._REASON_HINTS[fail_feedback.TARGET_MISSING],
        )
        self.assertEqual(FAILURE["failure"]["target"]["label"], "Save")
        self.assertTrue(FAILURE["failure"].get("candidates"))
        self.assertNotIn("nearby:", FAILURE["text"])
        self.assertNotIn("tried:", FAILURE["text"])

    def test_default_state_omits_geometry_and_geometry_true_restores_it(self):
        tree = 'Window: "Calc"\n  [1] AXButton "7" [pressable] {10,20 30x40}'

        class Backend(compact_backend.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def get_app_state(self, app, **kwargs):
                        return {"app": app, "text": tree, "elementCount": 2, "pid": 7}
                return fn(Client())

        plain = Backend().state("Calc")
        framed = Backend().state("Calc", geometry=True)
        self.assertNotIn("{10,20 30x40}", plain["text"])
        self.assertIn("{10,20 30x40}", framed["text"])
        self.assertNotIn("screenshot", plain)

    def test_codex_and_grok_get_summary_text_cursor_keeps_full_json(self):
        payload = {"ok": True, "verified": True, "text": "delta", "error_type": None}
        original = compact_mcp.HANDLERS["act"]
        compact_mcp.HANDLERS["act"] = lambda _args: dict(payload)
        try:
            compact_mcp._CLIENT["name"] = "cursor-vscode"
            cursor = compact_mcp.call_tool("act", {"app": "Calc"}, modern=False)
            compact_mcp._CLIENT["name"] = "codex-mcp-client"
            codex = compact_mcp.call_tool("act", {"app": "Calc"}, modern=False)
            compact_mcp._CLIENT["name"] = "grok-shell"
            grok = compact_mcp.call_tool("act", {"app": "Calc"}, modern=False)
            compact_mcp._CLIENT["name"] = "claude-code"
            claude = compact_mcp.call_tool("act", {"app": "Calc"}, modern=False)
        finally:
            compact_mcp.HANDLERS["act"] = original
        self.assertEqual(json.loads(cursor["content"][0]["text"])["text"], "delta")
        for result in (codex, grok, claude):
            text = result["content"][0]["text"]
            self.assertIn("ok=true", text)
            self.assertIn("verified=true", text)
            self.assertIn("structuredContent", text)
            self.assertNotEqual(text, compact(result["structuredContent"]))
            self.assertEqual(result["structuredContent"]["text"], "delta")
        self.assertEqual(cursor["structuredContent"]["ok"], True)

    def test_unknown_client_keeps_full_text_payload(self):
        original = compact_mcp.HANDLERS["state"]
        compact_mcp.HANDLERS["state"] = lambda _args: {"ok": True, "text": "tree", "app": "Calc"}
        compact_mcp._CLIENT["name"] = ""
        try:
            result = compact_mcp.call_tool("state", {"app": "Calc"}, modern=False)
        finally:
            compact_mcp.HANDLERS["state"] = original
        self.assertEqual(json.loads(result["content"][0]["text"])["text"], "tree")

    def test_instructions_and_act_description_require_batched_steps(self):
        self.assertIn("every known same-app step in one act", compact_mcp.INSTRUCTIONS)
        act = next(tool for tool in compact_mcp.tool_schemas() if tool["name"] == "act")
        self.assertIn("every known same-app step", act["description"])
        self.assertEqual(act["inputSchema"]["properties"]["steps"]["maxItems"], 50)
        state = next(tool for tool in compact_mcp.tool_schemas() if tool["name"] == "state")
        self.assertIn("geometry", state["inputSchema"]["properties"])


if __name__ == "__main__":
    unittest.main()
