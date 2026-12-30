"""Regression tests for the fix-pending-issues review majors."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest import mock

SCRIPTS = Path(__file__).parents[1] / "scripts"


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


macos_cua = _load("macos_cua_review_majors", "macos-cua.py")
DOCTOR_MOD = sys.modules["_macos_cua_runtime_doctor"]
native_input = _load("macos_cua_review_native_input", "native_input.py")
validator_live = _load("macos_cua_review_validator_live", "validator_live.py")

SLIDER = {"elements": [{"element_index": 4, "role": "AXSlider",
                        "frame": {"x": 100, "y": 200, "w": 300, "h": 30}}]}


def _outline(source):
    return {"source": source, "engine": "CUAService", "elements": [
        {"element_index": 1, "role": "AXOutline"},
        {"element_index": 2, "role": "AXStaticText", "label": "Downloads", "parent_index": 1},
    ]}


class OutlineLabelTests(unittest.TestCase):
    def _native(self, names=(0, ["AXOpen"])):
        row, cell, window = object(), object(), {"role": "AXWindow", "label": "Downloads"}
        services = SimpleNamespace(
            AXUIElementCopyActionNames=mock.Mock(return_value=names),
            AXUIElementPerformAction=mock.Mock(return_value=-25205),
        )
        native = {"source": "native_ax", "elements": [
            {"element_index": 5, "role": "AXRow", "_native_element": row, "_native_services": services},
            {"element_index": 6, "role": "AXCell", "parent_index": 5, "_native_element": cell},
        ]}
        return native, services, {"elements": [window]}

    def test_plan_click_with_cuaservice_walk_fetches_native_walk_and_opens(self):
        native, services, fresh = self._native()
        with (
            mock.patch.object(macos_cua, "_native_ax_snapshot", side_effect=[native, fresh]) as walk,
            mock.patch.object(macos_cua, "find_clickable_index", return_value=5),
            mock.patch.object(macos_cua, "_ax_value", return_value=False),
        ):
            result = macos_cua._open_outline_label(
                _outline("cuaservice_ax"), _outline("cuaservice_ax"), 2, "Downloads", 10, 20)
        self.assertTrue(result["ok"], result)
        self.assertEqual(walk.call_count, 2)
        services.AXUIElementPerformAction.assert_called_once()

    def test_action_name_copy_error_is_reported(self):
        native, services, fresh = self._native(names=(-25202, None))
        with mock.patch.object(macos_cua, "find_clickable_index", return_value=5):
            result = macos_cua._open_outline_label(native, _outline("x"), 2, "Downloads", 10, 20)
        self.assertFalse(result["ok"])
        self.assertIn("-25202", result["error"])
        services.AXUIElementPerformAction.assert_not_called()

    def test_title_match_is_exact(self):
        native, _, _ = self._native()
        fresh = {"elements": [{"role": "AXWindow", "label": "Old Downloads"}]}
        with (
            mock.patch.object(macos_cua, "_native_ax_snapshot", return_value=fresh),
            mock.patch.object(macos_cua, "find_clickable_index", return_value=5),
            mock.patch.object(macos_cua, "_ax_value", return_value=False),
        ):
            result = macos_cua._open_outline_label(native, _outline("x"), 2, "Downloads", 10, 20)
        self.assertFalse(result["ok"], result)


class PageScrollTests(unittest.TestCase):
    def _scroll(self, markers, ax, key=None, cue=None, wheel=None):
        getattr(macos_cua, "_WHEEL_MISS", set()).clear()
        patches = [
            mock.patch.object(macos_cua, "cua_snapshot", return_value={"elements": []}),
            mock.patch.object(macos_cua, "cua_scroll", return_value=wheel if wheel is not None else {"ok": True, "cursor_landing": {"landed": True}}),
            mock.patch.object(macos_cua, "_visible_marker", side_effect=markers),
            mock.patch.object(macos_cua, "_wait_for_scroll_change", return_value=None),
            mock.patch.object(macos_cua, "_ax_scroll", return_value=ax),
            mock.patch.object(macos_cua, "cua_scroll_feedback", return_value=cue if cue is not None else {"ok": True, "feedback_only": True, "dispatched": False}),
            mock.patch.object(macos_cua, "_page_scroll_ax", return_value=ax),
            mock.patch.object(macos_cua, "_frontmost_pid", return_value=10),
            mock.patch.object(macos_cua, "press_key", return_value=key or {"ok": True}),
        ]
        for p in patches:
            p.start()
        self.addCleanup(mock.patch.stopall)
        return macos_cua.scroll(10, 20, "down", 1, by="page", element_index=3)

    def test_service_scroll_that_moves_stops_there(self):
        result = self._scroll([("range", 0), ("range", 40)], {"ok": True})
        self.assertEqual((result["ok"], result["path"]), (True, "native_ax_scroll"))
        macos_cua.cua_scroll.assert_not_called()
        macos_cua.cua_scroll_feedback.assert_called_once_with(10, 20, 3, "down")
        self.assertTrue(result["cursor_feedback"])

    def test_feedback_failure_never_retries_verified_native_scroll(self):
        result = self._scroll([("range", 0), ("range", 40)], {"ok": True}, cue={"ok": False})
        self.assertTrue(result["ok"])
        self.assertFalse(result["cursor_feedback"])
        macos_cua.cua_scroll_feedback.assert_called_once()
        macos_cua.cua_scroll.assert_not_called()
        macos_cua._ax_scroll.assert_called_once()

    def test_unavailable_ax_and_undispatched_wheel_refuse_without_keys(self):
        result = self._scroll([("range", 0)],
                              {"ok": False, "dispatched": False, "error": "native AX page scroll is unavailable"},
                              wheel={"ok": False, "dispatched": False, "error": "no input"})
        self.assertFalse(result["ok"])
        self.assertEqual([a["path"] for a in result["attempts"]],
                         ["native_ax_scroll", "service_scroll"])
        macos_cua.press_key.assert_not_called()

    def test_accepted_ax_without_observed_effect_never_dispatches_again(self):
        result = self._scroll([("range", 0)] * 3, {"ok": True})
        self.assertFalse(result["ok"])
        self.assertTrue(result["dispatched"])
        macos_cua.cua_scroll.assert_not_called()
        macos_cua.press_key.assert_not_called()

    def test_unmeasurable_no_action_is_not_success(self):
        result = self._scroll([None], {"ok": False, "dispatched": False},
                              wheel={"ok": False, "dispatched": False, "error": "no wheel"},
                              key={"ok": False, "dispatched": False})
        self.assertFalse(result["ok"])
        self.assertFalse(result["dispatched"])

    def test_wheel_safety_refusal_never_falls_through_to_keys(self):
        result = self._scroll([("range", 0)], {"ok": False, "dispatched": False},
                              wheel={"ok": False, "dispatched": False,
                                     "error_code": "CURSOR_NOT_LANDED"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "CURSOR_NOT_LANDED")
        macos_cua.press_key.assert_not_called()

    def test_ambiguous_or_partial_ax_dispatch_never_repeats_input(self):
        for completed in (0, 1):
            with self.subTest(completed=completed):
                services = mock.Mock()
                services.AXUIElementCopyActionNames.return_value = (0, ["AXScrollDownByPage"])
                services.AXUIElementPerformAction.side_effect = [0] * completed + [-25204]
                with mock.patch.object(macos_cua, "_resolve_native_ax_element",
                                       return_value=((mock.Mock(), services), None)):
                    out = macos_cua._page_scroll_ax(10, 20, 3, "down", 2,
                                                    observation={"window_id": 20})
                self.assertFalse(out["ok"])
                self.assertTrue(out["dispatched"])
                self.assertEqual(out["completed_pages"], completed)
                result = self._scroll([("range", 0)], out)
                self.assertFalse(result["ok"])
                macos_cua.cua_scroll.assert_not_called()
                mock.patch.stopall()

    def test_dropped_wheel_response_preserves_possible_dispatch(self):
        result = self._scroll([("range", 0)], {"ok": False, "dispatched": False},
                              wheel={"ok": False, "error": "connection dropped"})
        self.assertFalse(result["ok"])
        self.assertTrue(result["dispatched"])
        self.assertIn("outcome unknown", result["error"])
        macos_cua.press_key.assert_not_called()

    def test_nothing_moved_is_not_ok(self):
        result = self._scroll([("range", 0)] * 8, {"ok": True})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "scroll_no_effect")


class SliderDragTests(unittest.TestCase):
    def _drag(self, destination, slider=False):
        return native_input.accessible_slider_drag(
            resolve=mock.Mock(return_value=(None, "resolved")), ax_value=mock.Mock(), pid=1,
            observation=SLIDER, source={"x": 120, "y": 210}, destination=destination, slider=slider)

    def test_target_off_the_slider_is_not_a_slider_drag(self):
        result = self._drag({"x": 600, "y": 500})
        self.assertFalse(result["ok"])
        self.assertIn("no accessible slider", result["error"])

    def test_target_on_the_same_slider_uses_the_slider(self):
        self.assertEqual(self._drag({"x": 350, "y": 215})["error"], "resolved")

    def test_explicit_slider_request_overrides_the_target_check(self):
        self.assertEqual(self._drag({"x": 600, "y": 500}, slider=True)["error"], "resolved")


class DoctorTests(unittest.TestCase):
    def _run(self, *, health=True, tcc=None, retirement=None):
        retirement = retirement or {
            "ok": True,
            "already_retired": True,
            "unloaded": False,
            "trashed": [],
        }
        tcc = {"accessibility": True, "screen_recording": True} if tcc is None else tcc
        resolve_calls = []

        def resolve(name, **kwargs):
            resolve_calls.append((name, kwargs))
            return (None, None, None, f"No on-screen window matches '{name}'")

        with mock.patch.object(macos_cua, "cuaservice_health", return_value={"ok": health}), \
             mock.patch.object(macos_cua, "cuaservice_tcc_status", return_value=tcc), \
             mock.patch.object(macos_cua, "resolve_app", side_effect=resolve), \
             mock.patch.object(DOCTOR_MOD, "retire_legacy_operator", return_value=retirement):
            return macos_cua.doctor(), resolve_calls

    def test_all_green(self):
        report, calls = self._run()
        self.assertTrue(report["ok"], report)
        self.assertEqual(calls, [])  # permission preflight is target-independent

    def test_missing_or_none_permissions_fail(self):
        for tcc in (
            {},
            {"accessibility": True, "screen_recording": None},
            {"accessibility": None, "screen_recording": True},
            {"accessibility": False, "screen_recording": True},
            {"accessibility": True, "screen_recording": False},
        ):
            report, _ = self._run(tcc=tcc)
            self.assertEqual(report["failed"], ["permissions"])
            self.assertIn("PERMISSION_MISSING", report["checks"]["permissions"]["error"])

    def test_unhealthy_service_skips_probe(self):
        report, calls = self._run(health=False)
        self.assertEqual(report["failed"], ["cuaservice", "permissions"])
        self.assertEqual(calls, [])

    def test_legacy_operator_retirement_is_informational(self):
        report, _ = self._run(
            retirement={"ok": False, "reason": "move failed"},
        )
        self.assertTrue(report["ok"], report)
        self.assertFalse(report["checks"]["legacy_operator"]["ok"])
        self.assertFalse(report["checks"]["legacy_operator"]["required"])

    def test_validator_gates_on_doctor(self):
        cua = SimpleNamespace(doctor=lambda: {"ok": False, "failed": ["permissions"]})
        with self.assertRaises(AssertionError):
            validator_live.doctor_ready(cua)
        self.assertEqual(validator_live.doctor_ready(SimpleNamespace(doctor=lambda: {"ok": True})), {"doctor": "ok"})


if __name__ == "__main__":
    unittest.main()
