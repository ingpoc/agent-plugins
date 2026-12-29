"""Compact status through the bin/acu launcher."""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PLUGIN = Path(__file__).resolve().parents[3]

# Captured from the installed 0.2.172 app.
STATUS = json.loads("{\"build\":\"2356\",\"bundleId\":\"com.ingpoc.cua-service\",\"claude_desktop\":{\"attached_pid\":null,\"chat_tab_active\":false,\"last_read_at\":null,\"manual_accessibility\":{\"attempts\":0,\"last_error\":null,\"set\":false},\"model_picker_seen\":false,\"row_count\":0,\"rows_by_status\":{\"done\":0,\"error\":0,\"idle\":0,\"needs_you\":0,\"working\":0},\"stop_button_visible\":false},\"island\":{\"expires_at\":\"2027-01-12T07:57:14Z\",\"handle\":\"example\",\"live\":{\"panel_frame\":{\"height\":320,\"width\":640,\"x\":960,\"y\":1120},\"panel_visible\":true,\"state\":\"unlocked\"},\"provider\":\"x\",\"state\":\"unlocked\"},\"ok\":true,\"path\":\"/Applications/Agent Computer Use.app\",\"permissions\":{\"accessibility\":true,\"microphone\":\"granted\",\"screen_recording\":true},\"running\":true,\"version\":\"0.2.172\"}")

FAKE_SERVICE = """
import json, os, sys
from pathlib import Path
with open(os.environ["ACU_TEST_CALLS"], "a") as f:
    print(json.dumps(sys.argv[1:]), file=f)
f = json.loads(Path(os.environ["ACU_TEST_STATUS"]).read_text())
sys.stdout.write(f["stdout"])
sys.stderr.write(f.get("stderr", ""))
sys.exit(f.get("exit", 0))
"""


class CompactStatusTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.plugin = self.root / "plugin with spaces"
        (self.plugin / "bin").mkdir(parents=True)
        self.app = self.root / "Applications/Agent Computer Use.app/Contents/MacOS/CUAService"
        self.app.parent.mkdir(parents=True)
        self.fixture = self.root / "status.json"
        self.calls = self.root / "calls"
        tools = self.root / "tools"
        tools.mkdir()
        self.write_exec(tools / "PlistBuddy", chr(10).join(["#!/bin/sh", "echo com.ingpoc.cua-service", ""]))
        self.write_exec(tools / "mdfind", chr(10).join(["#!/bin/sh", "exit 0", ""]))
        source = (PLUGIN / "bin/acu").read_text()
        source = source.replace('"/Applications/Agent Computer Use.app"', '"' + str(self.app.parents[2]) + '"')
        source = source.replace("/usr/libexec/PlistBuddy", '"' + str(tools / "PlistBuddy") + '"')
        self.launcher = self.plugin / "bin/acu"
        self.write_exec(self.launcher, source)
        self.write_exec(self.app, "#!" + sys.executable + chr(10) + FAKE_SERVICE)
        self.env = dict(os.environ, HOME=str(self.root / "home"),
                        PATH=str(tools) + os.pathsep + os.environ.get("PATH", ""),
                        AGENT_COMPUTER_USE_PYTHON=sys.executable,
                        ACU_TEST_CALLS=str(self.calls), ACU_TEST_STATUS=str(self.fixture))
        self.set_status(STATUS)

    @staticmethod
    def write_exec(path, text):
        path.write_text(text)
        path.chmod(0o755)

    def set_status(self, status, raw=None, code=0, stderr=""):
        text = json.dumps(status) + chr(10) if raw is None else raw
        self.fixture.write_text(json.dumps({"stdout": text, "exit": code, "stderr": stderr}))
        (self.plugin / "plugin.json").write_text(json.dumps({"version": "0.2.172"}))

    def run_cli(self, *args):
        return subprocess.run([str(self.launcher), *args], cwd=self.root, env=self.env,
                              capture_output=True, text=True, timeout=20)

    def compact(self, code):
        p = self.run_cli("status", "--short")
        self.assertEqual(p.returncode, code, p.stdout + p.stderr)
        self.assertEqual(len(p.stdout.splitlines()), 1, p.stdout + p.stderr)
        self.assertEqual(p.stderr, "")
        return p.stdout.strip()

    def test_ready_summary_and_version_mismatch(self):
        self.assertEqual(self.compact(0), "ACU 0.2.172 ready")
        self.assertEqual(json.loads(self.calls.read_text()), ["status", "--json"])
        (self.plugin / "plugin.json").write_text(json.dumps({"version": "0.2.174"}))
        self.assertEqual(self.compact(0), "ACU 0.2.172 ready; plugin 0.2.174 differs from app")

    def test_microphone_only_affects_samantha(self):
        s = copy.deepcopy(STATUS)
        s["permissions"]["microphone"] = "denied"
        s["ok"] = False
        self.set_status(s)
        self.assertEqual(self.compact(0), "ACU 0.2.172 ready; microphone denied (Samantha only)")

    def test_stopped_service_and_missing_permissions_fail_closed(self):
        s = copy.deepcopy(STATUS)
        s["running"] = False
        s["permissions"]["accessibility"] = False
        del s["permissions"]["screen_recording"]
        s["ok"] = False
        self.set_status(s)
        out = self.compact(1)
        self.assertIn("not ready", out)
        self.assertIn("service stopped; ask owner to open Agent Computer Use.app", out)
        self.assertIn("missing Accessibility, Screen Recording", out)
        self.assertIn("ACU Settings > Computer Use", out)
        self.assertIn("only when authorized and safe", out)
        self.assertEqual(self.calls.read_text().splitlines(), [json.dumps(["status", "--json"])])

    def test_unreadable_status_fails(self):
        for raw in ("", "not json", "[]", "{}", '{"running":true,"version":"0.2.172","permissions":null}'):
            with self.subTest(raw=raw):
                self.set_status(None, raw=raw)
                self.assertEqual(self.compact(1), "ACU not ready: invalid status JSON")
        self.set_status(None, raw="", code=2, stderr=chr(10).join(["status failed", "unavailable"]))
        self.assertEqual(self.compact(1), "ACU not ready: status failed unavailable")

    def test_existing_json_commands_and_invalid_arguments(self):
        for args in ((), ("status",), ("status", "--json"), ("--json",)):
            with self.subTest(args=args):
                p = self.run_cli(*args)
                self.assertEqual(p.returncode, 0, p.stderr)
                payload = json.loads(p.stdout)
                for key, value in STATUS.items():
                    self.assertEqual(payload[key], value)
                self.assertIsInstance(payload["services"], list)
        self.calls.unlink()
        p = self.run_cli("status", "--short", "--json")
        self.assertEqual(p.returncode, 64)
        self.assertFalse(self.calls.exists())

    def test_missing_app(self):
        self.app.unlink()
        p = self.run_cli("status", "--short")
        self.assertEqual(p.returncode, 127)
        self.assertIn("was not found", p.stderr)
        self.assertFalse(self.calls.exists())

    def test_quickstart_links_and_action_match_mcp_schema(self):
        sys.path.insert(0, str(PLUGIN / "skills/macos-cua/scripts"))
        try:
            import compact_mcp
            tools = {t["name"]: t for t in compact_mcp.tool_schemas()}
        finally:
            sys.path.pop(0)
        readme = (PLUGIN / "README.md").read_text()
        self.assertIn("## Quickstart", readme)
        quick = readme.split("## Quickstart", 1)[1].split(chr(10) + "## ", 1)[0]
        fence = chr(96) * 3
        action = json.loads(quick.split(fence + "json", 1)[1].split(fence, 1)[0])
        schema = tools["act"]["inputSchema"]["properties"]
        self.assertTrue(set(action) <= set(schema))
        props = schema["steps"]["items"]["properties"]
        for step in action["steps"]:
            self.assertTrue(set(step) <= set(props))
            self.assertIn(step["op"], props["op"]["enum"])
        self.assertIn('"$PLUGIN/bin/acu" status --short', quick)
        for path in (PLUGIN / "AGENTS.md", PLUGIN / "skills/macos-cua/SKILL.md"):
            self.assertIn("README.md#quickstart", path.read_text())


if __name__ == "__main__":
    unittest.main()
