"""check-ledger-access.sh fail-closed unbound checks. Stdlib unittest."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "check-ledger-access.sh"
TOKEN = "access-check-token-must-not-leak"
MAC_DEFAULT = "gurusharan-mac-codex.taild2e98e.ts.net"


class _Trap(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length else b""
        self.server.seen.append((dict(self.headers.items()), body))
        payload = b'{"jsonrpc":"2.0","id":"health","result":{}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt: str, *args) -> None:
        return


class CheckLedgerAccessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Trap)
        self.httpd.seen = []
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def _run(self, home: Path, *args: str, extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        env = {"PATH": "/usr/bin:/bin", "HOME": str(home)}
        if extra:
            env.update(extra)
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=10,
        )

    def _assert_unbound(self, proc: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        payload = json.loads(proc.stderr)
        self.assertEqual(payload["ok"], False)
        self.assertEqual(payload["error"]["code"], "LEDGER_UNBOUND")
        self.assertEqual(payload["error"]["retryable"], False)
        self.assertNotIn(TOKEN, proc.stdout)
        self.assertNotIn(TOKEN, proc.stderr)
        self.assertNotIn(MAC_DEFAULT, proc.stdout)
        self.assertNotIn(MAC_DEFAULT, proc.stderr)
        self.assertNotIn("ok remote", proc.stdout)

    def test_unbound_token_only_is_unbound_without_network(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            proc = self._run(home, extra={"CONTEXT_LEDGER_MCP_TOKEN": TOKEN})
            self.assertFalse((home / ".context-ledger").exists())
        self._assert_unbound(proc)
        self.assertEqual(self.httpd.seen, [])

    def test_unbound_token_and_url_without_remote_flag_makes_no_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            proc = self._run(
                home,
                extra={
                    "CONTEXT_LEDGER_MCP_TOKEN": TOKEN,
                    "CONTEXT_LEDGER_MCP_URL": self.url,
                },
            )
            self.assertFalse((home / ".context-ledger").exists())
        self._assert_unbound(proc)
        self.assertEqual(self.httpd.seen, [])

    def test_explicit_remote_with_token_and_trap_url_succeeds_without_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            proc = self._run(
                home,
                "--remote",
                extra={
                    "CONTEXT_LEDGER_MCP_TOKEN": TOKEN,
                    "CONTEXT_LEDGER_MCP_URL": self.url,
                    "CONTEXT_LEDGER_MCP_TIMEOUT": "2",
                },
            )
            self.assertFalse((home / ".context-ledger").exists())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "ok remote\n")
        self.assertEqual(len(self.httpd.seen), 1)
        headers, body = self.httpd.seen[0]
        self.assertEqual(headers.get("Authorization"), f"Bearer {TOKEN}")
        self.assertEqual(json.loads(body)["method"], "ping")
        self.assertNotIn(TOKEN, proc.stdout)
        self.assertNotIn(TOKEN, proc.stderr)
        self.assertNotIn("Bearer", proc.stdout)
        self.assertNotIn("Bearer", proc.stderr)
        self.assertNotIn(MAC_DEFAULT, proc.stdout)
        self.assertNotIn(MAC_DEFAULT, proc.stderr)

    def test_explicit_remote_without_url_fails_closed_without_default_probe(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            proc = self._run(
                home,
                "--remote",
                extra={"CONTEXT_LEDGER_MCP_TOKEN": TOKEN},
            )
            self.assertFalse((home / ".context-ledger").exists())
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertNotIn("ok remote", proc.stdout)
        self.assertNotIn(TOKEN, proc.stdout)
        self.assertNotIn(TOKEN, proc.stderr)
        self.assertNotIn(MAC_DEFAULT, proc.stdout)
        self.assertNotIn(MAC_DEFAULT, proc.stderr)
        self.assertEqual(self.httpd.seen, [])
        err = proc.stderr
        self.assertTrue(
            "LEDGER_UNBOUND" in err or "CONTEXT_LEDGER_MCP_URL" in err,
            err,
        )

    def test_remote_probe_does_not_import_ledger_runtime(self) -> None:
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertNotIn("remote_bridge.py", text)
        self.assertNotIn("context_ledger", text)
        self.assertNotIn("str | None", text)

    def test_remote_probe_runs_when_path_python3_is_39(self) -> None:
        candidates = [
            Path("/tmp/py39/python/bin/python3.9"),
            Path("/usr/bin/python3.9"),
        ]
        py39 = next((path for path in candidates if path.is_file()), None)
        if py39 is None:
            self.skipTest("python3.9 is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            bindir = home / "bin"
            bindir.mkdir()
            shim = bindir / "python3"
            shim.symlink_to(py39)
            proc = self._run(
                home,
                "--remote",
                extra={
                    "PATH": str(bindir) + os.pathsep + "/usr/bin:/bin",
                    "CONTEXT_LEDGER_MCP_TOKEN": TOKEN,
                    "CONTEXT_LEDGER_MCP_URL": self.url,
                    "CONTEXT_LEDGER_MCP_TIMEOUT": "2",
                },
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout, "ok remote\n")
        self.assertEqual(len(self.httpd.seen), 1)
        self.assertNotIn(TOKEN, proc.stdout)
        self.assertNotIn(TOKEN, proc.stderr)


if __name__ == "__main__":
    unittest.main()
