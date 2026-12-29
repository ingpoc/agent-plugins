#!/usr/bin/env python3
"""Table-driven execute_plan argument checks through MCP act, cua_client, raw RPC and the CLI.

Live service rows (all four) run on macOS against the service at MACOS_CUA_TEST_SOCKET
(required, non-default). Set ACU_ENTRY_PLUGIN to the plugin folder whose
runtime contract matches that service. For a staged app set AGENT_COMPUTER_USE_APP
to exercise the packaged MCP launcher. Good rows only wait or validate.
"""
from __future__ import annotations

import json
import os
import re
import socket
import struct
import subprocess
import sys
import unittest
from pathlib import Path

INTEGRATION_REQUIRES = "macOS with a matching staged CUAService on MACOS_CUA_TEST_SOCKET"

ROOT = Path(os.environ.get("ACU_ENTRY_PLUGIN") or Path(__file__).resolve().parents[3])
SCRIPTS = ROOT / "skills" / "macos-cua" / "scripts"
SERVICE = ROOT / "skills" / "macos-cua" / "service"
SOCK = os.environ.get("MACOS_CUA_TEST_SOCKET", "")
APP = os.environ.get("ACU_ENTRY_APP", "TextEdit")

WAIT2 = [{"method": "wait", "params": {"seconds": 0.01}}] * 2


_CONTRACT = None


def raw_rpc(method, params, contract=True):
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(30)
    s.connect(SOCK)
    full = {**params, "runtimeContract": _CONTRACT} if contract else dict(params)
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": full}).encode()
    s.sendall(struct.pack("<I", len(body)) + body)
    header = b""
    while len(header) < 4:
        chunk = s.recv(4 - len(header))
        if not chunk:
            raise ConnectionError("unexpected EOF")
        header += chunk
    length = struct.unpack("<I", header)[0]
    data = b""
    while len(data) < length:
        chunk = s.recv(length - len(data))
        if not chunk:
            raise ConnectionError("unexpected EOF")
        data += chunk
    s.close()
    return json.loads(data)


def verify_stage():
    global _CONTRACT
    default = Path("~/.cache/macos-cua/cua-service.sock").expanduser()
    if not SOCK or not Path(SOCK).is_absolute() or Path(SOCK).resolve() == default.resolve():
        raise RuntimeError("set MACOS_CUA_TEST_SOCKET to a staged service socket")
    sys.path.insert(0, str(SCRIPTS))
    from runtime_contract import package_identity
    expected = package_identity(ROOT)
    if raw_rpc("runtime_contract", {}, contract=False).get("result") != expected:
        raise RuntimeError("staged service does not match the candidate package")
    _CONTRACT = expected


def refused(result):
    return isinstance(result, dict) and result.get("error_type") == "invalid_argument" and result.get("dispatched") is False


def plan_params(**extra):
    return {"app": APP, "steps": [dict(s) for s in WAIT2], **extra}


# (argument, value, expect_refusal)
RESUME_ROWS = [
    ("resume_from", False, True), ("resume_from", True, True), ("resume_from", 1.0, True),
    ("resume_from", "1", True), ("resume_from", -1, True), ("resume_from", 2, True),
    ("resume_from", 0, False), ("resume_from", 1, False), ("resume_from", None, True),  # explicit null is not omitted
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
            if extra or any(v is None for v in kwargs.values()):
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
    messages = [
        {"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {
            "protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "entry-table", "version": "1"}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "act", "arguments": arguments}},
    ]
    command = ([str(ROOT / "bin" / "agent-computer-use-mcp")] if os.environ.get("AGENT_COMPUTER_USE_APP")
               else [sys.executable, "-u", str(SCRIPTS / "compact_mcp.py")])
    proc = subprocess.run(command,
                          input="".join(json.dumps(m) + "\n" for m in messages),
                          text=True, capture_output=True, timeout=30, check=True,
                          env={**os.environ, "MACOS_CUA_NO_RELAUNCH": "1"})
    replies = (json.loads(line) for line in proc.stdout.splitlines())
    res = next(reply["result"] for reply in replies if reply.get("id") == 1)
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


class ExecutePlanEntryPointTableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        verify_stage()


    def check(self, entry, result, expect_refusal, label):
        if expect_refusal:
            self.assertTrue(refused(result), f"{entry} {label}: expected invalid_argument refusal, got {json.dumps(result)[:300]}")
        else:
            self.assertTrue(result and result.get("ok") is not False, (entry, label, result))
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
        rows.extend(field_rows())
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
        rows.extend(mcp_field_rows())
        for args, bad, label in rows:
            with self.subTest(entry="mcp", case=label):
                try:
                    result = mcp_act(args)
                except (TimeoutError, socket.timeout, subprocess.TimeoutExpired) as exc:
                    self.fail(f"mcp {label}: no reply ({type(exc).__name__}); the plan ran instead of being refused")
                self.check("mcp", result, bad, label)




# --- Schema-table coverage: every declared field of every method, plus an unknown field. ---
if __package__:
    from . import test_schema_table_reads as _schema
else:
    import test_schema_table_reads as _schema

BAD_BY_KIND = {
    "string": [5, True, ["a"]],
    "integer": ["1", True, 1.0],
    "number": ["1", True, [1]],
    "boolean": ["yes", 1],
    "windowID": [True, 1.0, "7", -1],
    "direction": [1, True, "sideways"],
    "steps": ["wait", {}],
    "any": [],
}
GOOD_BY_KIND = {
    "string": "x", "integer": 1, "number": 1, "boolean": True, "windowID": 0,
    "direction": "down", "any": {},
}
# Safe good values: nothing here may act on the UI even if validation were broken.
SAFE_GOOD = {
    "seconds": 0.01, "text": "", "windowId": 0, "window_id": 0, "allow_unlanded": False,
    "validate_only": True, "after_new_document": False, "allow_newline": False,
    "disableDiff": True, "includeScreenshot": False, "includeElements": False,
    "raiseForInput": False, "maxElements": 5, "resume_from": 0, "app": APP,
}


def schema_kinds():
    text = (_schema.SRC / "PlanArgumentValidation.swift").read_text()
    kinds = {}
    for m in re.finditer(r'Field\("([^"]+)", \.(\w+)', text):
        kinds.setdefault(m.group(1), m.group(2))
    return kinds


def field_rows():
    """(params, expect_refusal, label) rows for rpc/client/cli."""
    tables, methods = _schema.tables()
    kinds = schema_kinds()
    rows = []
    base_step = {"method": "wait", "params": {"seconds": 0.01}}
    for method in sorted(methods):
        for field in sorted(tables[method]):
            if field == "runtimeContract":
                continue
            kind = kinds[field]
            for bad in BAD_BY_KIND[kind]:
                step = {"method": method, "params": {field: bad}}
                # Step 2 carries the bad field: refusal must precede step 0.
                rows.append(({"app": APP, "steps": [base_step, base_step, step]}, True, f"{method}.{field}={bad!r}"))
        step = {"method": method, "params": {"no_such_field": 1}}
        rows.append(({"app": APP, "steps": [base_step, base_step, step]}, True, f"{method} unknown field"))
        rows.append(({"app": APP, "steps": [base_step, {"method": method, "params": {}, "extra": 1}]}, True, f"{method} unknown step key"))
    for field in sorted(tables["execute_plan"]):
        if field in ("runtimeContract", "steps", "app"):
            continue
        for bad in BAD_BY_KIND[kinds[field]]:
            rows.append(({"app": APP, "steps": [base_step], field: bad}, True, f"execute_plan.{field}={bad!r}"))
    for bad in BAD_BY_KIND["string"]:
        rows.append(({"app": bad, "steps": [base_step]}, True, f"execute_plan.app={bad!r}"))
    rows.append(({"app": APP, "steps": [base_step], "no_such_field": 1}, True, "execute_plan unknown field"))
    rows.append(({"app": APP, "steps": [base_step], "resume_from": None}, True, "resume_from=null"))
    # Good rows: validate_only so a valid plan is checked without dispatch.
    for method in sorted(methods):
        params = {k: SAFE_GOOD[k] for k in sorted(tables[method]) if k in SAFE_GOOD}
        if method == "press_key":
            params["key"] = "shift"
        if method == "scroll":
            params["direction"] = "down"
        if method in ("set_value", "select_text", "perform_secondary_action", "drag", "click", "open_item"):
            continue  # required targets would act; bad rows above cover their fields
        rows.append(({"app": APP, "steps": [{"method": method, "params": params}], "validate_only": True}, False, f"{method} declared fields good"))
    return rows


MCP_FIELD_BAD = {
    "op": [5], "label": [3], "element": ["1", True, 1.0], "action": [5], "text": [5],
    "allow_newline": ["yes", 1], "key": [1], "path": [5], "url": [5], "direction": [1, "sideways"],
    "pages": ["2", 1.0, 0], "x": ["1"], "y": ["1"], "from_x": ["1"], "from_y": ["1"],
    "to_x": ["1"], "to_y": ["1"], "prefix": [5], "suffix": [5], "selection_type": [5],
    "wait": ["1", True, 46], "value": [4], "checked": ["yes", 1],
}


def mcp_field_rows():
    rows = []
    for field, bads in MCP_FIELD_BAD.items():
        for bad in bads:
            step = {field: bad}
            if field in ("direction", "pages"):
                step["op"] = "scroll"
            rows.append(({"app": APP, "steps": [MCP_STEP, MCP_STEP, step], "allow_unverified": True}, True, f"mcp step.{field}={bad!r}"))
    rows.append(({"app": APP, "steps": [MCP_STEP, MCP_STEP, {"wait": 0.01, "no_such_field": 1}], "allow_unverified": True}, True, "mcp unknown step field"))
    rows.append(({"app": APP, "steps": [MCP_STEP], "allow_unverified": True, "no_such_field": 1}, True, "mcp unknown act field"))
    for bad in (5, True, ["TextEdit"], 1.0):
        rows.append(({"app": bad, "steps": [MCP_STEP], "allow_unverified": True}, True, f"mcp app={bad!r}"))
    for bad in (0, "1", 1.0):
        rows.append(({"app": APP, "steps": [MCP_STEP], "allow_unverified": True, "allow_newline": bad}, True, f"mcp allow_newline={bad!r}"))
    rows.append(({"app": APP, "steps": [MCP_STEP, MCP_STEP], "allow_unverified": True, "resume_from": None}, True, "mcp resume_from=null"))
    return rows


if __name__ == "__main__":
    unittest.main()
