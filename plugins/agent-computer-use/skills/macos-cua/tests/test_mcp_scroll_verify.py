#!/usr/bin/env python3
"""MCP act scroll goes through the CLI verified ladder. No live apps."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

if __package__:
    from .plan_rpc_fixture import PlanRPCFixture
else:
    from plan_rpc_fixture import PlanRPCFixture

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("compact_mcp", ROOT / "scripts" / "compact_mcp.py")
compact_mcp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compact_mcp)
import compact_backend  # noqa: E402


def _facade():
    """The CLI facade MCP scroll delegates to; on a base without it, a private copy."""
    loader = getattr(compact_backend, "_cli_facade", None)
    if loader is not None:
        return loader()
    spec = importlib.util.spec_from_file_location("macos_cua_test_cli", ROOT / "scripts" / "macos-cua.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

STATE = {
    "pid": 4242,
    "windowId": 77,
    "text": '[0] AXWindow "Doc"\n[1] AXTextArea value="hello"',
    "elements": [
        {"element_index": 0, "role": "AXWindow"},
        {"element_index": 1, "role": "AXTextArea"},
    ],
}


class _Client(PlanRPCFixture):
    def __init__(self):
        self.plan_calls = 0
        self.scroll_calls = []
        self.acted = False

    def get_app_state(self, app, **kwargs):
        state = dict(STATE)
        if self.acted:
            state["text"] = STATE["text"] + chr(10) + '[2] AXStaticText value="scrolled-marker"'
        return state

    def execute_plan(self, app, steps, window_id=None):
        self.plan_calls += 1
        return {"before": STATE, "after": STATE,
                "results": [{"ok": True, "method": "cgevent-scroll-pid"}]}

    def scroll(self, app, direction, **kwargs):
        self.scroll_calls.append(direction)
        return {"ok": True, "method": "cgevent-scroll-pid"}


class _Screen:
    """Marker per delivery stage: moves only once the stage named in moves_after ran."""

    def __init__(self, moves_after, moved_marker=("range", 40), still=("range", 0)):
        self.stage = "before"
        self.moves_after = moves_after
        self.order = ["before", "wheel", "ax", "key"]
        self.moved_marker, self.still = moved_marker, still

    def marker(self, *_args):
        if self.moves_after is None:
            return self.still
        if self.order.index(self.stage) >= self.order.index(self.moves_after):
            return self.moved_marker
        return self.still


class McpScrollVerifyTests(unittest.TestCase):
    def _act(self, step, screen, wheel=None):
        client = _Client()

        class Backend(compact_backend.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                return fn(client)

        facade = _facade()
        patches = [
            patch.object(facade, "cua_snapshot", return_value={"elements": STATE["elements"], "window_id": 77}),
            patch.object(facade, "cua_scroll", side_effect=lambda *a, **k: (
                setattr(client, "acted", True),
                setattr(screen, "stage", "wheel"),
                wheel or {"ok": True, "cursor_landing": {"landed": True}},
            )[2]),
            patch.object(facade, "_visible_marker", side_effect=screen.marker),
            patch.object(facade, "_wait_for_scroll_change", return_value=None),
            patch.object(facade, "_page_scroll_ax", side_effect=lambda *a, **k: (
                setattr(screen, "stage", "ax"), {"ok": True})[1]),
            patch.object(facade, "press_key", side_effect=lambda *a, **k: (
                setattr(screen, "stage", "key"), {"ok": True})[1]),
            patch.object(compact_mcp, "_BACKEND", Backend()),
        ]
        for p in patches:
            p.start()
        self.addCleanup(patch.stopall)
        out = compact_mcp.call_tool(
            "act", {"app": "TextEdit", **step, "expect": "scrolled-marker"}, modern=False
        )
        return out["structuredContent"], client, facade

    def test_moved_by_wheel_is_ok(self):
        payload, client, facade = self._act({"op": "scroll", "direction": "down"},
                                           _Screen("wheel"))
        self.assertEqual(client.plan_calls, 0)
        self.assertEqual(client.scroll_calls, [])
        self.assertTrue(payload["ok"], payload)
        self.assertTrue(payload["dispatched"], payload)
        step = payload["results"][0]
        self.assertEqual(step["path"], "service_scroll")
        self.assertTrue(step["moved"])
        facade._page_scroll_ax.assert_not_called()

    def test_nothing_moved_is_scroll_no_effect(self):
        payload, _, _ = self._act({"op": "scroll", "direction": "down"}, _Screen(None))
        self.assertFalse(payload["ok"], payload)
        self.assertFalse(payload["dispatched"], payload)
        self.assertEqual(payload.get("error_code"), "scroll_no_effect", payload)

    def test_wheel_without_effect_falls_back_to_ax_then_page_key(self):
        payload, _, facade = self._act(
            {"op": "scroll", "direction": "down", "element": 1},
            _Screen("key", moved_marker=("range", 9)),
        )
        self.assertTrue(payload["ok"], payload)
        step = payload["results"][0]
        self.assertEqual(step["path"], "page-key")
        self.assertEqual([a["path"] for a in step["attempts"]],
                         ["service_scroll", "native_ax_scroll", "page-key"])
        facade.press_key.assert_called_once()

    def test_horizontal_scroll_moves_and_is_measured(self):
        payload, _, facade = self._act(
            {"op": "scroll", "direction": "right", "pages": 2},
            _Screen("wheel", moved_marker=("bar", 0.5), still=("bar", 0.0)),
        )
        self.assertTrue(payload["ok"], payload)
        step = payload["results"][0]
        self.assertTrue(step["moved"])
        self.assertEqual(facade.cua_scroll.call_args.args[1], "right")
        self.assertEqual(facade._visible_marker.call_args.args[4], "right")

    def test_horizontal_wheel_rejected_by_old_service_falls_back_to_ax(self):
        payload, _, _ = self._act(
            {"op": "scroll", "direction": "left"},
            _Screen("ax", moved_marker=("bar", 0.1), still=("bar", 0.5)),
            wheel={"ok": False, "error": "Invalid direction: left"},
        )
        self.assertTrue(payload["ok"], payload)
        self.assertEqual(payload["results"][0]["path"], "native_ax_scroll")

    def test_unmeasurable_scroll_is_not_ok(self):
        payload, _, _ = self._act({"op": "scroll"}, _Screen(None, still=None))
        self.assertFalse(payload["ok"], payload)
        self.assertEqual(payload.get("error_code"), "scroll_no_effect", payload)

    def test_schema_still_accepts_four_directions_and_pages(self):
        act = next(t for t in compact_mcp.tool_schemas() if t["name"] == "act")
        step = act["inputSchema"]["properties"]["steps"]["items"]["properties"]
        self.assertEqual(step["direction"]["enum"], ["up", "down", "left", "right"])
        self.assertEqual((step["pages"]["minimum"], step["pages"]["maximum"]), (1, 20))


if __name__ == "__main__":
    unittest.main()
