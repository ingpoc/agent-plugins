"""Health is service liveness; freshness is snapshot and per-source evidence age."""
from __future__ import annotations

import asyncio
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

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
from collector.cli import collect  # noqa: E402
import viewer  # noqa: E402


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class HealthFreshnessTests(unittest.TestCase):
    def setUp(self):
        # Keep scratch off /tmp so MCP redact does not rewrite the fix path to <tmp>.
        self.tmp = tempfile.TemporaryDirectory(prefix="do-health-", dir=str(Path.home()))
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.logs = self.home / "logs"
        self.out = self.home / "out"
        self.logs.mkdir()
        self.out.mkdir()
        self.config = self.home / "config.json"
        self.fresh = self.logs / "fresh.log"
        self.stale = self.logs / "stale.log"
        self.missing = self.logs / "missing.log"
        now = datetime.now(timezone.utc)
        stale_at = now - timedelta(days=3)
        self.fresh.write_text(f"{_iso(now)} ERROR fresh source synthetic failure\n")
        self.stale.write_text(f"{_iso(stale_at)} ERROR stale source synthetic failure\n")
        os.utime(self.stale, (stale_at.timestamp(), stale_at.timestamp()))
        self.config.write_text(json.dumps({
            "runtime": str(self.home / "data"),
            "decider_script": None,
            "collector": {"out": str(self.out), "known_sources": False, "sources": []},
            "projects": {"demo": {"owners": ["owner:demo"]}},
        }))
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "OBSERVABILITY_HOME": str(self.home),
            "OBSERVABILITY_CONFIG": str(self.config),
            "BCL_STATE_DIR": str(self.home / "bcl"),
            "DEVOBS_VIEWER_STATE": str(self.home / "viewer-state"),
            "DEVOBS_SKIP_LAUNCHCTL": "1",
        }
        (self.home / "bcl").mkdir()
        (self.home / "viewer-state").mkdir()
        self._collect()

    def _collect(self):
        previous = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        try:
            collect(
                [
                    {"type": "textlog", "path": str(self.fresh), "project": "demo"},
                    {"type": "textlog", "path": str(self.stale), "project": "demo"},
                    {"type": "textlog", "path": str(self.missing), "project": "demo"},
                ],
                self.out,
                prune_expired=False,
            )
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def _sources(self, payload):
        return {row["source"]: row for row in payload["freshness"]["sources"]}

    def test_http_health_separates_liveness_from_source_freshness(self):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        previous = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        httpd = None
        try:
            httpd, url = viewer.serve("demo", port=port, state_dir=str(self.home / "viewer-state"),
                                      server_class=ThreadingHTTPServer)
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            health = json.loads(urlopen(url.rstrip("/") + "/api/health", timeout=5).read().decode())
        finally:
            if httpd is not None:
                httpd.shutdown()
                httpd.server_close()
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

        self.assertTrue(health["ok"])
        self.assertTrue(health["liveness"]["ok"])
        self.assertEqual(health["liveness"]["viewer"], "up")
        self.assertEqual(health["freshness"]["snapshot"], "fresh")
        sources = self._sources(health)
        self.assertEqual(sources["demo:fresh.log"]["status"], "fresh")
        self.assertEqual(sources["demo:stale.log"]["status"], "stale")
        self.assertGreaterEqual(sources["demo:stale.log"]["age_seconds"], 2 * 86400)
        self.assertEqual(sources["demo:missing.log"]["status"], "missing")
        self.assertIsNone(sources["demo:missing.log"]["age_seconds"])
        self.assertIn("do not mean findings or sources are fresh", health["note"])

    def test_mcp_health_and_diagnose_keep_missing_source_actionable(self):
        asyncio.run(self._exercise_mcp())

    async def _exercise_mcp(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "runtime/server.py")],
            env=self.env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                health = await client.call_tool("observability_health", {})
                self.assertFalse(health.is_error)
                payload = health.structured_content
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["liveness"]["mcp"], "up")
                self.assertEqual(payload["freshness"]["snapshot"], "fresh")
                sources = self._sources(payload)
                self.assertEqual(sources["demo:fresh.log"]["status"], "fresh")
                self.assertEqual(sources["demo:stale.log"]["status"], "stale")
                self.assertEqual(sources["demo:missing.log"]["status"], "missing")

                brief = await client.call_tool("observability_diagnose", {"project_id": "demo", "top": 5})
                self.assertFalse(brief.is_error)
                self.assertEqual(brief.structured_content["freshness"], "fresh")
                digest = " ".join(brief.structured_content["brief"]["digest"])
                self.assertIn("demo:missing.log", digest)
                self.assertIn("missing source", digest)
                self.assertIn("file not found", digest)

                issue_id = next(
                    row["issue_id"] for row in brief.structured_content["brief"]["top_failures"]
                    if row["source"] == "demo:missing.log"
                )
                inspected = await client.call_tool("observability_diagnose", {
                    "project_id": "demo",
                    "issue_ids": [issue_id],
                    "snapshot_id": brief.structured_content["snapshot_id"],
                })
                self.assertFalse(inspected.is_error)
                detail = inspected.structured_content["issues"][0]
                text = json.dumps(detail)
                self.assertIn("missing.log", text)
                self.assertIn("file not found", text)
                self.assertIn("bin/developer-observability collect --source", text)
                self.assertIn("textlog:", text)

    def _shift_snapshot(self, delta):
        path = self.out / "findings.json"
        document = json.loads(path.read_text())
        generated = datetime.fromisoformat(document["generated_at"].replace("Z", "+00:00")) + delta
        document["generated_at"] = _iso(generated)
        for item in (document.get("coverage_details") or {}).values():
            stamp = item.get("last_event_at") if isinstance(item, dict) else None
            if isinstance(stamp, str) and stamp not in ("", "unknown"):
                item["last_event_at"] = _iso(datetime.fromisoformat(stamp.replace("Z", "+00:00")) + delta)
        path.write_text(json.dumps(document))
        return document

    def _http(self, path):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        previous = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        httpd = None
        try:
            httpd, url = viewer.serve("demo", port=port, state_dir=str(self.home / "viewer-state"),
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

    def _api(self):
        previous = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        try:
            from backend.observability_api import ObservabilityAPI
            return ObservabilityAPI(self.home / "data", {"demo": {"owners": ["owner:demo"]}},
                                    None, True, self.out)
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value

    def test_fresh_collect_stays_fresh_on_every_read_path(self):
        health = self._http("/api/health")
        self.assertEqual(health["freshness"]["snapshot"], "fresh")
        self.assertEqual(self._sources(health)["demo:fresh.log"]["status"], "fresh")
        api = self._api()
        self.assertEqual(api.projects()["freshness"], "fresh")
        self.assertEqual(api.diagnose("demo")["freshness"], "fresh")
        projects = self._http("/api/projects")
        self.assertEqual(projects["freshness"], "fresh")

    def test_source_aged_two_days_is_stale_at_read_time(self):
        self._shift_snapshot(timedelta(days=-2))
        health = self._http("/api/health")
        source = self._sources(health)["demo:fresh.log"]
        self.assertEqual(source["status"], "stale")
        self.assertGreaterEqual(source["age_seconds"], 2 * 86400 - 5)
        api = self._api()
        projects = api.projects(include_coverage=True)
        diagnose = api.diagnose("demo", include_coverage=True)
        self.assertEqual(projects["freshness"], "stale")
        self.assertEqual(diagnose["freshness"], "stale")
        self.assertEqual(projects["coverage_details"]["demo:fresh.log"]["status"], "stale")
        self.assertEqual(diagnose["coverage_details"]["demo:fresh.log"]["status"], "stale")
        self.assertGreaterEqual(projects["coverage_details"]["demo:fresh.log"]["age_seconds"], 2 * 86400 - 5)
        inbox = self._http("/api/inbox?project=demo")
        inbox_sources = {row["source"]: row for row in inbox.get("coverage", {}).get("sources", [])}
        self.assertIn("demo:fresh.log", inbox_sources)
        self.assertEqual(inbox_sources["demo:fresh.log"]["status"], "stale")
        self.assertTrue(inbox["coverage"]["stale"])
        asyncio.run(self._assert_mcp_source_stale())

    async def _assert_mcp_source_stale(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "runtime/server.py")],
            env=self.env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                health = await client.call_tool("observability_health", {})
                source = self._sources(health.structured_content)["demo:fresh.log"]
                self.assertEqual(source["status"], "stale")
                brief = await client.call_tool("observability_diagnose", {"project_id": "demo", "top": 5})
                self.assertEqual(brief.structured_content["freshness"], "stale")
                projects = await client.call_tool("observability_projects", {"include_coverage": True})
                self.assertEqual(projects.structured_content["freshness"], "stale")
                self.assertEqual(projects.structured_content["coverage_details"]["demo:fresh.log"]["status"], "stale")

    def test_future_snapshot_is_unknown_everywhere(self):
        self._shift_snapshot(timedelta(days=2))
        health = self._http("/api/health")
        self.assertEqual(health["freshness"]["snapshot"], "unknown")
        self.assertEqual(health["freshness"]["reason"], "future_timestamp")
        self.assertLess(health["freshness"]["age_seconds"], 0)
        source = self._sources(health)["demo:fresh.log"]
        self.assertEqual(source["status"], "unknown")
        self.assertEqual(source["reason"], "future_timestamp")
        self.assertLess(source["age_seconds"], 0)
        api = self._api()
        for payload in (api.projects(include_coverage=True), api.diagnose("demo", include_coverage=True),
                        self._http("/api/projects?include_coverage=true")):
            self.assertEqual(payload["freshness"], "unknown")
            self.assertEqual(payload["freshness_reason"], "future_timestamp")
            self.assertLess(payload["age_seconds"], 0)
            detail = payload["coverage_details"]["demo:fresh.log"]
            self.assertEqual(detail["status"], "unknown")
            self.assertEqual(detail["reason"], "future_timestamp")
            self.assertLess(detail["age_seconds"], 0)
        asyncio.run(self._assert_mcp_future_unknown())

    async def _assert_mcp_future_unknown(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "runtime/server.py")],
            env=self.env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                health = (await client.call_tool("observability_health", {})).structured_content
                self.assertEqual(health["freshness"]["snapshot"], "unknown")
                self.assertEqual(health["freshness"]["reason"], "future_timestamp")
                self.assertLess(health["freshness"]["age_seconds"], 0)
                brief = (await client.call_tool("observability_diagnose", {"project_id": "demo"})).structured_content
                self.assertEqual(brief["freshness"], "unknown")
                self.assertEqual(brief["freshness_reason"], "future_timestamp")
                projects = (await client.call_tool("observability_projects", {})).structured_content
                self.assertEqual(projects["freshness"], "unknown")
                self.assertEqual(projects["freshness_reason"], "future_timestamp")

    def test_missing_finding_names_source_reason_and_fix_command(self):
        findings = json.loads((self.out / "findings.json").read_text())["findings"]
        missing = [row for row in findings if row.get("error_class") == "collector_failure"]
        self.assertEqual(len(missing), 1)
        row = missing[0]
        command = (
            "bin/developer-observability collect --source "
            f"textlog:{self.missing}:demo"
        )
        self.assertIn("demo:missing.log", row["headline"])
        self.assertIn("file not found", row["headline"])
        self.assertIn(str(self.missing), row["fix"])
        self.assertIn(command, row["fix"])
        self.assertIn("Missing source", row["what_happened"])


if __name__ == "__main__":
    unittest.main()
