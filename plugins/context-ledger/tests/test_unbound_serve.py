"""Unbound serve fail-closed regressions through bin/context-ledger-mcp."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = ROOT / "bin" / "context-ledger-mcp"
BOOT = ROOT / "bin" / "context_ledger.py"
TOKEN = "unbound-bridge-token-7c2e"
CLIENT_TOKEN = "unbound-client-token-9a11"
FIND = (
    '{"jsonrpc":"2.0","id":1,"method":"initialize",'
    '"params":{"protocolVersion":"2024-11-05","capabilities":{},'
    '"clientInfo":{"name":"unbound","version":"0"}}}\n'
    '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
    '{"jsonrpc":"2.0","id":2,"method":"tools/call",'
    '"params":{"name":"find","arguments":{"query":"kite"}}}\n'
)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(length) if length else b""
        self.server.seen.append(body)
        payload = b'{"jsonrpc":"2.0","id":1,"result":{"bridged":true}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt: str, *args) -> None:
        return


class UnboundServeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.seen = []
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/mcp"

    def tearDown(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def _env(self, home: Path, **extra: str) -> dict[str, str]:
        env = os.environ.copy()
        for key in (
            "CONTEXT_LEDGER_MCP_TOKEN",
            "CONTEXT_LEDGER_MCP_CLIENT_TOKEN",
            "CONTEXT_LEDGER_MCP_URL",
            "CONTEXT_LEDGER_MCP_TIMEOUT",
            "CONTEXT_LEDGER_DATA",
        ):
            env.pop(key, None)
        env["HOME"] = str(home)
        env["CONTEXT_LEDGER_PYTHON"] = sys.executable
        env["CONTEXT_LEDGER_SECURITY_BIN"] = "/usr/bin/false"
        env.update(extra)
        return env

    def _serve(self, args: list[str], env: dict[str, str], stdin: str = FIND) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(LAUNCHER), *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )

    def _find_body(self, proc: subprocess.CompletedProcess[str]) -> dict:
        lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        find = next(item for item in lines if item.get("id") == 2)
        return json.loads(find["result"]["content"][0]["text"])

    def _assert_no_leak(self, proc: subprocess.CompletedProcess[str], *needles: str) -> None:
        blob = proc.stdout + proc.stderr
        for needle in needles:
            self.assertNotIn(needle, blob)

    def test_unbound_serve_creates_no_db_and_no_binding(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            data = home / "missing-ledger"
            proc = self._serve(["--data", str(data), "serve"], self._env(home))
            default = self._serve(["serve"], self._env(home))
            self.assertFalse(data.exists())
            self.assertFalse((home / ".context-ledger").exists())
            self.assertFalse(any(home.rglob("ledger.sqlite3")))
            self.assertFalse(any(home.rglob("binding.json")))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(default.returncode, 0, default.stderr)

    def test_unbound_serve_does_not_bridge_with_env_set(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            data = home / "missing-ledger"
            env = self._env(
                home,
                CONTEXT_LEDGER_MCP_TOKEN=TOKEN,
                CONTEXT_LEDGER_MCP_CLIENT_TOKEN=CLIENT_TOKEN,
                CONTEXT_LEDGER_MCP_URL=self.url,
            )
            proc = self._serve(["--data", str(data), "serve"], env)
            self.assertFalse(data.exists())
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.httpd.seen, [])
        self.assertNotIn("bridged", proc.stdout)
        self._assert_no_leak(proc, TOKEN, CLIENT_TOKEN, "Bearer")

    def test_unbound_serve_returns_sanitized_ledger_unbound(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            data = home / "secret-ledger-path"
            env = self._env(
                home,
                CONTEXT_LEDGER_MCP_TOKEN=TOKEN,
                CONTEXT_LEDGER_MCP_CLIENT_TOKEN=CLIENT_TOKEN,
                CONTEXT_LEDGER_MCP_URL=self.url,
            )
            proc = self._serve(["--data", str(data), "serve"], env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        body = self._find_body(proc)
        self.assertEqual(body["ok"], False)
        self.assertEqual(body["error"]["code"], "LEDGER_UNBOUND")
        self.assertEqual(body["error"]["retryable"], False)
        self.assertIsInstance(body["error"]["message"], str)
        self.assertTrue(body["error"]["message"])
        self._assert_no_leak(
            proc,
            TOKEN,
            CLIENT_TOKEN,
            str(data),
            str(home),
            "secret-ledger-path",
            "binding.json",
            "ledger.sqlite3",
            self.url,
            "Bearer",
        )

    def test_bound_serve_answers_find_over_stdio(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            data = home / "ledger"
            data.mkdir()
            os.chmod(data, 0o700)
            env = self._env(home)
            setup = subprocess.run(
                [sys.executable, str(BOOT), "--data", str(data), "setup"],
                capture_output=True,
                text=True,
                env=env,
                timeout=120,
            )
            self.assertEqual(setup.returncode, 0, setup.stderr)
            init = subprocess.run(
                [
                    sys.executable,
                    str(BOOT),
                    "--data",
                    str(data),
                    "init",
                    "--scope",
                    "example-project",
                    "--actor",
                    "example-agent",
                ],
                capture_output=True,
                text=True,
                env=env,
                timeout=30,
            )
            self.assertEqual(init.returncode, 0, init.stderr)
            binding = data / "binding.json"
            ledger_dir = Path(json.loads(binding.read_text(encoding="utf-8"))["ledger_dir"])
            db = ledger_dir / "ledger.sqlite3"
            self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(binding.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(ledger_dir.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(db.stat().st_mode), 0o600)
            proc = subprocess.Popen(
                [str(LAUNCHER), "--data", str(data), "serve"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=env,
            )
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(
                '{"jsonrpc":"2.0","id":1,"method":"initialize",'
                '"params":{"protocolVersion":"2024-11-05","capabilities":{},'
                '"clientInfo":{"name":"unbound","version":"0"}}}\n'
            )
            proc.stdin.flush()
            init_line = proc.stdout.readline()
            self.assertTrue(init_line, "MCP serve produced no initialize response")
            init_reply = json.loads(init_line)
            proc.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
            proc.stdin.flush()
            proc.stdin.write(
                '{"jsonrpc":"2.0","id":2,"method":"tools/call",'
                '"params":{"name":"find","arguments":{"query":"kite"}}}\n'
            )
            proc.stdin.flush()
            find_line = proc.stdout.readline()
            proc.stdin.close()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)
            stderr = proc.stderr.read() if proc.stderr else ""
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
        self.assertTrue(find_line, stderr)
        self.assertEqual(init_reply["result"]["serverInfo"]["name"], "context-ledger")
        find_payload = json.loads(find_line)
        body = json.loads(find_payload["result"]["content"][0]["text"])
        self.assertNotEqual(body.get("error", {}).get("code"), "LEDGER_UNBOUND")
        self.assertNotEqual(body.get("code"), "LEDGER_UNBOUND")
        data_body = body["data"] if body.get("ok") is True else body
        self.assertIsInstance(data_body.get("matches"), list)

    def test_explicit_remote_bridge_still_runs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = self._env(
                Path(tmp),
                CONTEXT_LEDGER_MCP_TOKEN=TOKEN,
                CONTEXT_LEDGER_MCP_URL=self.url,
            )
            proc = subprocess.run(
                [sys.executable, "-u", str(ROOT / "bin" / "remote_bridge.py")],
                input='{"jsonrpc":"2.0","id":1,"method":"initialize"}\n',
                capture_output=True,
                text=True,
                env=env,
                timeout=10,
            )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(json.loads(proc.stdout)["result"], {"bridged": True})
        self.assertEqual(len(self.httpd.seen), 1)
        self._assert_no_leak(proc, TOKEN, "Bearer")


if __name__ == "__main__":
    unittest.main()
