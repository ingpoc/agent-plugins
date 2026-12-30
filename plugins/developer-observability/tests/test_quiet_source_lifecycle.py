"""Missing → quiet → fresh → stale → unknown must agree on every production reader."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import socket
import subprocess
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
import viewer  # noqa: E402

SOURCE = "demo:missing.log"


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class QuietSourceLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="do-quiet-", dir=str(Path.home()))
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        self.logs = self.home / "logs"
        self.out = self.home / "out"
        self.logs.mkdir()
        self.out.mkdir()
        (self.home / "data").mkdir()
        (self.home / "bcl").mkdir()
        (self.home / "viewer").mkdir()
        self.log = self.logs / "missing.log"
        self.config = self.home / "config.json"
        self.config.write_text(json.dumps({
            "runtime": str(self.home / "data"),
            "decider_script": None,
            "collector": {"out": str(self.out), "known_sources": False, "sources": [
                {"type": "textlog", "path": str(self.log), "project": "demo"},
            ]},
            "projects": {"demo": {"owners": ["owner:demo"]}},
        }))
        self.env = {
            **{key: value for key, value in os.environ.items() if key != "DEVOBS_FINDINGS_JSON"},
            "HOME": str(self.home),
            "OBSERVABILITY_HOME": str(self.home),
            "OBSERVABILITY_CONFIG": str(self.config),
            "BCL_STATE_DIR": str(self.home / "bcl"),
            "DEVOBS_VIEWER_STATE": str(self.home / "viewer"),
            "DEVOBS_SKIP_LAUNCHCTL": "1",
            "OBSERVABILITY_PYTHON": sys.executable,
        }

    def _cli_collect(self):
        run = subprocess.run(
            [str(ROOT / "bin/developer-observability"), "collect", "--no-known", "--json",
             "--no-prune", "--out", str(self.out), "--config", str(self.config)],
            env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(run.returncode, 0, run.stderr or run.stdout)

    def _http(self, path):
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        previous = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        os.environ.pop("DEVOBS_FINDINGS_JSON", None)
        httpd = None
        try:
            httpd, url = viewer.serve("demo", port=port, state_dir=str(self.home / "viewer"),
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

    def _mcp(self):
        return asyncio.run(self._mcp_payloads())

    async def _mcp_payloads(self):
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(ROOT / "runtime/server.py")],
            env=self.env,
        )
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                health = await client.call_tool("observability_health", {})
                diagnose = await client.call_tool("observability_diagnose", {
                    "project_id": "demo", "include_coverage": True, "top": 5,
                })
                projects = await client.call_tool("observability_projects", {"include_coverage": True})
                inbox = await client.call_tool("observability_inbox", {
                    "project_id": "demo", "format": "full", "limit": 20,
                })
                self.assertFalse(health.is_error)
                self.assertFalse(diagnose.is_error)
                self.assertFalse(projects.is_error)
                self.assertFalse(inbox.is_error)
                return (health.structured_content, diagnose.structured_content,
                        projects.structured_content, inbox.structured_content)

    def _shift(self, delta):
        path = self.out / "findings.json"
        document = json.loads(path.read_text())
        generated = datetime.fromisoformat(document["generated_at"].replace("Z", "+00:00")) + delta
        document["generated_at"] = _iso(generated)
        for item in (document.get("coverage_details") or {}).values():
            if not isinstance(item, dict):
                continue
            for key in ("last_event_at", "last_received_at", "collector_heartbeat_at"):
                stamp = item.get(key)
                if isinstance(stamp, str) and stamp not in ("", "unknown"):
                    item[key] = _iso(datetime.fromisoformat(stamp.replace("Z", "+00:00")) + delta)
        path.write_text(json.dumps(document))

    def _gap_sources(self, gaps):
        names = []
        for item in gaps or []:
            if isinstance(item, dict) and item.get("source"):
                names.append(item["source"])
            elif isinstance(item, str):
                names.append(item)
        return names

    def _assert_views(self, expected, *, missing_finding, expect_gap, reason=None):
        health = self._http("/api/health")
        inbox = self._http("/api/inbox?project=demo")
        projects = self._http("/api/projects?include_coverage=true")
        mcp_health, diagnose, mcp_projects, mcp_inbox = self._mcp()
        document = json.loads((self.out / "findings.json").read_text())
        findings = document.get("findings") or []
        missing_rows = [row for row in findings if "missing.log" in str(row.get("headline") or "")
                        or row.get("error_class") == "collector_failure"]
        if missing_finding:
            self.assertTrue(missing_rows)
        else:
            self.assertEqual(missing_rows, [])

        health_sources = {row["source"]: row for row in health["freshness"]["sources"]}
        mcp_health_sources = {row["source"]: row for row in mcp_health["freshness"]["sources"]}
        inbox_sources = {row["source"]: row for row in inbox["coverage"]["sources"]}
        mcp_inbox_sources = {row["source"]: row for row in mcp_inbox["coverage"]["sources"]}
        ui_sources = {row["source"]: row for row in inbox["coverage"]["sources"]}

        views = {
            "health": health_sources[SOURCE]["status"],
            "mcp_health": mcp_health_sources[SOURCE]["status"],
            "inbox": inbox_sources[SOURCE]["status"],
            "mcp_inbox": mcp_inbox_sources[SOURCE]["status"],
            "ui": ui_sources[SOURCE]["status"],
            "projects": projects["coverage_details"][SOURCE]["status"],
            "mcp_projects": mcp_projects["coverage_details"][SOURCE]["status"],
            "diagnose": diagnose["coverage_details"][SOURCE]["status"],
        }
        for name, status in views.items():
            self.assertEqual(status, expected, f"{name} reported {status}, expected {expected}")

        if reason:
            self.assertEqual(health_sources[SOURCE]["reason"], reason)
            self.assertEqual(projects["coverage_details"][SOURCE]["reason"], reason)
            self.assertEqual(diagnose["coverage_details"][SOURCE]["reason"], reason)

        project_gaps = self._gap_sources(projects.get("coverage_gaps"))
        diagnose_gaps = self._gap_sources(diagnose.get("coverage_gaps"))
        mcp_project_gaps = self._gap_sources(mcp_projects.get("coverage_gaps"))
        ui_gaps = [row["source"] for row in inbox["coverage"]["sources"]
                   if row["status"] not in {"fresh", "quiet", "healthy_idle"}]
        if expect_gap:
            self.assertIn(SOURCE, project_gaps)
            self.assertIn(SOURCE, diagnose_gaps)
            self.assertIn(SOURCE, mcp_project_gaps)
            self.assertIn(SOURCE, ui_gaps)
            self.assertIn("missing.log", projects.get("coverage") or "")
        else:
            self.assertNotIn(SOURCE, project_gaps)
            self.assertNotIn(SOURCE, diagnose_gaps)
            self.assertNotIn(SOURCE, mcp_project_gaps)
            self.assertNotIn(SOURCE, ui_gaps)
            self.assertNotIn("missing.log unknown", projects.get("coverage") or "")
            self.assertNotIn("missing.log quiet", projects.get("coverage") or "")

        self.assertEqual(health["freshness"]["snapshot"], projects["freshness"])
        self.assertEqual(health["freshness"]["snapshot"], diagnose["freshness"])
        self.assertEqual(health["freshness"]["snapshot"], inbox["coverage"]["snapshot"])
        self.assertEqual(health["freshness"]["snapshot"], mcp_inbox["coverage"]["snapshot"])

    def test_lifecycle_missing_quiet_fresh_stale_unknown(self):
        self._cli_collect()
        self._assert_views("missing", missing_finding=True, expect_gap=True, reason="cannot_read")

        self.log.write_text("2026-12-29T15:00:00Z INFO service started\n")
        self._cli_collect()
        self._assert_views("quiet", missing_finding=False, expect_gap=False, reason="no_events")

        now = datetime.now(timezone.utc)
        self.log.write_text(f"{_iso(now)} ERROR boom\n")
        self._cli_collect()
        self._assert_views("fresh", missing_finding=False, expect_gap=False, reason="within_window")

        self._shift(timedelta(days=-2))
        self._assert_views("stale", missing_finding=False, expect_gap=True, reason="aged")

        self.log.write_text(f"{_iso(datetime.now(timezone.utc))} ERROR boom\n")
        self._cli_collect()
        self._shift(timedelta(days=2))
        self._assert_views("unknown", missing_finding=False, expect_gap=True, reason="future_timestamp")


if __name__ == "__main__":
    unittest.main()
