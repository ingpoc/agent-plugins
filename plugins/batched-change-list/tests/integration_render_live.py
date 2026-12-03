"""Opt-in rendered viewer check; set BCL_COMET_RUNTIME to a Comet Control checkout."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid

INTEGRATION_REQUIRES = "BCL_COMET_RUNTIME pointing to a working Comet Control runtime"
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class RenderedViewerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        runtime = os.environ.get("BCL_COMET_RUNTIME")
        if not runtime or not (Path(runtime) / "skills/comet-control/scripts/durable_lease_controller.py").is_file():
            raise AssertionError(f"integration suite needs {INTEGRATION_REQUIRES}")

    def test_navigation_font_and_mixed_lane_heading(self):
        skill = Path(__file__).resolve().parent.parent / "skills/batched-change-list"
        sys.path.insert(0, str(skill / "scripts"))
        spec = importlib.util.spec_from_file_location("bcl_render_live", skill / "scripts/render.py")
        renderer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(renderer)
        data = json.loads((skill / "examples/findings.json").read_text())
        data["tracking"] = {"plan": {"round": 1, "groups": [
            {"id": state, "finding_ids": ["ISSUE-01"], "status": state}
            for state in ("running", "review", "verified", "parked", "blocked", "failed")
        ]}}
        runtime = Path(os.environ["BCL_COMET_RUNTIME"])
        controller = runtime / "skills/comet-control/scripts/durable_lease_controller.py"
        with tempfile.TemporaryDirectory(prefix="bcl-render-live-") as directory:
            root = Path(directory)
            site = root / "site"
            site.mkdir()
            (site / "index.html").write_text(renderer.render(data, skill), encoding="utf-8")
            server = ThreadingHTTPServer(("127.0.0.1", 0), partial(SimpleHTTPRequestHandler, directory=str(site)))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            workdir = root / "lease"
            session = "bcl-render-" + uuid.uuid4().hex

            def invoke(*args):
                result = subprocess.run([sys.executable, str(controller), *args], cwd=runtime,
                                        text=True, capture_output=True, timeout=60)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                return json.loads(result.stdout)

            started = False
            try:
                start = invoke("start", "--session-id", session, "--label", "BCL render test",
                               "--url", f"http://127.0.0.1:{server.server_port}/",
                               "--workdir", str(workdir), "--ttl-seconds", "180")
                self.assertTrue(start.get("ok"), start)
                started = True
                actions = {"actions": [
                    {"type": "evaluate", "expression": "document.querySelector('.nav-mode')===null"},
                    {"type": "evaluate", "expression": "getComputedStyle(document.querySelector('nav a')).fontSize"},
                    {"type": "evaluate", "expression": "(()=>{const fold=document.querySelector('details.workflow-fold');fold.open=true;return document.querySelector('.plan-head').innerText})()"},
                    {"type": "evaluate", "expression": "(()=>{const bar=document.querySelector('.stage-bar');const step=bar.querySelector('.stage-step');const issue=document.getElementById('issue');const fold=document.querySelector('details.workflow-fold');const row=getComputedStyle(bar.querySelector('ol'));const box=bar.getBoundingClientRect();const labels=[...bar.querySelectorAll('.stage-step')].map(item=>item.textContent);return JSON.stringify({position:getComputedStyle(bar).position,font:getComputedStyle(step).fontSize,wrap:row.flexWrap,height:box.height,beforeIssue:(bar.compareDocumentPosition(issue)&Node.DOCUMENT_POSITION_FOLLOWING)!==0,foldAfter:(issue.compareDocumentPosition(fold)&Node.DOCUMENT_POSITION_FOLLOWING)!==0,inDetails:!!bar.closest('details'),current:bar.querySelector('[aria-current=step]').textContent,labels})})()"},
                ]}
                response = invoke("send", "--workdir", str(workdir), "--timeout", "30", json.dumps(actions))["response"]
                self.assertTrue(response.get("success"), response)
                single_app, font, heading, stage_bar = [item["result"] for item in response["results"]]
                with self.subTest("navigation text"):
                    self.assertTrue(single_app, "a single-app list has no plugin grouping control")
                    self.assertGreaterEqual(float(font.removesuffix("px")), 16)
                with self.subTest("mixed lane heading"):
                    self.assertIn("2 open lanes", heading)
                    self.assertIn("4 settled", heading)
                with self.subTest("sticky stage bar"):
                    measured = json.loads(stage_bar)
                    self.assertEqual(measured["position"], "sticky")
                    self.assertGreaterEqual(float(measured["font"].removesuffix("px")), 16)
                    self.assertEqual(measured["wrap"], "nowrap")
                    self.assertLess(measured["height"], 80)
                    self.assertTrue(measured["beforeIssue"])
                    self.assertTrue(measured["foldAfter"])
                    self.assertFalse(measured["inDetails"])
                    self.assertEqual(measured["labels"], ["Collect", "Plan and fix", "Review", "Verify", "Merge", "Rollover"])
                    self.assertEqual(measured["current"], "Plan and fix")
            finally:
                try:
                    if started:
                        close = invoke("closeout", "--workdir", str(workdir))
                        self.assertTrue(close.get("response", {}).get("verified_absent"), close)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)
                    self.assertFalse(thread.is_alive(), "assert_no_leak: fixture server thread still running")
                    self.assertEqual(server.socket.fileno(), -1, "assert_no_leak: fixture socket still open")


if __name__ == "__main__":
    unittest.main()
