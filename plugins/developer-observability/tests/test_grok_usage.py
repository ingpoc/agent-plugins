"""Grok job tokens come from `grok usage`, per job and per round. Unknown fields stay not_reported."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
from unittest import mock
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
from collector import grok_usage  # noqa: E402

LAUNCHER = ROOT / "bin" / "developer-observability"
SID = "01a1a539-2d57-7440-b3ef-71915b6f0e8b"
BOT = "01b2c3d4-e5f6-7890-abcd-ef1234567890"
FAIL = "01c3d4e5-f6a7-8901-bcde-f12345678901"
NR = "not_reported"


def ledger(total=120, turns=True, **session):
    body = {
        "inputTokens": 100,
        "cachedReadTokens": 30,
        "cacheCreationTokens": 10,
        "outputTokens": 20,
        "reasoningTokens": 5,
        "totalTokens": total,
        "costUsdTicks": 583800000,
        "primaryModelId": "grok-4.7-build",
        "modelUsage": {"grok-4.7-build": {"inputTokens": 99999}},
    }
    body.update(session)
    payload = {"sessionId": SID, "updatedAt": "2026-12-02T03:00:00Z", "session": body}
    if turns:
        payload["turns"] = [{
            "turnNumber": 1,
            "endedAt": "2026-12-02T02:00:00Z",
            "inputTokens": 40,
            "cachedReadTokens": 10,
            "cacheCreationTokens": 0,
            "outputTokens": 8,
            "reasoningTokens": 2,
            "totalTokens": 48,
            "costUsdTicks": 100000000,
            "modelUsage": {"ignored": True},
        }]
    return payload


class NormalizeTests(unittest.TestCase):
    def test_job_total_is_the_session_and_the_round_is_the_turn(self):
        job = grok_usage.normalize(ledger())
        self.assertEqual(job["product"], "grok-build")
        self.assertEqual(job["model"], "grok-4.7-build")
        self.assertEqual(job["model_version"], NR)
        self.assertEqual(job["tokens_source"], "official")
        self.assertEqual(job["tokens"], {
            "uncached_input": 60, "cache_read": 30, "cache_write": 10,
            "output": 20, "reasoning": 5, "total": 120,
        })
        self.assertEqual(job["cost_usd_ticks"], 583800000)
        self.assertEqual(job["cost"], json.loads("0.05838"))
        self.assertEqual(job["cost_source"], "official")
        self.assertEqual(job["rounds_source"], "official")
        self.assertEqual(job["rounds"][0]["tokens"]["total"], 48)
        self.assertEqual(job["rounds"][0]["tokens"]["uncached_input"], 30)
        self.assertNotIn("modelUsage", json.dumps(job))
        self.assertEqual(job["tokens"]["total"], 120)

    def test_session_total_wins_when_turns_sum_to_something_else(self):
        payload = ledger(total=100, inputTokens=80, cachedReadTokens=0, cacheCreationTokens=0, outputTokens=20)
        payload["turns"] = [{
            "turnNumber": 1, "inputTokens": 30, "cachedReadTokens": 0, "cacheCreationTokens": 0,
            "outputTokens": 10, "reasoningTokens": 0, "totalTokens": 40,
        }]
        job = grok_usage.normalize(payload)
        self.assertEqual(job["tokens"]["total"], 100)
        self.assertEqual(job["rounds"][0]["tokens"]["total"], 40)

    def test_broken_identity_reports_nothing(self):
        job = grok_usage.normalize(ledger(total=50))
        self.assertEqual(job["tokens_source"], NR)
        self.assertEqual(set(job["tokens"].values()), {NR})

    def test_incomplete_usage_reports_nothing(self):
        payload = ledger()
        payload["usage_is_incomplete"] = True
        job = grok_usage.normalize(payload)
        self.assertEqual(job["tokens_source"], NR)
        self.assertEqual(job["rounds"], [])
        self.assertEqual(job["rounds_source"], NR)
        self.assertEqual(job["model"], "grok-4.7-build")

    def test_partial_cost_does_not_become_zero(self):
        payload = ledger()
        payload["session"]["cost_is_partial"] = True
        job = grok_usage.normalize(payload)
        self.assertEqual(job["tokens_source"], "official")
        self.assertEqual(job["cost"], NR)
        self.assertEqual(job["cost_source"], NR)
        self.assertEqual(job["cost_usd_ticks"], NR)

    def test_missing_cost_is_not_zero_and_zero_ticks_are_zero(self):
        payload = ledger()
        del payload["session"]["costUsdTicks"]
        self.assertEqual(grok_usage.normalize(payload)["cost"], NR)
        payload["session"]["costUsdTicks"] = 0
        job = grok_usage.normalize(payload)
        self.assertEqual((job["cost"], job["cost_usd_ticks"], job["cost_source"]), (0, 0, "official"))

    def test_reasoning_above_output_is_not_reported_and_is_not_added(self):
        job = grok_usage.normalize(ledger(reasoningTokens=21))
        self.assertEqual(job["tokens"]["reasoning"], NR)
        self.assertEqual(job["tokens"]["total"], 120)
        self.assertEqual(job["tokens_source"], "official")

    def test_bool_and_model_usage_are_not_a_ledger(self):
        payload = ledger()
        payload["session"]["inputTokens"] = True
        job = grok_usage.normalize(payload)
        self.assertEqual(job["tokens_source"], NR)
        bare = {"sessionId": SID, "modelUsage": {"grok-4.7-build": {"inputTokens": 5, "outputTokens": 5, "totalTokens": 10}}}
        self.assertEqual(grok_usage.normalize(bare)["tokens_source"], NR)

    def test_headless_uncached_input_has_no_invented_rounds(self):
        payload = {
            "session_id": SID,
            "model": "grok-4.7-build",
            "total_cost_usd_ticks": 20000000000,
            "usage": {
                "input_tokens": 10,
                "cache_read_input_tokens": 4,
                "cache_creation_input_tokens": 6,
                "output_tokens": 3,
                "reasoning_tokens": 1,
                "total_tokens": 23,
            },
        }
        job = grok_usage.normalize(payload)
        self.assertEqual(job["tokens"]["uncached_input"], 10)
        self.assertEqual(job["tokens"]["total"], 23)
        self.assertEqual(job["product"], "grok-build")
        self.assertEqual(job["cost_usd_ticks"], 20000000000)
        self.assertEqual(job["cost"], 2)
        self.assertEqual(job["rounds"], [])
        self.assertEqual(job["rounds_source"], NR)

    def test_product_comes_from_the_model_or_an_explicit_label(self):
        payload = ledger()
        payload["session"]["primaryModelId"] = "grok-bot"
        self.assertEqual(grok_usage.normalize(payload)["product"], "grok-bot")
        payload["product"] = "grok-build"
        self.assertEqual(grok_usage.normalize(payload)["product"], "grok-build")
        unknown = ledger()
        unknown["session"]["primaryModelId"] = "grok-4.7"
        self.assertEqual(grok_usage.normalize(unknown)["product"], NR)
        self.assertEqual(grok_usage.normalize(unknown, product_default="grok-bot")["product"], "grok-bot")

    def test_bad_session_id_is_rejected(self):
        with self.assertRaises(ValueError):
            grok_usage.normalize({"sessionId": "../etc/passwd", "session": {}})

    def test_round_does_not_inherit_the_session_cost(self):
        payload = ledger()
        del payload["turns"][0]["costUsdTicks"]
        job = grok_usage.normalize(payload)
        self.assertEqual(job["cost_source"], "official")
        self.assertEqual(job["rounds"][0]["cost"], NR)


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "usage.sqlite3")

    def tearDown(self):
        self.tmp.cleanup()

    def test_permissions_and_product_are_kept_when_a_later_label_is_unknown(self):
        grok_usage.record_job(self.db, grok_usage.normalize(ledger()))
        mode = Path(self.db).stat().st_mode
        self.assertEqual(stat.S_IMODE(mode), 0o600)
        self.assertEqual(stat.S_IMODE(Path(self.db).parent.stat().st_mode), 0o700)
        grok_usage.record_job(self.db, grok_usage.unknown_job(SID))
        job = grok_usage.read_jobs(self.db, job_id=SID)["per_job"][0]
        self.assertEqual(job["product"], "grok-build")
        self.assertEqual(job["tokens_source"], NR)
        flat = grok_usage.read_jobs(self.db)["per_round"]
        self.assertEqual(flat, [])

    def test_sync_uses_the_command_and_ignores_the_planted_file(self):
        home = Path(self.tmp.name)
        planted = home / ".grok" / "sessions" / "%2Ftmp" / SID
        planted.mkdir(parents=True)
        (planted / "usage.json").write_text(json.dumps({
            "inputTokens": 1, "outputTokens": 1, "totalTokens": 2, "prompt": "SECRET",
        }))
        (home / ".grok" / "sessions" / "not-a-session").mkdir()
        # ~/.grokbot must not be watched on the Mini (Bot is a separate Linux box).
        bot = home / ".grokbot" / "sessions" / BOT
        bot.mkdir(parents=True)
        (bot / "summary.json").write_text("{}\n")
        failed = home / ".grok" / "sessions" / FAIL
        failed.mkdir()
        (failed / "summary.json").write_text('{"prompt":"SECRET"}\n')
        calls = []

        def runner(session_id):
            calls.append(session_id)
            if session_id == FAIL:
                return None
            return ledger()

        homes = grok_usage.default_homes(home)
        self.assertEqual([product for _, product in homes], ["grok-build"])
        grok_usage.sync_homes(self.db, homes, runner)
        self.assertEqual(sorted(calls), sorted([SID, FAIL]))
        self.assertNotIn(BOT, calls)
        rows = {job["job_id"]: job for job in grok_usage.read_jobs(self.db, limit=10)["per_job"]}
        self.assertEqual(rows[SID]["tokens"]["total"], 120)
        self.assertEqual(rows[FAIL]["product"], "grok-build")
        self.assertEqual(rows[FAIL]["tokens_source"], NR)
        self.assertNotIn("SECRET", Path(self.db).read_text(errors="ignore"))
        self.assertEqual(len(rows), 2)

    def test_ingest_grokbot_export_is_fixture_only_feed(self):
        fixture = ROOT / "tests" / "fixtures" / "grokbot-usage-day.json"
        recorded = grok_usage.ingest_grokbot_file(fixture, self.db)
        self.assertEqual(len(recorded), 1)
        job = recorded[0]
        self.assertEqual(job["product"], "grok-bot")
        self.assertEqual(job["feed"], "grok-bot-app-export")
        self.assertEqual(job["job_id"], "gb:demo-bot-1:morning-check:2026-12-12")
        self.assertEqual(job["kind"], "routine")
        self.assertEqual(job["tokens"]["total"], 130)
        self.assertEqual(job["tokens_source"], "official")
        rows = grok_usage.read_jobs(self.db, product="grok-bot")["per_job"]
        self.assertEqual([r["job_id"] for r in rows], [job["job_id"]])

    def test_a_mismatched_ledger_does_not_invent_the_other_job(self):
        def runner(session_id):
            payload = ledger()
            payload["sessionId"] = BOT
            return payload

        grok_usage.capture_session(self.db, SID, runner, product_default="grok-build")
        result = grok_usage.read_jobs(self.db)
        self.assertEqual([job["job_id"] for job in result["per_job"]], [SID])
        self.assertEqual(result["per_job"][0]["tokens_source"], NR)

    def test_hook_drops_the_prompt_and_still_prints_an_empty_object(self):
        seen = {}

        def runner(session_id):
            seen["id"] = session_id
            return ledger()

        raw = json.dumps({"session_id": SID, "prompt": "SECRET", "lastAssistantMessage": "SECRET"})
        job = grok_usage.hook_capture(raw, {"GROK_SESSION_ID": "ignored-because-stdin-wins"}, self.db, runner)
        self.assertEqual(seen["id"], SID)
        self.assertNotIn("SECRET", json.dumps(job))
        self.assertIsNone(grok_usage.hook_capture("", {}, self.db, runner))

    def test_launcher_sync_and_hook_against_a_fake_grok(self):
        home = Path(self.tmp.name)
        session = home / ".grok" / "sessions" / "bucket" / SID
        session.mkdir(parents=True)
        (session / "usage.json").write_text('{"inputTokens": 1, "prompt": "SECRET"}\n')
        script = home / "grok"
        ledger_path = home / "ledger.json"
        ledger_path.write_text(json.dumps(ledger()))
        script.write_text(f'#!/bin/sh\necho "$@" > "{home}/argv"\ncat "{ledger_path}"\nexit 0\n')
        script.chmod(0o755)
        env = {**os.environ, "OBSERVABILITY_HOME": str(home), "OBSERVABILITY_PYTHON": sys.executable,
               "GROK_BIN": str(script), "GROK_SESSION_ID": SID}
        env.pop("GROK_HOME", None)
        env.pop("GROK_BOT_HOME", None)
        sync = subprocess.run([str(LAUNCHER), "grok-usage", "--database", self.db, "--home", str(home)],
                              env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(sync.returncode, 0, sync.stderr)
        body = json.loads(sync.stdout)
        self.assertEqual(body["per_job"][0]["tokens"]["total"], 120)
        self.assertEqual((home / "argv").read_text().split(), ["usage", SID])
        self.assertNotIn("SECRET", sync.stdout)
        hook = subprocess.run([str(LAUNCHER), "grok-hook", "--database", self.db], env=env,
                              input=json.dumps({"prompt": "SECRET"}), capture_output=True, text=True, timeout=30)
        self.assertEqual(hook.returncode, 0, hook.stderr)
        self.assertEqual(hook.stdout, "{}\n")
        show = subprocess.run([str(LAUNCHER), "grok-usage", "show", "--database", self.db, "--job", SID],
                              env={**env, "GROK_BIN": str(home / "missing")}, capture_output=True, text=True, timeout=30)
        self.assertEqual(show.returncode, 0, show.stderr)
        self.assertFalse((home / "called").exists())
        self.assertEqual(json.loads(show.stdout)["per_round"][0]["round"], 1)


class UsageApiTests(unittest.TestCase):
    def test_usage_payload_reads_rows_and_does_not_call_grok(self):
        sys.path.insert(0, str(ROOT / "runtime" / "backend"))
        sys.path.insert(0, str(ROOT / "runtime"))
        import viewer
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            db = grok_usage.database_path(home)
            grok_usage.record_job(db, grok_usage.normalize(ledger()))
            marker = home / "called"
            script = home / "grok"
            script.write_text(f'#!/bin/sh\ntouch "{marker}"\nexit 1\n')
            script.chmod(0o755)
            previous = os.environ.get("OBSERVABILITY_HOME")
            os.environ["OBSERVABILITY_HOME"] = str(home)
            os.environ["GROK_BIN"] = str(script)
            try:
                with mock.patch("backend.round_view.build_round", side_effect=OSError("skip")):
                    series = viewer.usage_payload({})
            finally:
                if previous is None:
                    os.environ.pop("OBSERVABILITY_HOME", None)
                else:
                    os.environ["OBSERVABILITY_HOME"] = previous
                os.environ.pop("GROK_BIN", None)
            self.assertIn("per_job", series)
            self.assertEqual(series["grok"]["per_job"][0]["job_id"], SID)
            self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
