"""Samantha stop/steer, Grok compaction, barge-in handoff, and speed plumbing."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

from voice_cua import providers  # noqa: E402
from voice_cua.live_session import LiveSession  # noqa: E402
from voice_cua.providers import LiveProvider, XAIProvider, compact_tool_output  # noqa: E402
from test_phase1_reliability import FakeAudio, make_session  # noqa: E402
from test_spoken_cancel import FakeWS  # noqa: E402


def _live_session():
    session = make_session()
    provider = LiveProvider()
    provider._ready = True
    provider.heard = providers.TranscriptBurst(provider._on_heard, gap_s=60)
    session.provider = provider
    provider.bind(
        session._send_wire,
        on_spoken_request=session.provider._on_spoken_request,
        on_user_transcript=session._on_provider_user_transcript,
        is_stop_phrase=session._spoken_task_cancel,
    )
    session.ws = FakeWS()
    session._audio = FakeAudio()
    session._active_task_run_id = "run-live"
    session._task_runs["run-live"] = []
    return session, provider


def _grok_session():
    session = make_session()
    provider = XAIProvider("grok-voice-latest")
    provider.bind(session._send_wire)
    session.provider = provider
    session.ws = FakeWS()
    session._audio = FakeAudio()
    session._active_task_run_id = "run-grok"
    session._task_runs["run-grok"] = []
    return session, provider


class TranscriptStopRoutingTests(unittest.TestCase):
    def test_live_inbound_stop_uses_local_cancel_path(self) -> None:
        session, provider = _live_session()
        calls = []
        session.island_control = lambda action, **kw: calls.append((action, kw)) or True  # type: ignore
        with patch("voice_cua.live_session.island_publish"):
            session._on_message(session.ws, json.dumps({
                "type": "session.input_transcript.delta", "delta": "stop",
            }))
        self.assertTrue(calls, "Live transcript never reached the local stop path")
        self.assertEqual(calls[0][0], "cancel")
        self.assertEqual(calls[0][1]["cancel_source"], "transcript")
        self.assertFalse(provider.heard.pending())

    def test_live_wait_and_cancel_are_local_stops(self) -> None:
        for phrase in ("wait", "cancel", "pause"):
            with self.subTest(phrase=phrase):
                session, _provider = _live_session()
                calls = []
                session.island_control = lambda action, **kw: calls.append(action) or True  # type: ignore
                with patch("voice_cua.live_session.island_publish"):
                    session._on_message(session.ws, json.dumps({
                        "type": "session.input_transcript.delta", "delta": phrase,
                    }))
                self.assertEqual(calls, ["cancel"])

    def test_grok_completed_transcript_stop_still_cancels(self) -> None:
        session, _provider = _grok_session()
        calls = []
        session.island_control = lambda action, **kw: calls.append((action, kw)) or True  # type: ignore
        with patch("voice_cua.live_session.island_publish"):
            session._on_message(session.ws, json.dumps({
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": "please stop", "item_id": "g1",
            }))
        self.assertEqual(calls[0][0], "cancel")
        self.assertEqual(calls[0][1]["cancel_source"], "transcript")


class BargeInHandoffTests(unittest.TestCase):
    def test_new_instruction_cancels_plan_and_hands_summary(self) -> None:
        session, _provider = _grok_session()
        session._task_runs["run-grok"] = [
            {"tool": "cua_act", "ok": True, "verified": True},
        ]
        session._inflight_tools = 1
        calls = []
        session.island_control = lambda action, **kw: calls.append(action) or True  # type: ignore
        with patch("voice_cua.workflow_store.begin_engagement"), \
                patch("voice_cua.tools.note_user_turn"), \
                patch("voice_cua.live_session.island_publish"):
            session._dispatch_event({
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": "Actually open Calendar instead.", "item_id": "redir",
            })
        self.assertIn("cancel", calls)
        blob = json.dumps(session.ws.events)
        self.assertIn("Actually open Calendar instead.", blob)
        self.assertIn("Already finished: cua_act.", blob)
        self.assertIn("Do not repeat completed steps.", blob)

    def test_live_barge_in_uses_same_handoff(self) -> None:
        session, provider = _live_session()
        session._task_runs["run-live"] = [{"tool": "cua_state", "ok": True}]
        session._inflight_tools = 1
        calls = []
        session.island_control = lambda action, **kw: calls.append(action) or True  # type: ignore
        with patch("voice_cua.workflow_store.begin_engagement"), \
                patch("voice_cua.tools.note_user_turn"), \
                patch("voice_cua.live_session.island_publish"), \
                patch("voice_cua.island_facade.island_publish"):
            session._on_message(session.ws, json.dumps({
                "type": "session.input_transcript.delta",
                "delta": "Open Calendar instead.",
            }))
            provider.heard.flush()
        self.assertIn("cancel", calls)
        blob = json.dumps(session.ws.events)
        self.assertIn("Already finished: cua_state.", blob)
        self.assertIn("Open Calendar instead.", blob)


class GrokCompactionTests(unittest.TestCase):
    def test_grok_tool_result_uses_shared_six_thousand_cap(self) -> None:
        session, _provider = _grok_session()
        lines = "\n".join(
            f"{'  ' * (i % 6)}[{i}] AXButton \"Item {i}\" [pressable] {{10,{i} 80x20}}"
            for i in range(200)
        )
        result = {"ok": True, "verified": True, "app": "Reminders", "text": lines}
        raw = json.dumps(result)
        self.assertGreater(len(raw), providers.LIVE_TOOL_OUTPUT_MAX)
        session._deliver_tool_result("c-grok", "cua_state", result, epoch=session._conn_epoch)
        outputs = [event["item"]["output"] for event in session.ws.events
                   if event.get("type") == "conversation.item.create"
                   and (event.get("item") or {}).get("type") == "function_call_output"]
        self.assertEqual(len(outputs), 1)
        self.assertLessEqual(len(outputs[0]), providers.LIVE_TOOL_OUTPUT_MAX)
        self.assertEqual(outputs[0], compact_tool_output(raw))
        data = json.loads(outputs[0])
        self.assertTrue(data["ok"] and data["verified"])


class SpeedPlumbingTests(unittest.TestCase):
    def test_cua_act_defaults_to_balanced_and_spoken_speed_sticks(self) -> None:
        from voice_cua import tools

        tools.reset_session_state()
        self.assertEqual(tools.session_speed(), "balanced")
        seen = []

        class Backend:
            def act(self, app, arguments):
                seen.append(arguments.get("speed"))
                return {"ok": True, "verified": True, "app": app}

        with patch("voice_cua.tools.get_backend", return_value=Backend()), \
                patch("voice_cua.tools.island_publish"):
            tools._cua_act({"app": "Calculator", "label": "1", "expect": "1"})
        self.assertEqual(seen, ["balanced"])

        session, _ = _grok_session()
        with patch("voice_cua.live_session.island_publish"):
            session._dispatch_event({
                "type": "conversation.item.input_audio_transcription.completed",
                "transcript": "go faster", "item_id": "spd",
            })
        self.assertEqual(tools.session_speed(), "fast")
        with patch("voice_cua.tools.get_backend", return_value=Backend()), \
                patch("voice_cua.tools.island_publish"):
            tools._cua_act({"app": "Calculator", "label": "2", "expect": "2"})
        self.assertEqual(seen[-1], "fast")
        tools.reset_session_state()


if __name__ == "__main__":
    unittest.main()
