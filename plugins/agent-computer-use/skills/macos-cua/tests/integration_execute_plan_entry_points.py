#!/usr/bin/env python3
"""Table-driven execute_plan argument checks through MCP act, cua_client, raw RPC and the CLI.

Live service rows (all four) run on macOS against the service at MACOS_CUA_TEST_SOCKET
(default: the installed service). Set ACU_ENTRY_PLUGIN to the plugin folder whose
runtime contract matches that service. Nothing here should dispatch: every bad row
is refused before dispatch, and good rows use wait steps only.
"""
from __future__ import annotations

import json
import os
import socket
import struct
import subprocess
import sys
import unittest
from pathlib import Path

INTEGRATION_REQUIRES = "macOS with the updated CUAService installed on the default socket"

ROOT = Path(os.environ.get("ACU_ENTRY_PLUGIN") or Path(__file__).resolve().parents[3])
SCRIPTS = ROOT / "skills" / "macos-cua" / "scripts"
SERVICE = ROOT / "skills" / "macos-cua" / "service"
SOCK = os.environ.get("MACOS_CUA_TEST_SOCKET") or str(Path("~/.cache/macos-cua/cua-service.sock").expanduser())
APP = os.environ.get("ACU_ENTRY_APP", "TextEdit")

WAIT2 = [{"method": "wait", "params": {"seconds": 0.01}}] * 2


_CONTRACT = None


def raw_rpc(method, params, contract=True):
    global _CONTRACT
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(30)
    s.connect(SOCK)
    if contract and _CONTRACT is None:
        _CONTRACT = (raw_rpc("runtime_contract", {}, contract=False).get("result") or {})
    full = {**params, "runtimeContract": _CONTRACT} if contract else dict(params)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": full}).encode()
    s.sendall(struct.pack("<I", len(body)) + body)
    header = b""
    while len(header) < 4:
        header += s.recv(4 - len(header))
    length = struct.unpack("<I", header)[0]
    data = b""
    while len(data) < length:
        data += s.recv(length - len(data))
    s.close()
    return json.loads(data)


def service_available():
    if sys.platform != "darwin" or not Path(SOCK).exists():
        return False
    try:
        raw_rpc("runtime_contract", {})
        return True
    except OSError:
        return False


def refused(result):
    return isinstance(result, dict) and result.get("error_type") == "invalid_argument" and result.get("dispatched") is False


def plan_params(**extra):
    return {"app": APP, "steps": [dict(s) for s in WAIT2], **extra}


# (argument, value, expect_refusal)
RESUME_ROWS = [
    ("resume_from", False, True), ("resume_from", True, True), ("resume_from", 1.0, True),
    ("resume_from", "1", True), ("resume_from", -1, True), ("resume_from", 2, True),
    ("resume_from", 0, False), ("resume_from", 1, False), ("resume_from", None, False),
]
WINDOW_ROWS = [
    ("window_id", True, True), ("window_id", 1.0, True), ("window_id", "7", True), ("window_id", -1, True),
]
STEP_ROWS = [
    # (step, expect_refusal)
    ({"method": "wait", "params": {"seconds": "1"}}, True),
    ({"method": "wait", "params": {"seconds": True}}, True),
    ({"method": "wait", "params": {"seconds": 46}}, True),
    ({"method": "wait", "params": {"seconds": 0.01}}, False),
    ({"method": "press_key", "params": {"key": 1}}, True),
    ({"method": "press_key", "params": {"key": True}}, True),
    ({"method": "type_text", "params": {"text": 5}}, True),
    ({"method": "type_text", "params": {"text": ["a"]}}, True),
    ({"method": "scroll", "params": {"direction": 1}}, True),
    ({"method": "scroll", "params": {"direction": "down", "pages": "2"}}, True),
    ({"method": "scroll", "params": {"direction": "down", "pages": 1.0}}, True),
    ({"method": "scroll", "params": {"direction": "down", "pages": 0}}, True),
    ({"method": "click", "params": {"element_index": "1"}}, True),
    ({"method": "click", "params": {"element_index": True}}, True),
    ({"method": "click", "params": {"element_index": 1.0}}, True),
    ({"method": "click", "params": {"element_index": -1}}, True),
    ({"method": "click", "params": {"x": "1", "y": 2}}, True),
    ({"method": "click", "params": {"label": 3}}, True),
    ({"method": "set_value", "params": {"element_index": "0", "value": "a"}}, True),
    ({"method": "set_value", "params": {"element_index": 0, "value": 4}}, True),
    ({"method": "drag", "params": {"from_x": "1", "from_y": 1, "to_x": 2, "to_y": 2}}, True),
    ({"method": 5, "params": {}}, True),
    ("not-a-step", True),
]
TOP_ROWS = [
    ({"steps": "wait"}, True),
    ({"steps": []}, True),
    ({"allow_unlanded": "yes"}, True),
    ({"allow_unlanded": 1}, True),
]


class EntryPoints:
    """Each returns the execute_plan-level result dict (refusals normalized)."""

    @staticmethod
    def rpc(params):
        resp = raw_rpc("execute_plan", params)
        if "error" in resp and resp["error"]:
            return {"ok": False, "rpc_error": resp["error"].get("message"), "dispatched": None}
        return resp.get("result")

    @staticmethod
    def client(params):
        sys.path.insert(0, str(SERVICE))
        import cua_client
        c = cua_client.CUAClient(SOCK)
        kwargs = {}
        if "window_id" in params:
            kwargs["window_id"] = params["window_id"]
        if "resume_from" in params:
            kwargs["resume_from"] = params["resume_from"]
        extra = {k: v for k, v in params.items() if k not in ("app", "steps", "window_id", "resume_from")}
        try:
            if extra:
                return c.call("execute_plan", params, retry=False)
            return c.execute_plan(params["app"], params["steps"], **kwargs)
        except ValueError as exc:
            return {"ok": False, "client_error": str(exc), "dispatched": None}
        except cua_client.RPCError as exc:
            return {"ok": False, "rpc_error": str(exc), "dispatched": None}
        finally:
            c.close()

    @staticmethod
    def cli(params):
        proc = subprocess.run(
            [sys.executable, str(SCRIPTS / "macos-cua.py"), "run", str(params["app"]), json.dumps(params)],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "MACOS_CUA_NO_RELAUNCH": "1"},
        )
        try:
            return json.loads(proc.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"ok": False, "cli_output": (proc.stdout + proc.stderr)[-300:], "dispatched": None}


def mcp_act(arguments):
    """MCP act through the production stdio entry point."""
    mcp = SCRIPTS / "compact_mcp.py"
    p = subprocess.Popen([sys.executable, "-u", str(mcp)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    def send(o):
        p.stdin.write(json.dumps(o) + "\n"); p.stdin.flush()
    def recv(want):
        while True:
            line = p.stdout.readline()
            if not line:
                return None
            try:
                o = json.loads(line)
            except ValueError:
                continue
            if o.get("id") == want:
                return o
    send({"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "entry-table", "version": "1"}}})
    recv(0)
    send({"jsonrpc": "2.0", "method": "notifications/initialized"})
    send({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "act", "arguments": arguments}})
    r = recv(1)
    try:
        p.stdin.close()
    except BrokenPipeError:
        pass
    try:
        p.wait(timeout=15)
    except Exception:
        p.terminate()
    res = (r or {}).get("result", {})
    return dict(res.get("structuredContent") or {})


# MCP act speaks compact steps, not native ones.
MCP_STEP = {"wait": 0.01}
MCP_STEP_ROWS = [
    ({"wait": "1"}, True), ({"wait": True}, True), ({"wait": 46}, True), ({"wait": -1}, True),
    ({"wait": 0.01}, False),
    ({"key": 1}, True), ({"text": 5}, True),
    ({"op": "scroll", "direction": 1}, True),
    ({"op": "scroll", "direction": "down", "pages": "2"}, True),
    ({"op": "scroll", "direction": "down", "pages": 1.0}, True),
    ({"element": "1", "op": "click"}, True),
    ({"element": True, "op": "click"}, True),
    ({"element": 1.0, "op": "click"}, True),
    ({"label": 3, "op": "click"}, True),
    ({"op": "drag", "from_x": "1", "from_y": 1, "to_x": 2, "to_y": 2}, True),
]


@unittest.skipUnless(service_available(), "needs the macOS CUAService socket")
class ExecutePlanEntryPointTableTests(unittest.TestCase):
    def check(self, entry, result, expect_refusal, label):
        if expect_refusal:
            self.assertTrue(refused(result), f"{entry} {label}: expected invalid_argument refusal, got {json.dumps(result)[:300]}")
        else:
            self.assertFalse(refused(result), f"{entry} {label}: expected acceptance, got {json.dumps(result)[:300]}")
            self.assertNotIn("rpc_error", result or {}, f"{entry} {label}")

    def test_native_entries(self):
        rows = []
        for arg, value, bad in RESUME_ROWS + WINDOW_ROWS:
            rows.append((plan_params(**{arg: value}), bad, f"{arg}={value!r}"))
        for step, bad in STEP_ROWS:
            rows.append(({"app": APP, "steps": [step, {"method": "wait", "params": {"seconds": 0.01}}]}, bad, f"step={step!r}"))
        for extra, bad in TOP_ROWS:
            rows.append(({"app": APP, **extra} if "steps" in extra else plan_params(**extra), bad, f"{extra!r}"))
        for name in ("rpc", "client", "cli"):
            entry = getattr(EntryPoints, name)
            for params, bad, label in rows:
                with self.subTest(entry=name, case=label):
                    try:
                        result = entry(json.loads(json.dumps(params)))
                    except (TimeoutError, socket.timeout, subprocess.TimeoutExpired) as exc:
                        self.fail(f"{name} {label}: no reply ({type(exc).__name__}); the plan ran instead of being refused")
                    self.check(name, result, bad, label)

    def test_mcp_act(self):
        rows = []
        for arg, value, bad in RESUME_ROWS:
            rows.append(({"app": APP, "steps": [MCP_STEP, MCP_STEP], "allow_unverified": True, arg: value}, bad, f"{arg}={value!r}"))
        for step, bad in MCP_STEP_ROWS:
            rows.append(({"app": APP, "steps": [step, MCP_STEP], "allow_unverified": True}, bad, f"step={step!r}"))
        for args, bad, label in rows:
            with self.subTest(entry="mcp", case=label):
                try:
                    result = mcp_act(args)
                except (TimeoutError, socket.timeout, subprocess.TimeoutExpired) as exc:
                    self.fail(f"mcp {label}: no reply ({type(exc).__name__}); the plan ran instead of being refused")
                self.check("mcp", result, bad, label)


if __name__ == "__main__":
    unittest.main()
