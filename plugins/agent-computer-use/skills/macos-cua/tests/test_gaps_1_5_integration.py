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

if __package__:
    from .plan_rpc_fixture import PlanRPCFixture
else:
    from plan_rpc_fixture import PlanRPCFixture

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

        class FakeClient(PlanRPCFixture):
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



class NewDocumentPlanTests(unittest.TestCase):
    """cmd+n plans run as ONE sequential plan: numbering, takeover baseline and results span cmd+n."""

    class Recorder:
        """Sequential-path client: records dispatched input, simulates takeover and refusals."""

        def __init__(self, takeover_after=None, refuse_label=None):
            self.events = []
            self.windows = []
            self.guards = []
            self.input = False
            self.takeover_after = takeover_after  # set user input once this many actions ran
            self.refuse_label = refuse_label
            self.marks = 0

        def get_app_state(self, *a, **kw):
            return {"text": '[0] AXWindow "Doc"\n  [1] AXButton "Nothing"', "window_id": 12 + self.events.count("cmd+n"),
                    "elementCount": 2}

        def call(self, method, params=None, *a, **kw):

            if method == "execute_plan" and (params or {}).get("validate_only"):

                return {"ok": True, "validated": True, "dispatched": False}  # preflight
            assert method == "takeover_probe", method
            if (params or {}).get("op") == "mark":
                self.marks += 1
                # A mark starts a new baseline; input injected after it counts.
                self.input = False
                if self.takeover_after is not None and len(self.events) >= self.takeover_after:
                    self.input = True
                return {"ok": True}
            return {"ok": True, "user_takeover": self.input}

        def _acted(self):
            if self.takeover_after is not None and len(self.events) >= self.takeover_after:
                self.input = True

        def press_key(self, app, key, window_id=None):
            self.events.append(key)
            self.windows.append(window_id)
            self._acted()
            return {"ok": True, "method": "press_key", "dispatched": True}

        def type_text(self, app, text, after_new_document=False, window_id=None):
            self.events.append(text)
            self.windows.append(window_id)
            self.guards.append(after_new_document)
            self._acted()
            return {"ok": True, "method": "type_text", "dispatched": True}

        def click(self, app, **kw):
            label = kw.get("label")
            if self.refuse_label is not None and label == self.refuse_label:
                return {"ok": False, "method": "click", "dispatched": False,
                        "error": "Label not found: " + label, "error_type": "target_missing"}
            self.events.append(label)
            self._acted()
            return {"ok": True, "method": "cgevent-click", "dispatched": True, "point": {"x": 1, "y": 1}}

    def backend(self, recorder):
        rec = recorder

        class B(compact_mcp.CUABackend):
            def __init__(self):
                self.r = rec

            def _rpc(self, fn, **kw):
                return fn(self.r)

        return B()

    def test_open_and_new_document_pause_and_resume_on_same_connection(self):
        rec = self.Recorder(takeover_after=1)
        backend = self.backend(rec)
        steps = [{"op": "open"}, {"key": "cmd+n"}, {"text": "first"}]
        with mock.patch.object(backend, "_show_app_window", return_value={"ok": True}) as launch, \
             mock.patch("compact_backend.time.sleep", lambda s: None):
            paused = backend.act("TextEdit", dict(steps=steps, allow_unverified=True))
            self.assertEqual(paused.get("resume_from"), 2, paused)
            self.assertEqual(len(paused["results"]), 2)
            rec.takeover_after = None
            rec.input = False
            backend.act("TextEdit", dict(steps=steps, allow_unverified=True, resume_from=2))
        self.assertEqual(launch.call_count, 1)
        self.assertEqual(rec.events, ["cmd+n", "first"])

    def test_nonleading_open_stays_in_order(self):
        rec = self.Recorder()
        backend = self.backend(rec)
        def show(app):
            rec.events.append("open")
            return {"ok": True}
        with mock.patch.object(backend, "_show_app_window", side_effect=show):
            backend.act("TextEdit", dict(steps=[{"key": "a"}, {"op": "open"}, {"key": "b"}],
                                         allow_unverified=True))
        self.assertEqual(rec.events, ["a", "open", "b"])

    def test_cmd_n_plan_is_not_split_into_two_plans(self):
        rec = self.Recorder()
        b = self.backend(rec)
        with mock.patch("compact_backend.time.sleep", lambda s: None):
            b.act("TextEdit", dict(steps=[{"key": "cmd+n"}, {"text": "first"}], allow_unverified=True))
        self.assertEqual(rec.events, ["cmd+n", "first"])
        # Typing after cmd+n targets the new window and keeps the stale-document guard.
        self.assertEqual(rec.windows, [12, 13])
        self.assertEqual(rec.guards, [True])

    def test_resume_after_cmd_n_does_not_reopen_document(self):
        # Pause before "second": takeover is reported once cmd+n and "first" ran.
        rec = self.Recorder(takeover_after=2)
        b = self.backend(rec)
        args = dict(steps=[{"key": "cmd+n"}, {"text": "first"}, {"text": "second"}], allow_unverified=True)
        with mock.patch("compact_backend.time.sleep", lambda s: None):
            paused = b.act("TextEdit", args)
            self.assertEqual(paused.get("error_type"), "user_takeover", paused)
            self.assertEqual(rec.events, ["cmd+n", "first"])
            self.assertEqual(paused.get("resume_from"), 2, paused)
            self.assertEqual(paused.get("completed_steps"), 2, paused)
            # Fresh client and backend per MCP call, as in production (gates wrap the client).
            resumed = self.Recorder()
            resumed.events = list(rec.events)
            self.backend(resumed).act("TextEdit", dict(args, resume_from=paused["resume_from"]))
            rec = resumed
        self.assertEqual(rec.events, ["cmd+n", "first", "second"])
        # "first" already typed into the new document, so "second" is not the first type after cmd+n.
        self.assertEqual(rec.guards[-1], False, rec.guards)

    def test_resume_directly_after_cmd_n_keeps_new_document_guard(self):
        rec = self.Recorder(takeover_after=1)
        b = self.backend(rec)
        args = dict(steps=[{"key": "cmd+n"}, {"text": "first"}, {"text": "second"}], allow_unverified=True)
        with mock.patch("compact_backend.time.sleep", lambda s: None):
            paused = b.act("TextEdit", args)
            self.assertEqual(paused.get("error_type"), "user_takeover", paused)
            self.assertEqual(paused.get("resume_from"), 1, paused)
            resumed = self.Recorder()
            resumed.events = list(rec.events)
            self.backend(resumed).act("TextEdit", dict(args, resume_from=paused["resume_from"]))
        self.assertEqual(resumed.events, ["cmd+n", "first", "second"])
        self.assertEqual(resumed.guards[0], True, resumed.guards)

    def test_input_during_settle_after_cmd_n_pauses_before_next_step(self):
        rec = self.Recorder()
        b = self.backend(rec)

        def settle(seconds):
            if seconds == sys.modules["compact_backend"].NEW_DOCUMENT_SETTLE_S and rec.events == ["cmd+n"]:
                rec.input = True  # user input lands during the settle wait

        with mock.patch("compact_backend.time.sleep", settle):
            out = b.act("TextEdit", dict(steps=[{"key": "cmd+n"}, {"text": "SENTINEL"}], allow_unverified=True))
        self.assertEqual(rec.events, ["cmd+n"], out)
        self.assertEqual(out.get("error_type"), "user_takeover", out)
        self.assertEqual(out.get("resume_from"), 1, out)
        self.assertEqual(out.get("completed_steps"), 1, out)

    def test_refusal_right_after_cmd_n_keeps_cmd_n_result_and_reports_partial(self):
        rec = self.Recorder(refuse_label="Nothing")
        b = self.backend(rec)
        with mock.patch("compact_backend.time.sleep", lambda s: None):
            out = b.act("TextEdit", dict(steps=[{"key": "cmd+n"}, {"label": "Nothing"}], allow_unverified=True))
        self.assertEqual(rec.events, ["cmd+n"])
        self.assertIs(out.get("dispatched"), True, out)
        self.assertIs(out.get("partial"), True, out)
        self.assertEqual(out.get("failed_step"), 2, out)
        self.assertEqual(len(out.get("results") or []), 2, out)
        self.assertIs((out["results"][0]).get("ok"), True, out)

    def test_partial_failure_after_cmd_n_reports_original_failed_step(self):
        rec = self.Recorder(refuse_label="Nothing")
        b = self.backend(rec)
        with mock.patch("compact_backend.time.sleep", lambda s: None):
            out = b.act("TextEdit", dict(steps=[{"key": "cmd+n"}, {"text": "first"}, {"label": "Nothing"}],
                                         allow_unverified=True))
        self.assertEqual(rec.events, ["cmd+n", "first"])
        self.assertIs(out.get("partial"), True, out)
        self.assertEqual(out.get("failed_step"), 3, out)


if __name__ == "__main__":
    unittest.main()
