#!/usr/bin/env python3
"""Before/after image change check: diff unit tests and MCP act expect plumbing."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("compact_mcp", SCRIPTS / "compact_mcp.py")
compact_mcp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compact_mcp)
import visual_diff  # noqa: E402

W, H = 1440, 900


def frame(path: Path | None = None, marks=(), size=(W, H), noise=0) -> Image.Image:
    image = Image.new("RGB", size, (242, 242, 242))
    draw = ImageDraw.Draw(image)
    for y in range(0, size[1], 24):
        draw.text((12, y), f"row {y}: the quick brown fox jumps over the lazy dog 0123456789", fill=(30, 30, 30))
    for box, color in marks:
        draw.rectangle(box, fill=color)
    if noise:
        px = image.load()
        for i in range(noise):
            x, y = (i * 37) % size[0], (i * 53) % size[1]
            r, g, b = px[x, y]
            px[x, y] = (min(255, r + 6), min(255, g + 6), min(255, b + 6))
    if path is not None:
        image.save(path)
    return image


class DiffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_identical_frames_report_no_change(self):
        a, b = self.dir / "a.png", self.dir / "b.png"
        frame(a)
        frame(b)
        result = visual_diff.diff_images(str(a), str(b))
        self.assertIs(result["changed"], False)
        self.assertEqual(result["changed_ratio"], 0.0)
        self.assertIsNone(result["bbox"])

    def test_small_change_below_threshold_is_not_a_change(self):
        base = frame()
        faint = frame(noise=40)  # 40 pixels shifted by 6 luma: below PIXEL_DELTA
        result = visual_diff.diff_images(base, faint)
        self.assertIs(result["changed"], False)
        speck = frame(marks=[((700, 450, 701, 451), (0, 0, 0))])  # one 2x2 dot
        result = visual_diff.diff_images(base, speck)
        self.assertIs(result["changed"], False)
        self.assertLess(result["changed_ratio"], visual_diff.MIN_CHANGED_RATIO)

    def test_real_change_reports_ratio_and_bbox(self):
        base = frame()
        changed = frame(marks=[((600, 300, 799, 399), (200, 20, 20))])
        result = visual_diff.diff_images(base, changed)
        self.assertIs(result["changed"], True)
        self.assertGreater(result["changed_ratio"], 0.01)
        self.assertLess(result["changed_ratio"], 0.05)
        box = result["bbox"]
        self.assertLessEqual(box["x"], 600)
        self.assertLessEqual(box["y"], 300)
        self.assertGreaterEqual(box["x"] + box["w"], 800)
        self.assertGreaterEqual(box["y"] + box["h"], 400)
        self.assertLess(box["w"], 230)
        self.assertLess(box["h"], 130)

    def test_region_crop_ignores_changes_outside_region(self):
        base = frame()
        changed = frame(marks=[((600, 300, 799, 399), (200, 20, 20))])
        outside = visual_diff.diff_images(base, changed, {"x": 0, "y": 0, "w": 400, "h": 200})
        self.assertIs(outside["changed"], False)
        self.assertEqual(outside["region_px"], {"x": 0, "y": 0, "w": 400, "h": 200})
        inside = visual_diff.diff_images(base, changed, {"x": 550, "y": 250, "w": 300, "h": 200})
        self.assertIs(inside["changed"], True)
        self.assertGreaterEqual(inside["bbox"]["x"], 550)
        self.assertLessEqual(inside["bbox"]["x"] + inside["bbox"]["w"], 850)

    def test_region_in_window_points_scales_to_retina_pixels(self):
        size = (2880, 1800)
        base = frame(size=size)
        changed = frame(marks=[((1200, 600, 1599, 799), (200, 20, 20))], size=size)
        window = {"windowWidth": 1440, "windowHeight": 900}
        # Point region (550,250,300,200) -> pixels (1100,500)-(1700,900): contains the mark.
        inside = visual_diff.diff_images(base, changed, {"x": 550, "y": 250, "w": 300, "h": 200}, window_before=window)
        self.assertIs(inside["changed"], True)
        self.assertEqual(inside["region_px"], {"x": 1100, "y": 500, "w": 600, "h": 400})
        outside = visual_diff.diff_images(base, changed, {"x": 0, "y": 0, "w": 400, "h": 200}, window_before=window)
        self.assertIs(outside["changed"], False)


class _Backend(compact_mcp.CUABackend):
    """Plan dispatch with fixed AX text; captures come from the injected source."""

    def __init__(self, before_text, after_text):
        self.before_text, self.after_text = before_text, after_text
        self.shot_calls = 0

    def _rpc(self, fn, *, retry=True):
        outer = self

        class Client:
            def execute_plan(self, app, steps, **kwargs):
                return {"before": {"text": outer.before_text}, "after": {"text": outer.after_text},
                        "results": [{"ok": True, "method": "click"}]}

            def get_app_state(self, app, **kwargs):
                if kwargs.get("includeScreenshot"):
                    outer.shot_calls += 1
                return {"text": outer.after_text}

        return fn(Client())


CANVAS = '[0] AXWindow "Canvas"\n[1] AXGroup'


class McpVisualExpectTests(unittest.TestCase):
    def setUp(self):
        self.original_backend = compact_mcp._BACKEND
        self.original_source = visual_diff.CAPTURE_SOURCE

    def tearDown(self):
        compact_mcp._BACKEND = self.original_backend
        visual_diff.CAPTURE_SOURCE = self.original_source

    def _act(self, frames, expect, before=CANVAS, after=CANVAS, **extra):
        backend = _Backend(before, after)
        compact_mcp._BACKEND = backend
        queue = list(frames)
        visual_diff.CAPTURE_SOURCE = lambda: queue.pop(0)
        result = compact_mcp.call_tool("act", {"app": "Canvas", "x": 100, "y": 100, "expect": expect, **extra}, modern=False)
        return result["structuredContent"], backend

    def test_visual_change_verifies_ax_silent_change(self):
        payload, backend = self._act([frame(), frame(marks=[((600, 300, 799, 399), (200, 20, 20))])],
                                     {"visual_change": True})
        self.assertIs(payload["ok"], True)
        self.assertIs(payload["verified"], True)
        self.assertIs(payload["visual"]["changed"], True)
        self.assertIsNotNone(payload["visual"]["bbox"])
        self.assertEqual(backend.shot_calls, 0)  # injected source used; no service capture

    def test_unchanged_frames_fail_with_no_visual_change(self):
        payload, _ = self._act([frame(), frame()], {"visual_change": True})
        self.assertIs(payload["ok"], False)
        self.assertIs(payload["verified"], False)
        self.assertEqual(payload["error_type"], "no_visual_change")
        self.assertIs((payload.get("visual") or {}).get("changed"), False)

    def test_region_outside_change_fails_no_visual_change(self):
        payload, _ = self._act([frame(), frame(marks=[((600, 300, 799, 399), (200, 20, 20))])],
                               {"visual_change": True, "region": {"x": 0, "y": 0, "w": 400, "h": 200}})
        self.assertEqual(payload["error_type"], "no_visual_change")

    def test_visual_plus_ax_text_requires_both(self):
        after = CANVAS + '\n[2] AXStaticText value="Saved"'
        payload, _ = self._act([frame(), frame()], {"visual_change": True, "text": "Saved"}, after=after)
        self.assertEqual(payload["error_type"], "no_visual_change")
        payload, _ = self._act([frame(), frame(marks=[((600, 300, 799, 399), (200, 20, 20))])],
                               {"visual_change": True, "text": "Saved"})
        self.assertIs(payload["ok"], False)
        self.assertIs(payload["visual"]["changed"], True)

    def test_capture_failure_is_typed_unavailable(self):
        payload, _ = self._act([frame(), "/nonexistent/acu-gap5.png"], {"visual_change": True})
        self.assertIs(payload["ok"], False)
        self.assertEqual(payload["error_type"], "visual_capture_unavailable")

    def test_bad_region_refused_before_dispatch(self):
        payload, _ = self._act([], {"visual_change": True, "region": {"x": 0, "y": 0, "w": 0, "h": 5}})
        self.assertIs(payload["dispatched"], False)
        self.assertEqual(payload["error_type"], "invalid_expect")

    def test_without_visual_change_no_capture_happens(self):
        after = CANVAS + '\n[2] AXStaticText value="Saved"'
        payload, backend = self._act([], "Saved", after=after)
        self.assertIs(payload["ok"], True)
        self.assertNotIn("visual", payload)

    def test_production_capture_deletes_its_own_files(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        paths = [Path(tmp.name) / "before.png", Path(tmp.name) / "after.png"]
        frame(paths[0])
        frame(paths[1], marks=[((600, 300, 799, 399), (200, 20, 20))])
        backend = _Backend(CANVAS, CANVAS)
        queue = list(paths)
        capture_args = []
        plan_args = []

        def rpc(fn, *, retry=True):
            class Client:
                def execute_plan(self, app, steps, **kwargs):
                    plan_args.append(kwargs)
                    return {"before": {"text": CANVAS}, "after": {"text": CANVAS},
                            "results": [{"ok": True, "method": "click"}]}

                def get_app_state(self, app, **kwargs):
                    if kwargs.get("includeScreenshot"):
                        capture_args.append(kwargs)
                        return {"text": CANVAS, "windowId": 77, "windowWidth": W, "windowHeight": H,
                                "screenshot": {"url": "file://" + str(queue.pop(0))}}
                    return {"text": CANVAS}
            return fn(Client())

        backend._rpc = rpc
        compact_mcp._BACKEND = backend
        visual_diff.CAPTURE_SOURCE = None
        payload = compact_mcp.call_tool("act", {"app": "Canvas", "x": 1, "y": 1, "expect": {"visual_change": True}},
                                        modern=False)["structuredContent"]
        self.assertIs(payload["ok"], True)
        self.assertIs(payload["visual"]["changed"], True)
        self.assertFalse(paths[0].exists())
        self.assertFalse(paths[1].exists())
        self.assertIsNone(payload.get("screenshot"))
        self.assertTrue(capture_args[0]["raiseForInput"])
        self.assertEqual(plan_args[0]["window_id"], 77)
        self.assertEqual(capture_args[1]["window_id"], 77)
        self.assertFalse(capture_args[1]["raiseForInput"])

    def test_production_visual_capture_refuses_different_window(self):
        with tempfile.TemporaryDirectory() as tmp:
            before = Path(tmp) / "a.png"
            after = Path(tmp) / "b.png"
            frame(before)
            frame(after, marks=[((100, 100, 400, 400), (255, 0, 0))])
            visual_diff.CAPTURE_SOURCE = None
            check = visual_diff.VisualCheck({"visual_change": True}, keep_files=True)
            check.take_before(lambda: {"windowId": 77, "screenshot": str(before)})
            result = check.compare_after(lambda: {"windowId": 88, "screenshot": str(after)})
            self.assertIsNone(result["changed"])
            self.assertIn("not the same window", result["error"])


class TimingReport(unittest.TestCase):
    def test_diff_timing_1440x900(self):
        base = frame()
        changed = frame(marks=[((600, 300, 799, 399), (200, 20, 20))])
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a.png", Path(tmp) / "b.png"
            base.save(a)
            changed.save(b)
            visual_diff.diff_images(str(a), str(b))
            runs = []
            for _ in range(10):
                t = time.perf_counter()
                visual_diff.diff_images(str(a), str(b))
                runs.append((time.perf_counter() - t) * 1000)
        runs.sort()
        print(f"\nDIFF_TIMING 1440x900 png decode+diff ms: median={runs[5]:.1f} p95={runs[9]:.1f} min={runs[0]:.1f}")
        self.assertLess(runs[5], 100.0)


if __name__ == "__main__":
    unittest.main()
