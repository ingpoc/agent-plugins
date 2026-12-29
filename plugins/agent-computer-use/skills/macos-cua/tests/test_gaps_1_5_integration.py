#!/usr/bin/env python3
"""Integration tests for gaps 1-5: no-replay on resume_from/partial failure, visual_change on scroll+click, cleanup."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(SCRIPTS))
SPEC = importlib.util.spec_from_file_location("compact_mcp", SCRIPTS / "compact_mcp.py")
compact_mcp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compact_mcp)


def _save_frame(path: Path, mark: tuple[int, int, int, int] | None = None) -> str:
    img = Image.new("RGB", (320, 200), (240, 240, 240))
    if mark is not None:
        ImageDraw.Draw(img).rectangle(mark, fill=(20, 120, 220))
    img.save(path)
    return str(path)


class Gaps1To5IntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_resume_after_takeover_in_execute_plan_does_not_replay_completed_steps(self):
        dispatched_indices: list[int] = []
        plan_calls: list[dict] = []

        class FakeClient:
            def __init__(self):
                self.doc = ""

            def get_app_state(self, app, **kwargs):
                return {"app": app, "windowId": 42, "text": f'[0] AXWindow "Doc"\n[1] AXTextArea value="{self.doc}"'}

            def execute_plan(self, app, steps, window_id=None, resume_from=0):
                plan_calls.append({"resume_from": resume_from, "count": len(steps)})
                if resume_from == 0:
                    dispatched_indices.append(0)
                    self.doc += "M1"
                    return {
                        "ok": False,
                        "error_type": "user_takeover",
                        "error": "user_takeover: paused before step 1",
                        "completed_steps": 1,
                        "stopped_step": 1,
                        "resume_from": 1,
                        "dispatched": True,
                        "before": {"text": '[0] AXWindow "Doc"\n[1] AXTextArea value=""'},
                        "after": {"text": '[0] AXWindow "Doc"\n[1] AXTextArea value="M1"'},
                        "results": [{"ok": True, "method": "type_text", "dispatched": True}],
                    }
                for idx in range(resume_from, len(steps)):
                    dispatched_indices.append(idx)
                    self.doc += str(steps[idx]["params"].get("text") or "")
                return {
                    "ok": True,
                    "resumed_from": resume_from,
                    "before": {"text": '[0] AXWindow "Doc"\n[1] AXTextArea value="M1"'},
                    "after": {"text": '[0] AXWindow "Doc"\n[1] AXTextArea value="M1M2"'},
                    "results": [{"ok": True, "method": "type_text", "dispatched": True} for _ in range(resume_from, len(steps))],
                }

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                self.client = FakeClient()

            def _rpc(self, fn, *, retry=True):
                return fn(self.client)

        backend = Backend()
        steps = [{"text": "M1"}, {"text": "M2"}]
        paused = backend.act("TextEdit", {"steps": steps, "expect": {"text": "M1M2"}})
        self.assertFalse(paused["ok"])
        self.assertEqual(paused["error_type"], "user_takeover")
        self.assertEqual(paused["resume_from"], 1)
        self.assertEqual(dispatched_indices, [0])

        resumed = backend.act("TextEdit", {"steps": steps, "resume_from": paused["resume_from"], "expect": {"text": "M1M2"}})
        self.assertTrue(resumed["ok"], resumed)
        self.assertEqual(dispatched_indices, [0, 1])  # step 0 never replayed

    def test_partial_failure_stays_failed_even_if_expect_matches_step1_and_retry_with_resume_from_never_replays_step1(self):
        dispatched_labels: list[str] = []

        class FakeClient:
            def __init__(self):
                self.doc = "MARKER-1"

            def get_app_state(self, app, **kwargs):
                return {"app": app, "windowId": 7, "text": f'[0] AXWindow "Doc"\n[1] AXTextArea value="{self.doc}"'}

            def execute_plan(self, app, steps, window_id=None, resume_from=0):
                if resume_from == 0:
                    dispatched_labels.append("step0:" + str(steps[0]["params"].get("text")))
                    return {
                        "ok": False,
                        "failed_step": 2,
                        "dispatched": True,
                        "before": {"text": '[0] AXWindow "Doc"\n[1] AXTextArea value=""'},
                        "after": {"text": '[0] AXWindow "Doc"\n[1] AXTextArea value="MARKER-1"'},
                        "results": [
                            {"ok": True, "method": "ax-set-value", "dispatched": True},
                            {"ok": False, "dispatched": False, "step": 2, "method": "click",
                             "error": "RPC error -32602: Label not found: Missing", "error_type": "target_missing"},
                        ],
                    }
                dispatched_labels.append("step1:" + str(steps[resume_from]["params"].get("label")))
                self.doc = "MARKER-1 DONE"
                return {
                    "ok": True,
                    "resumed_from": resume_from,
                    "before": {"text": '[0] AXWindow "Doc"\n[1] AXTextArea value="MARKER-1"'},
                    "after": {"text": '[0] AXWindow "Doc"\n[1] AXTextArea value="MARKER-1 DONE"'},
                    "results": [{"ok": True, "method": "ax-press", "dispatched": True}],
                }

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                self.client = FakeClient()

            def _rpc(self, fn, *, retry=True):
                return fn(self.client)

        backend = Backend()
        # Even though expect "MARKER-1" appears after step 1, step 2 failed -> ok MUST be False!
        partial = backend.act(
            "TextEdit",
            {"steps": [{"text": "MARKER-1"}, {"op": "click", "label": "Missing"}], "expect": "MARKER-1"},
        )
        self.assertFalse(partial["ok"], partial)
        self.assertFalse(partial["verified"], partial)
        self.assertTrue(partial["dispatched"], partial)
        self.assertTrue(partial["partial"], partial)
        self.assertEqual(partial["failed_step"], 2)
        self.assertEqual(partial["error_type"], "target_missing")
        self.assertEqual((partial.get("failure") or {}).get("completed_steps"), 1)
        self.assertEqual(dispatched_labels, ["step0:MARKER-1"])

        # Retry from failed step with corrected label via resume_from=1: step 0 must not replay.
        fixed = backend.act(
            "TextEdit",
            {"steps": [{"text": "MARKER-1"}, {"op": "click", "label": "Bold"}], "resume_from": 1, "expect": {"text": "DONE"}},
        )
        self.assertTrue(fixed["ok"], fixed)
        self.assertEqual(dispatched_labels, ["step0:MARKER-1", "step1:Bold"])

    def test_visual_change_works_for_sequential_scroll_and_cleans_up_pngs_without_replay(self):
        before_png = Path(_save_frame(self.dir / "scroll_before.png"))
        after_png = Path(_save_frame(self.dir / "scroll_after.png", mark=(40, 40, 200, 140)))
        shots = [str(before_png), str(after_png)]
        scroll_calls: list[dict] = []

        class FakeClient:
            def get_app_state(self, app, **kwargs):
                st = {
                    "app": app,
                    "pid": 123,
                    "windowId": 99,
                    "text": '[0] AXWindow "Doc"\n[1] AXScrollArea {0,0 320x200}',
                    "elements": [{"index": 1, "role": "AXScrollArea"}],
                }
                if kwargs.get("includeScreenshot"):
                    st["screenshot"] = {"url": f"file://{shots.pop(0)}"}
                return st

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                self.client = FakeClient()

            def _rpc(self, fn, *, retry=True):
                return fn(self.client)

            def _verified_scroll(self, client, app, step):
                scroll_calls.append(dict(step))
                return {"ok": True, "method": "service_scroll", "moved": True}

        out = Backend().act(
            "TextEdit",
            {"op": "scroll", "direction": "down", "pages": 1, "expect": {"visual_change": True}},
        )
        self.assertTrue(out["ok"], out)
        self.assertTrue(out["verified"], out)
        self.assertTrue(out["visual"]["changed"], out)
        self.assertGreater(out["visual"]["changed_ratio"], 0.05)
        self.assertEqual(len(scroll_calls), 1)  # dispatched exactly once
        self.assertFalse(before_png.exists())
        self.assertFalse(after_png.exists())

    def test_visual_change_cleans_up_before_png_on_takeover_pause(self):
        before_png = Path(_save_frame(self.dir / "takeover_before.png"))

        class FakeClient:
            def get_app_state(self, app, **kwargs):
                st = {"app": app, "windowId": 12, "text": '[0] AXWindow "Doc"'}
                if kwargs.get("includeScreenshot"):
                    st["screenshot"] = {"url": f"file://{before_png}"}
                return st

            def execute_plan(self, app, steps, window_id=None, resume_from=0):
                return {
                    "ok": False,
                    "error_type": "user_takeover",
                    "completed_steps": 1,
                    "stopped_step": 1,
                    "resume_from": 1,
                    "before": {"text": '[0] AXWindow "Doc"'},
                    "after": {"text": '[0] AXWindow "Doc"'},
                    "results": [{"ok": True, "method": "click", "dispatched": True}],
                }

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                self.client = FakeClient()

            def _rpc(self, fn, *, retry=True):
                return fn(self.client)

        out = Backend().act(
            "TextEdit",
            {"steps": [{"op": "click", "label": "A"}, {"op": "click", "label": "B"}],
             "expect": {"visual_change": True}},
        )
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_type"], "user_takeover")
        self.assertFalse(before_png.exists())



class SplitPlanResumeNumberingTests(unittest.TestCase):
    """cmd+n plans are split; resume_from and step numbers stay in the caller's numbering."""

    class Recorder:
        def __init__(self, pause_at=None, fail_at=None):
            self.events = []
            self.pause_at = pause_at
            self.fail_at = fail_at

        def get_app_state(self, *a, **kw):
            return {"text": "[0] AXWindow Doc", "window_id": 12 + self.events.count("cmd+n")}

        def execute_plan(self, app, steps, window_id=None, resume_from=0):
            results = []
            out = dict(before={"text": "Doc"}, after={"text": "Doc"}, results=results, ok=True)
            for i, s in enumerate(steps[resume_from:], resume_from):
                if self.pause_at is not None and i == self.pause_at:
                    self.pause_at = None
                    out.update(ok=False, error_type="user_takeover", completed_steps=i,
                               stopped_step=i, resume_from=i, dispatched=True)
                    break
                if self.fail_at is not None and i == self.fail_at:
                    results.append(dict(ok=False, method=s["method"], dispatched=False,
                                        error="Label not found: Nothing", error_type="target_missing"))
                    out.update(ok=False)
                    break
                self.events.append(s["params"].get("key") or s["params"].get("text"))
                results.append(dict(ok=True, method=s["method"], dispatched=True))
            return out

    def backend(self, recorder):
        rec = recorder

        class B(compact_mcp.CUABackend):
            def __init__(self):
                self.r = rec

            def _rpc(self, fn, **kw):
                return fn(self.r)

        return B()

    def test_resume_after_cmd_n_split_does_not_reopen_document(self):
        b = self.backend(self.Recorder(pause_at=1))
        args = dict(steps=[{"key": "cmd+n"}, {"text": "first"}, {"text": "second"}], allow_unverified=True)
        with mock.patch("compact_backend.time.sleep", lambda s: None):
            paused = b.act("TextEdit", args)
            self.assertEqual(paused.get("error_type"), "user_takeover", paused)
            self.assertEqual(b.r.events, ["cmd+n", "first"])
            self.assertEqual(paused.get("resume_from"), 2, paused)
            self.assertEqual(paused.get("completed_steps"), 2, paused)
            self.assertIn("resume_from=2", paused.get("hint", ""), paused)
            b.act("TextEdit", dict(args, resume_from=paused["resume_from"]))
        self.assertEqual(b.r.events, ["cmd+n", "first", "second"])

    def test_partial_failure_after_cmd_n_split_reports_original_failed_step(self):
        b = self.backend(self.Recorder(fail_at=1))
        args = dict(steps=[{"key": "cmd+n"}, {"text": "first"}, {"label": "Nothing"}], allow_unverified=True)
        with mock.patch("compact_backend.time.sleep", lambda s: None):
            out = b.act("TextEdit", args)
        self.assertEqual(b.r.events, ["cmd+n", "first"])
        self.assertEqual(out.get("failed_step"), 3, out)

if __name__ == "__main__":
    unittest.main()
