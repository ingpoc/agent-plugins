"""Health, inbox, projects and diagnose must read the same snapshot and freshness."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
from collector.cli import collect  # noqa: E402
import viewer  # noqa: E402


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _source_state(status):
    if status in {"fresh", "collected", "healthy_idle"}:
        return "fresh"
    return status


class InboxParityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="do-parity-", dir=str(Path.home()))
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.fixture = self.home / "fixture"
        self.logs = self.fixture / "logs"
        self.out = self.fixture / "out"
        self.logs.mkdir(parents=True)
        self.out.mkdir()
        (self.fixture / "data").mkdir()
        (self.fixture / "bcl").mkdir()
        (self.fixture / "viewer").mkdir()
        now = datetime.now(timezone.utc)
        self.fresh = self.logs / "fresh.log"
        self.fresh.write_text(f"{_iso(now)} ERROR demo failure\n")
        self.config = self.fixture / "config.json"
        self.config.write_text(json.dumps({
            "runtime": str(self.fixture / "data"),
            "decider_script": None,
            "collector": {"out": str(self.out), "known_sources": False, "sources": []},
            "projects": {"demo": {"owners": ["owner:demo"]}},
        }))
        self.env = {
            **{key: value for key, value in os.environ.items() if key != "DEVOBS_FINDINGS_JSON"},
            "HOME": str(self.home),
            "OBSERVABILITY_HOME": str(self.home),
            "OBSERVABILITY_CONFIG": str(self.config),
            "BCL_STATE_DIR": str(self.fixture / "bcl"),
            "DEVOBS_VIEWER_STATE": str(self.fixture / "viewer"),
            "DEVOBS_SKIP_LAUNCHCTL": "1",
        }
        self._collect()

    def _collect(self):
        previous = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        os.environ.pop("DEVOBS_FINDINGS_JSON", None)
        try:
            collect([{"type": "textlog", "path": str(self.fresh), "project": "demo"}],
                    self.out, prune_expired=False)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def _shift(self, delta):
        path = self.out / "findings.json"
        document = json.loads(path.read_text())
        generated = datetime.fromisoformat(document["generated_at"].replace("Z", "+00:00")) + delta
        document["generated_at"] = _iso(generated)
        for item in (document.get("coverage_details") or {}).values():
            stamp = item.get("last_event_at") if isinstance(item, dict) else None
            if isinstance(stamp, str) and stamp not in ("", "unknown"):
                item["last_event_at"] = _iso(datetime.fromisoformat(stamp.replace("Z", "+00:00")) + delta)
        path.write_text(json.dumps(document))

    def _http(self, path, env):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        previous = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        httpd = None
        try:
            httpd, url = viewer.serve("demo", port=port, state_dir=str(self.fixture / "viewer"),
                                      server_class=ThreadingHTTPServer)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            return json.loads(urlopen(url.rstrip("/") + path, timeout=5).read().decode())
        finally:
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def _diagnose(self, env):
        previous = {key: os.environ.get(key) for key in env}
        os.environ.update(env)
        try:
            import server as module
            return module.backend().diagnose("demo", include_coverage=True)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def _assert_parity(self, env, snapshot, source):
        health = self._http("/api/health", env)
        inbox = self._http("/api/inbox?project=demo", env)
        projects = self._http("/api/projects?include_coverage=true", env)
        diagnose = self._diagnose(env)

        health_sources = {row["source"]: row for row in health["freshness"]["sources"]}
        inbox_sources = {row["source"]: row for row in inbox["coverage"]["sources"]}
        self.assertIn("demo:fresh.log", health_sources)
        self.assertIn("demo:fresh.log", inbox_sources)
        self.assertIn("demo:fresh.log", projects["coverage_details"])
        self.assertIn("demo:fresh.log", diagnose["coverage_details"])

        self.assertEqual(health["freshness"]["snapshot"], snapshot)
        self.assertEqual(projects["freshness"], snapshot)
        self.assertEqual(diagnose["freshness"], snapshot)
        self.assertEqual(inbox["coverage"]["snapshot"], snapshot)

        self.assertEqual(_source_state(health_sources["demo:fresh.log"]["status"]), source)
        self.assertEqual(_source_state(inbox_sources["demo:fresh.log"]["status"]), source)
        self.assertEqual(_source_state(projects["coverage_details"]["demo:fresh.log"]["status"]), source)
        self.assertEqual(_source_state(diagnose["coverage_details"]["demo:fresh.log"]["status"]), source)

        project_count = next(row["issue_count"] for row in projects["projects"] if row["project_id"] == "demo")
        diagnose_count = diagnose["brief"]["counts"]["total"]
        inbox_count = inbox["counts"]["new"]["value"]
        self.assertGreater(project_count, 0)
        self.assertEqual(project_count, diagnose_count)
        self.assertEqual(project_count, inbox_count)

        if snapshot == "unknown":
            self.assertEqual(health["freshness"]["reason"], "future_timestamp")
            self.assertEqual(projects["freshness_reason"], "future_timestamp")
            self.assertEqual(diagnose["freshness_reason"], "future_timestamp")
            self.assertEqual(inbox["coverage"]["reason"], "future_timestamp")
            self.assertNotIn("last_collection_at", inbox["coverage"])
            self.assertTrue(inbox["coverage"]["stale"])
        if snapshot == "stale":
            self.assertTrue(inbox["coverage"]["stale"])
        if snapshot == "fresh":
            self.assertFalse(inbox["coverage"]["stale"])
        return inbox_count

    def _run_cases(self, env):
        self._collect()
        self._assert_parity(env, "fresh", "fresh")
        self._shift(timedelta(days=-2))
        self._assert_parity(env, "stale", "stale")
        self._collect()
        self._shift(timedelta(days=2))
        self._assert_parity(env, "unknown", "unknown")

    def test_parity_with_config_collector_out_and_no_findings_env(self):
        env = dict(self.env)
        env.pop("DEVOBS_FINDINGS_JSON", None)
        self._run_cases(env)

    def test_parity_with_explicit_findings_json_env(self):
        env = dict(self.env)
        env["DEVOBS_FINDINGS_JSON"] = str(self.out / "findings.json")
        self._run_cases(env)

    def test_future_collection_stamp_is_unknown_on_inbox_snapshot(self):
        env = dict(self.env)
        env["DEVOBS_FINDINGS_JSON"] = str(self.out / "findings.json")
        self._shift(timedelta(days=2))
        inbox = self._http("/api/inbox?project=demo", env)
        health = self._http("/api/health", env)
        self.assertEqual(health["freshness"]["snapshot"], "unknown")
        self.assertEqual(health["freshness"]["reason"], "future_timestamp")
        self.assertEqual(inbox["coverage"]["snapshot"], "unknown")
        self.assertEqual(inbox["coverage"]["reason"], "future_timestamp")
        self.assertNotIn("last_collection_at", inbox["coverage"])
        self.assertTrue(inbox["coverage"]["stale"])


if __name__ == "__main__":
    unittest.main()
