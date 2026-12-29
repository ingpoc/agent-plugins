#!/usr/bin/env python3
"""op=open with only an app: launch / reopen a windowless app instead of failing blind."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location("compact_mcp", ROOT / "scripts" / "compact_mcp.py")
compact_mcp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compact_mcp)
import compact_backend  # noqa: E402

WINDOW = '[0] AXWindow "Calendar" {0,0 800x600}\n  [1] AXButton "Today" [pressable] {10,10 40x20}'


class FakeBackend(compact_mcp.CUABackend):
    def __init__(self, states):
        self.states = list(states)
        self.plans = []

    def _rpc(self, fn, *, retry=True):
        return fn(self._cua())

    def _cua(self):
        backend = self

        class Client:
            def get_app_state(self, app, **_kw):
                text, count = backend.states.pop(0) if len(backend.states) > 1 else backend.states[0]
                return {"app": app, "text": text, "elementCount": count, "pid": 42}

            def call(self, method, params, **kwargs):
                assert method == "execute_plan" and params["validate_only"]
                return {"ok": True, "validated": True, "dispatched": False}

            def execute_plan(self, app, steps, **kwargs):
                backend.start = kwargs.get("resume_from", 0)
                backend.plans.append(steps)
                return {"before": {"text": WINDOW}, "after": {"text": WINDOW + "\n  [2] AXStaticText value=\"done\""},
                        "results": [{"ok": True, "method": "ax-press"}]}

        return Client()

    def _reset(self):
        pass


def _ok(*_a, **_k):
    return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")



class SequentialFakeBackend(compact_mcp.CUABackend):
    def __init__(self):
        self.plans = []
        self.events = []

    def _rpc(self, fn, *, retry=True):
        return fn(self._cua())

    def _cua(self):
        backend = self

        class Client:
            def get_app_state(self, app, **_kw):
                return {"app": app, "text": WINDOW + '\n  [2] AXStaticText value="done"', "elementCount": 2,
                        "pid": 42, "window_id": 7}

            def execute_plan(self, app, steps, **_kw):
                backend.plans.append(steps)
                return {"before": {"text": WINDOW}, "after": {"text": WINDOW}, "results": []}

            def call(self, method, params=None, **_kw):

                if method == "execute_plan" and (params or {}).get("validate_only"):

                    return {"ok": True, "validated": True, "dispatched": False}  # preflight
                return {"ok": True, "user_takeover": False}

            def press_key(self, app, key, window_id=None):
                backend.events.append(("press_key", {"key": key, "window_id": window_id}))
                return {"ok": True, "method": "press_key", "dispatched": True}

            def type_text(self, app, text, after_new_document=False, window_id=None):
                backend.events.append(("type_text", {"text": text, "after_new_document": after_new_document}))
                return {"ok": True, "method": "type_text", "dispatched": True}

        return Client()


class OpenAppTests(unittest.TestCase):
    def test_step_detection(self):
        self.assertTrue(compact_backend.is_app_open_step({"op": "open"}))
        self.assertFalse(compact_backend.is_app_open_step({"op": "open", "path": "/tmp/x"}))
        self.assertFalse(compact_backend.is_app_open_step({"op": "open", "url": "https://x"}))
        self.assertFalse(compact_backend.is_app_open_step({"op": "click", "label": "Open"}))

    def test_empty_state_carries_a_hint(self):
        out = FakeBackend([("", 0)]).state("Calendar")
        self.assertTrue(out["ok"])
        self.assertIn("op=open", out["hint"])

    def test_open_reopens_windowless_app_and_returns_state(self):
        backend = FakeBackend([("", 0), (WINDOW, 2)])
        with patch.object(compact_backend.subprocess, "run", side_effect=_ok) as run:
            out = backend.act("Calendar", {"op": "open"})
        self.assertEqual(run.call_args.args[0], ["/usr/bin/open", "-a", "Calendar"])
        self.assertTrue(out["ok"])
        self.assertTrue(out["verified"])
        self.assertIn("Today", out["text"])  # saves the follow-up cua_state

    def test_open_then_remaining_steps_run_in_one_call(self):
        backend = FakeBackend([(WINDOW, 2)])
        with patch.object(compact_backend.subprocess, "run", side_effect=_ok):
            out = backend.act("Calendar", {"steps": [{"op": "open"}, {"op": "click", "label": "Today"}], "expect": "done"})
        self.assertTrue(out["ok"], out)
        self.assertEqual(len(backend.plans), 1)
        self.assertNotIn("open", [s.get("method") for s in backend.plans[0]])

    def test_resume_checked_before_open_even_without_an_rpc(self):
        for steps in ([{"op": "open"}], [{"op": "open"}, {"wait": 0}]):
            for bad in (len(steps), -1, False, 0.0, None):
                with self.subTest(steps=steps, bad=bad):
                    backend = FakeBackend([(WINDOW, 2)])
                    with patch.object(backend, "_show_app_window", return_value={"ok": True}) as launch:
                        out = backend.act("Calendar", {"steps": steps, "resume_from": bad})
                    launch.assert_not_called()
                    self.assertEqual(out.get("error_type"), "invalid_argument")
                    self.assertFalse(out["dispatched"])
                    self.assertFalse(backend.plans)

    def test_open_keeps_native_resume_slots_and_never_replays(self):
        steps = [{"action": "open"}, {"wait": 0}, {"op": "click", "label": "Today"}]
        for start in (0, 1, 2):
            backend = FakeBackend([(WINDOW, 2)])
            with patch.object(backend, "_show_app_window", return_value={"ok": True}) as launch:
                out = backend.act("Calendar", {"steps": steps, "resume_from": start, "expect": "done"})
            self.assertEqual(launch.call_count, int(start == 0), out)
            self.assertEqual(len(backend.plans[0]), len(steps))
            self.assertEqual(backend.start, max(1, start))

    def test_missing_app_fails_once_with_reason(self):
        def missing(*_a, **_k):
            return subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="Unable to find application named 'Final Cut Pro'")
        with patch.object(compact_backend.subprocess, "run", side_effect=missing):
            out = FakeBackend([("", 0)]).act("Final Cut Pro", {"op": "open"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_type"], "app_not_found")
        self.assertFalse(out["retryable"])
        self.assertIn("Unable to find application", out["error"])


class NewDocumentSplitTests(unittest.TestCase):
    def test_split_only_when_steps_follow_the_new_document_key(self):
        steps = [{"op": "key", "key": "cmd+n"}, {"op": "type_text", "text": "hi"}]
        self.assertEqual(compact_backend.new_document_split({"steps": steps}), (steps[:1], steps[1:]))
        self.assertIsNone(compact_backend.new_document_split({"steps": steps[:1]}))
        self.assertIsNone(compact_backend.new_document_split({"steps": steps[1:]}))
        self.assertIsNone(compact_backend.new_document_split({"op": "key", "key": "cmd+n"}))

    def test_type_after_cmd_n_runs_as_one_sequential_plan_with_the_new_document_guard(self):
        backend = SequentialFakeBackend()
        with patch.object(compact_backend, "NEW_DOCUMENT_SETTLE_S", 0):
            out = backend.act("TextEdit", {
                "steps": [{"op": "key", "key": "cmd+n"}, {"op": "type_text", "text": "Samantha test"}],
                "expect": "done",
            })
        self.assertEqual(backend.plans, [], out)  # never a native execute_plan (pinned to the old window)
        self.assertEqual([e[0] for e in backend.events], ["press_key", "type_text"], out)
        self.assertTrue(backend.events[1][1]["after_new_document"], backend.events)


if __name__ == "__main__":
    unittest.main()
