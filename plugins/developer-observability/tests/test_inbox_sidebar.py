"""Viewer sidebar counts and New vs Triage labels on the production HTTP path."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

from inbox_prod_helpers import ROOT, production_state

sys.path.insert(0, str(ROOT / "runtime"))
import viewer  # noqa: E402
from backend.unified_issues import build_inbox  # noqa: E402

try:
    import websocket
except ImportError:  # pragma: no cover - collection check installs websocket-client
    websocket = None


def _chrome():
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        path = shutil.which(name)
        if path:
            return path
    return None


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _Cdp:
    def __init__(self, url):
        self._ws = websocket.create_connection(url, timeout=10)
        self._id = 0

    def call(self, method, **params):
        self._id += 1
        self._ws.send(json.dumps({"id": self._id, "method": method, "params": params}))
        while True:
            message = json.loads(self._ws.recv())
            if message.get("id") == self._id:
                if "error" in message:
                    raise AssertionError(message["error"])
                return message.get("result", {})

    def eval(self, expression):
        result = self.call(
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=True,
        )
        if result.get("exceptionDetails"):
            raise AssertionError(result["exceptionDetails"])
        return result.get("result", {}).get("value")

    def close(self):
        self._ws.close()


def _tracker_row(key, status, first_seen):
    return {
        "id": key,
        "status": status,
        "first_seen_at": first_seen,
        "headline": key,
    }


class InboxSidebarTests(unittest.TestCase):
    def test_two_digit_counts_stay_on_one_line_and_new_is_not_triage(self):
        chrome = _chrome()
        self.assertIsNotNone(chrome, "Chrome is required to measure sidebar count layout")
        self.assertIsNotNone(websocket, "websocket-client is required to drive Chrome")

        now = datetime.now(timezone.utc)
        fresh = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        old = (now - timedelta(days=5)).isoformat().replace("+00:00", "Z")
        verifying = [
            _tracker_row(f"UI-{i:02d}", "verified_fixed", fresh if i < 7 else old)
            for i in range(15)
        ]
        recheck = [
            _tracker_row(f"RC-{i:02d}", "closed", fresh if i < 8 else old)
            for i in range(12)
        ]
        trackers = [{
            "project": "likeminded",
            "name": "pending",
            "written": fresh,
            "findings": verifying + recheck,
        }]

        with production_state([], trackers) as (root, path):
            config = root / "projects.json"
            config.write_text(json.dumps({
                "projects": {"likeminded": {"owners": ["owner:likeminded"]}},
            }))
            previous = os.environ.get("OBSERVABILITY_CONFIG")
            os.environ["OBSERVABILITY_CONFIG"] = str(config)
            self.addCleanup(lambda: os.environ.__setitem__("OBSERVABILITY_CONFIG", previous)
                            if previous is not None else os.environ.pop("OBSERVABILITY_CONFIG", None))

            page = build_inbox(
                state_dir=root, findings_path=path, config_path=config,
                project="likeminded", limit=100, format="full",
            )
            rows = page["rows"]
            new_n = sum(1 for row in rows if row["flag"] == "New")
            triage_n = sum(1 for row in rows if row["state"] in {"Active", "Needs decision"})
            verifying_n = sum(1 for row in rows if row["state"] == "Verifying")
            self.assertEqual(page["counts"]["new"]["value"], new_n)
            self.assertGreaterEqual(new_n, 10)
            self.assertEqual(triage_n, 0)
            self.assertGreaterEqual(verifying_n, 10)

            httpd, url = viewer.serve(
                "likeminded", port=_free_port(), state_dir=str(root),
                server_class=ThreadingHTTPServer,
            )
            thread = threading.Thread(target=httpd.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(httpd.shutdown)
            self.addCleanup(httpd.server_close)

            inbox_rows = []
            cursor = None
            inbox = None
            while True:
                query = "api/inbox?format=full&limit=100"
                if cursor:
                    query += f"&cursor={cursor}"
                inbox = json.loads(urlopen(url + query, timeout=5).read())
                inbox_rows.extend(inbox["rows"])
                cursor = (inbox.get("paging") or {}).get("cursor")
                if not cursor:
                    break
            visible = list(inbox_rows)
            hero = inbox.get("hero")
            if hero and not any(row["id"] == hero["id"] for row in visible):
                visible.append(hero)
            new_n = sum(1 for row in visible if row["flag"] == "New")
            triage_n = sum(1 for row in visible if row["state"] in {"Active", "Needs decision"})
            verifying_n = sum(1 for row in visible if row["state"] == "Verifying")
            recheck_n = sum(1 for row in visible if row["state"] == "Needs recheck")
            self.assertEqual(inbox["counts"]["new"]["value"], new_n)
            self.assertGreaterEqual(new_n, 10)
            self.assertEqual(triage_n, 0)
            self.assertGreaterEqual(verifying_n, 10)

            debug_port = _free_port()
            profile = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
            self.addCleanup(profile.cleanup)
            proc = subprocess.Popen(
                [
                    chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
                    f"--user-data-dir={profile.name}",
                    f"--remote-debugging-port={debug_port}",
                    "--window-size=1280,900",
                    "about:blank",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

            def _stop_chrome():
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
                time.sleep(0.2)

            self.addCleanup(_stop_chrome)
            ws_url = None
            deadline = time.time() + 10
            while time.time() < deadline:
                try:
                    targets = json.loads(urlopen(f"http://127.0.0.1:{debug_port}/json", timeout=1).read())
                    page_target = next(t for t in targets if t.get("type") == "page")
                    ws_url = page_target["webSocketDebuggerUrl"]
                    break
                except Exception:
                    time.sleep(0.1)
            self.assertIsNotNone(ws_url, "Chrome DevTools did not start")
            cdp = _Cdp(ws_url)
            self.addCleanup(cdp.close)
            cdp.call("Page.enable")
            cdp.call("Runtime.enable")
            cdp.call("Page.navigate", url=url)
            snapshot = None
            deadline = time.time() + 15
            while time.time() < deadline:
                snapshot = cdp.eval(
                    """(() => {
                      const items = [...document.querySelectorAll('.do-nav .nav-item[data-filt]')];
                      if (!items.length) return null;
                      const counts = Object.fromEntries(items.map(btn => {
                        const n = btn.querySelector('.n');
                        const box = n.getBoundingClientRect();
                        return [btn.dataset.filt, {
                          label: btn.childNodes[0].textContent.trim(),
                          count: n.textContent.trim(),
                          height: box.height,
                          width: box.width,
                          title: btn.getAttribute('title') || '',
                        }];
                      }));
                      const hint = document.querySelector('.nav-hint')?.textContent || '';
                      const status = document.querySelector('.view-pad[role=status]')?.textContent || '';
                      return {counts, hint, status};
                    })()"""
                )
                if snapshot and snapshot["counts"].get("new", {}).get("count"):
                    break
                time.sleep(0.2)
            self.assertIsNotNone(snapshot)
            counts = snapshot["counts"]
            self.assertEqual(counts["triage"]["count"], "0")
            self.assertEqual(counts["new"]["count"], str(new_n))
            self.assertEqual(counts["Verifying"]["count"], str(verifying_n))
            self.assertEqual(counts["all"]["count"], str(len(visible)))
            self.assertEqual(counts["Needs recheck"]["count"], str(recheck_n))

            one_line = counts["triage"]["height"]
            self.assertGreater(one_line, 0)
            for key in ("new", "all", "Verifying", "Needs recheck"):
                self.assertLess(
                    counts[key]["height"],
                    one_line * 1.6,
                    f"{key} count {counts[key]['count']} wrapped: {counts[key]}",
                )
                self.assertGreaterEqual(
                    counts[key]["width"],
                    one_line * 0.6,
                    f"{key} count {counts[key]['count']} is too narrow: {counts[key]}",
                )

            hint = snapshot["hint"]
            self.assertIn("Triage counts active issues", hint)
            self.assertIn("need a decision", hint)
            self.assertIn("first seen in the last 48 hours", hint)
            self.assertIn("any open state", hint)
            self.assertIn("recheck and verification", hint)
            self.assertIn("Active issues or ones that need a decision", counts["triage"]["title"])
            self.assertIn("First seen in the last 48 hours, in any open state", counts["new"]["title"])
            self.assertIn("No issues to triage in this snapshot.", snapshot["status"])
            self.assertIn(f"{new_n} first seen in the last 48 hours are outside triage.", snapshot["status"])

            cdp.eval("document.querySelector('[data-filt=new]').click()")
            new_view = None
            deadline = time.time() + 8
            while time.time() < deadline:
                new_view = cdp.eval(
                    """(() => ({
                      filt: document.querySelector('.do-nav .nav-item[aria-current=true]')?.dataset.filt,
                      rows: document.querySelectorAll('.do-row').length,
                    }))()"""
                )
                if new_view and new_view.get("filt") == "new" and new_view.get("rows"):
                    break
                time.sleep(0.2)
            self.assertEqual(new_view["filt"], "new")
            self.assertGreater(new_view["rows"], 0)


if __name__ == "__main__":
    unittest.main()
