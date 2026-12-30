#!/usr/bin/env python3
"""Protocol and dispatch tests for the thin MCP facade. No live apps."""

from __future__ import annotations

import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch


if __package__:
    from .plan_rpc_fixture import PlanRPCFixture
else:
    from plan_rpc_fixture import PlanRPCFixture

ROOT = Path(__file__).resolve().parents[1]
PLUGIN_ROOT = ROOT.parents[1]
SCRIPT = ROOT / "scripts" / "compact_mcp.py"
LAUNCHER = PLUGIN_ROOT / "bin" / "agent-computer-use-mcp"
SPEC = importlib.util.spec_from_file_location("compact_mcp", SCRIPT)
compact_mcp = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(compact_mcp)

FIVE = ["state", "act", "voice_control", "sessions"]
MODERN_META = {
    "io.modelcontextprotocol/protocolVersion": compact_mcp.MODERN_VERSION,
    "io.modelcontextprotocol/clientCapabilities": {},
    "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
}


def _send(proc: subprocess.Popen, payload: dict, framing: str = "nl") -> None:
    raw = json.dumps(payload, separators=(",", ":")).encode()
    if framing == "lsp":
        proc.stdin.write(f"Content-Length: {len(raw)}\r\n\r\n".encode() + raw)
    else:
        proc.stdin.write(raw + b"\n")
    proc.stdin.flush()


def _recv(proc: subprocess.Popen) -> dict:
    message, incoming = compact_mcp.read_message(proc.stdout)
    if message is None:
        raise AssertionError("server closed without a response")
    if incoming != "nl":
        raise AssertionError(f"writer must be spec NDJSON, got {incoming}")
    return message


def _spawn(command: list[str]) -> subprocess.Popen:
    return subprocess.Popen(
        command,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=os.environ | {"CUA_DRIVER_RS_UPDATE_CHECK": "0", "PYTHONUNBUFFERED": "1"},
    )


def _close(proc: subprocess.Popen) -> None:
    if proc.stdin:
        proc.stdin.close()
    try:
        proc.wait(timeout=5)
    finally:
        if proc.stdout:
            proc.stdout.close()
        if proc.stderr:
            proc.stderr.close()


class CompactMcpDispatchTests(unittest.TestCase):
    def _backend_with_stale_text_result(self, failure, resolved_window_id, plan_dispatched=None):
        before = '[0] AXWindow "Terminal"\n[1] AXTextArea value=""'
        after = before.replace('value=""', 'value="echo acutest"')

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                self.state_calls = 0
                self.plan_windows = []
                self.type_calls = []

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def __init__(self, outer):
                        self.outer = outer

                    def get_app_state(self, app, **kwargs):
                        self.outer.state_calls += 1
                        window_id = 11 if self.outer.state_calls == 1 else resolved_window_id
                        text = after if self.outer.type_calls else before
                        return {"windowId": window_id, "text": text}

                    def execute_plan(self, app, steps, window_id=None):
                        self.outer.plan_windows.append(window_id)
                        plan = {
                            "before": {"text": before},
                            "after": {"text": before},
                            "results": [dict(failure)],
                        }
                        if plan_dispatched is not None:
                            plan["dispatched"] = plan_dispatched
                        return plan

                    def type_text(self, app, text, **kwargs):
                        self.outer.type_calls.append((text, kwargs.get("window_id")))
                        return {"ok": True, "method": "type_text"}

                return fn(Client(self))

        return Backend()

    def test_stale_text_retries_only_when_undispatched_and_same_window(self):
        backend = self._backend_with_stale_text_result(
            {"ok": False, "dispatched": False, "error": "stale node"}, 11
        )
        result = backend.act("Terminal", {"text": "echo acutest", "expect": "echo acutest"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertEqual(backend.plan_windows, [11])
        self.assertEqual(backend.type_calls, [("echo acutest", 11)])

        wrong_window = self._backend_with_stale_text_result(
            {"ok": False, "dispatched": False, "error": "stale node"}, 22
        )
        result = wrong_window.act("Terminal", {"text": "echo acutest", "expect": "echo acutest"})
        self.assertFalse(result["ok"])
        self.assertEqual(wrong_window.type_calls, [])

    def test_ambiguous_or_partially_dispatched_text_is_not_replayed(self):
        failures = (
            ({"ok": False, "error": "stale node"}, None),
            ({"ok": False, "dispatched": True, "error": "stale node"}, None),
            ({"ok": False, "dispatched": False, "error": "stale node"}, True),
        )
        for failure, plan_dispatched in failures:
            with self.subTest(failure=failure, plan_dispatched=plan_dispatched):
                backend = self._backend_with_stale_text_result(failure, 11, plan_dispatched)
                backend.act("Terminal", {"text": "echo acutest", "expect": "echo acutest"})
                self.assertEqual(backend.type_calls, [])

    def test_act_waits_for_terminal_ax_output_before_verifying_expect(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                self.observations = iter([
                    {"windowId": 11, "text": '[0] AXWindow "Terminal"'},
                    {"windowId": 11, "text": '[0] AXWindow "Terminal"\n[1] AXTextArea value=""'},
                    {"windowId": 11, "text": '[0] AXWindow "Terminal"\n[1] AXTextArea value=""'},
                    {"windowId": 11, "text": '[0] AXWindow "Terminal"\n[1] AXTextArea value="command output"'},
                ])

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def __init__(self, outer):
                        self.outer = outer

                    def execute_plan(self, app, steps, **kwargs):
                        return {"before": next(self.outer.observations),
                                "after": next(self.outer.observations),
                                "results": [{"ok": True, "method": "type_text"}]}

                    def get_app_state(self, app, **kwargs):
                        return next(self.outer.observations)

                return fn(Client(self))

        result = Backend().act("Terminal", {"windowId": 11, "text": "command", "expect": "command output"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["verified"])
        self.assertIn("command output", result["text"])

    def test_action_retains_dispatch_when_app_exits_before_screenshot(self):
        from cua_client import RPCError
        backend = compact_mcp.CUABackend()
        client = Mock()
        client.execute_plan.return_value = {
            'before': {'text': '[0] AXWindow "Example"'},
            'after': {'text': '', 'error': 'window disappeared'},
            'results': [{'ok': True}],
        }
        client.get_app_state.side_effect = RPCError(-32001, 'App not found')
        with patch.object(backend, '_rpc', side_effect=lambda fn, **kwargs: fn(client)):
            result = backend.act('Example', {'label': 'Quit', 'allow_unverified': True})
        self.assertTrue(result['dispatched'])
        self.assertFalse(result['verified'])
        self.assertIs(result['app_running'], False)

    def test_action_reports_observed_exit_without_claiming_unverified_success(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def execute_plan(self, app, steps):
                        return {'before': {'text': '[0] AXWindow "Example"'},
                                'after': {'text': '', 'running': False},
                                'results': [{'ok': True}]}
                return fn(Client())

        result = Backend().act('Example', {'label': 'Quit', 'allow_unverified': True})
        self.assertTrue(result['dispatched'])
        self.assertFalse(result['verified'])
        self.assertFalse(result['ok'])
        self.assertIs(result['app_running'], False)

    def test_missing_app_state_is_typed_and_other_rpc_errors_propagate(self):
        backend = compact_mcp.CUABackend()
        from cua_client import RPCError
        with patch.object(backend, '_rpc', side_effect=RPCError(-32001, 'App not found')):
            result = backend.state('Example')
        self.assertEqual(result, {'ok': False, 'app': 'Example', 'running': False,
                                  'error_type': 'app_not_running', 'error': 'App is not running'})
        client = Mock()
        client.get_app_state.side_effect = RPCError(-32001, 'App not found')
        with patch.object(backend, '_rpc', return_value={}), patch.object(backend, '_reset'), \
             patch.object(backend, '_cua', return_value=client):
            self.assertEqual(backend.state('Example'), result)
        with patch.object(backend, '_rpc', side_effect=RPCError(-32002, 'No window')):
            with self.assertRaises(RPCError):
                backend.state('Example')

    def test_voice_control_routes_requested_operation_and_reports_readback(self):
        backend = Mock()
        backend.voice_control.return_value = {'ok': True, 'running': True, 'gateway_port': 8766}
        with patch.object(compact_mcp, '_BACKEND', backend):
            result = compact_mcp.call_tool('voice_control', {'operation': 'start'}, modern=False)
        backend.voice_control.assert_called_once_with('start')
        self.assertEqual(result['structuredContent'], {'ok': True, 'running': True, 'gateway_port': 8766})

    def test_voice_control_does_not_retry_start_or_stop(self):
        client = Mock()
        client.call.return_value = {'ok': True, 'running': True}
        backend = compact_mcp.CUABackend()
        with patch.object(backend, '_rpc', side_effect=lambda fn, **kwargs: fn(client)) as rpc:
            backend.voice_control('start')
        rpc.assert_called_once()
        self.assertFalse(rpc.call_args.kwargs['retry'])
        client.call.assert_called_once_with('voice_control', {'operation': 'start'}, retry=False)

    def test_buffered_messages_can_be_transferred_without_loss(self):
        body = b'{"id":2}'
        raw = b'{"id":1}\nContent-Length: ' + str(len(body)).encode() + b'\r\n\r\n' + body + b'{"id":3}\n'
        stream = compact_mcp.MCPInput(io.BytesIO(raw))
        self.assertEqual(compact_mcp.read_message(stream), ({'id': 1}, 'nl'))
        resumed = compact_mcp.MCPInput(io.BytesIO(b''), pending=bytes(stream.pending))
        self.assertEqual(compact_mcp.read_message(resumed), ({'id': 2}, 'lsp'))
        self.assertEqual(compact_mcp.read_message(resumed), ({'id': 3}, 'nl'))
        self.assertEqual(compact_mcp.read_message(resumed), (None, 'eof'))

    def test_stale_handoff_preserves_request_and_queued_bytes_before_dispatch(self):
        import base64
        import runtime_contract
        from cua_client import CUAClient
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            installed = root / 'app' / 'contract.json'
            installed.parent.mkdir()
            identity = {'version': '99.0.0', 'sha256': 'a' * 64}
            installed.write_text(json.dumps(identity))
            old = root / 'versions' / 'old'
            new = root / 'versions' / 'new'
            script = new / 'skills/macos-cua/scripts/compact_mcp.py'
            script.parent.mkdir(parents=True)
            script.write_text('')
            script.with_name('mcp-handoff-v1').write_text('1\n')
            (new / 'plugin.json').write_text(json.dumps({'version': identity['version']}))
            backend = Mock()
            client = CUAClient()
            client._call_once = Mock(side_effect=[ConnectionResetError('old socket closed'), identity])
            client.connect = Mock()
            backend._cua.return_value = client
            request = {'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'act', 'arguments': {'app': 'Finder', 'wait': 0}}}
            pending = b'{"jsonrpc":"2.0","id":4,"method":"ping"}\n'
            saved = {}
            class Replaced(BaseException):
                pass
            def replace(_program, args):
                fd = int(args[-1])
                saved.update(json.loads(os.pread(fd, 100000, 0)))
                raise Replaced()
            with patch.object(compact_mcp, 'PLUGIN_ROOT', old), patch.object(compact_mcp, '_backend', return_value=backend), \
                 patch.object(runtime_contract, 'APP', installed.parent), patch.object(runtime_contract, 'RECORD', installed.name), \
                 patch.object(runtime_contract, 'package_identity', return_value=identity), patch.object(compact_mcp.os, 'execv', side_effect=replace):
                for name, args in (("act", {"app": "Finder", "steps": [{"wait": 0}, {"op": 5}]}),
                                   ("state", {"app": 42})):
                    invalid = {**request, "params": {"name": name, "arguments": args}}
                    with patch.object(compact_mcp.os, "execv") as handoff:
                        compact_mcp._handoff_if_stale(invalid, compact_mcp.MCPInput(io.BytesIO()))
                        handoff.assert_not_called()
                backend._cua.assert_not_called()
                with self.assertRaises(Replaced):
                    compact_mcp._handoff_if_stale(request, compact_mcp.MCPInput(io.BytesIO(b''), pending=pending))
            self.assertEqual(saved['message'], request)
            self.assertEqual(base64.b64decode(saved['pending']), pending)
            self.assertEqual(client._call_once.call_count, 2)
            client.connect.assert_called_once_with()

    def test_process_handoff_keeps_queued_requests_and_client_identity(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = root / 'app'
            app.mkdir()
            identity = {'version': '99.0.0', 'sha256': 'a' * 64}
            (app / 'contract.json').write_text(json.dumps(identity))
            old = root / 'versions' / 'old'
            new = root / 'versions' / 'new'
            script = new / 'skills/macos-cua/scripts/compact_mcp.py'
            script.parent.mkdir(parents=True)
            script.with_name('mcp-handoff-v1').write_text('1\n')
            (new / 'plugin.json').write_text(json.dumps({'version': identity['version']}))
            loader = (f"import importlib.util,sys,os\n"
                      f"spec=importlib.util.spec_from_file_location('handoff_fixture',{str(SCRIPT)!r})\n"
                      "m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)\n")
            script.write_text(loader + "m._handoff_if_stale=lambda *a: None\n"
                              "m.HANDLERS['state']=lambda a: {'ok':True,'client':m._CLIENT['name'],'pid':os.getpid()}\n"
                              "raise SystemExit(m.serve())\n")
            original = root / 'original.py'
            original.write_text(loader + "import runtime_contract\n"
                f"runtime_contract.APP=__import__('pathlib').Path({str(app)!r});runtime_contract.RECORD='contract.json'\n"
                f"runtime_contract.package_identity=lambda root: {identity!r}\n"
                f"m.PLUGIN_ROOT=__import__('pathlib').Path({str(old)!r})\n"
                f"class Client:\n def call(self,*a,**k): return {identity!r}\n"
                "class Backend:\n def _cua(self): return Client()\n"
                "m._backend=lambda: Backend()\nraise SystemExit(m.serve())\n")
            proc = _spawn([sys.executable, '-u', str(original)])
            try:
                init = {'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-11-25',
                        'capabilities':{},'clientInfo':{'name':'fixture-client','version':'1'}}}
                act = {'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'state','arguments':{'app':'Finder'}}}
                ping = {'jsonrpc':'2.0','id':3,'method':'ping'}
                body = json.dumps(act).encode()
                proc.stdin.write(json.dumps(init).encode()+b'\n'+f'Content-Length: {len(body)}\r\n\r\n'.encode()+body+json.dumps(ping).encode()+b'\n')
                proc.stdin.flush()
                self.assertEqual(_recv(proc)['id'], 1)
                result = _recv(proc)
                self.assertEqual(result['id'], 2)
                self.assertEqual(result['result']['structuredContent']['client'], 'fixture-client')
                self.assertEqual(result['result']['structuredContent']['pid'], proc.pid)
                self.assertEqual(_recv(proc)['id'], 3)
            finally:
                _close(proc)

    def test_handoff_refuses_package_that_does_not_match_service(self):
        import runtime_contract
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app = root / 'app'
            app.mkdir()
            identity = {'version': '99.0.0', 'sha256': 'a' * 64}
            (app / 'contract.json').write_text(json.dumps(identity))
            old = root / 'versions' / 'old'
            new = root / 'versions' / 'new'
            script = new / 'skills/macos-cua/scripts/compact_mcp.py'
            script.parent.mkdir(parents=True)
            script.write_text('')
            script.with_name('mcp-handoff-v1').write_text('1\n')
            (new / 'plugin.json').write_text(json.dumps({'version': identity['version']}))
            backend = Mock()
            backend._cua.return_value.call.return_value = identity
            with patch.object(compact_mcp, 'PLUGIN_ROOT', old), patch.object(compact_mcp, '_backend', return_value=backend), \
                 patch.object(runtime_contract, 'APP', app), patch.object(runtime_contract, 'RECORD', 'contract.json'), \
                 patch.object(runtime_contract, 'package_identity', return_value={'version':'99.0.0','sha256':'b'*64}) as fingerprint, \
                 patch.object(compact_mcp.os, 'execv') as replace:
                compact_mcp._handoff_if_stale({'method':'tools/call'}, compact_mcp.MCPInput(io.BytesIO(b'')))
                fingerprint.return_value = identity
                script.with_name('mcp-handoff-v1').unlink()
                compact_mcp._handoff_if_stale({'method':'tools/call'}, compact_mcp.MCPInput(io.BytesIO(b'')))
            replace.assert_not_called()

    def test_service_client_is_loaded_before_first_tool_call(self):
        self.assertIsNotNone(compact_mcp._BACKEND._client)

    def test_action_delta_preserves_full_state_verification_and_failure_context(self):
        before = '[0] AXWindow "Fixture"\n' + '\n'.join(
            f'  [{i}] AXButton "Button {i}" [pressable] {{0,0 10x10}}'
            for i in range(1, 30)
        ) + '\n  [30] AXStaticText value="waiting"'
        after = before.replace('value="waiting"', 'value="finished"')

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def execute_plan(self, app, steps):
                        return {
                            "before": {"text": before}, "after": {"text": after},
                            "results": [{"ok": True, "method": "ax-press"}],
                        }
                return fn(Client())

        result = Backend().act("Fixture", {"label": "Button 1", "expect": "finished"})
        self.assertTrue(result["verified"])
        self.assertLess(len(result["text"]), len(after) // 2)
        self.assertIn('[30] AXStaticText value="finished"', result["text"])
        self.assertNotIn('AXButton "Button 20"', result["text"])
        failed = Backend().act("Fixture", {"label": "Button 1", "expect": "missing"})
        self.assertFalse(failed["ok"])
        self.assertEqual(failed["error_type"], "expect_unverified")
        self.assertIn("reason: expect_unverified", failed["text"])
        # The settled observation is summarized; the full AX tree never reaches the task view.
        self.assertIn("reason: expect_unverified", failed["text"])
        self.assertNotIn('AXButton "Button 20"', failed["text"])
        self.assertTrue(failed.get("full_text_omitted"))
        self.assertIn("hint", failed["failure"])

    def test_allow_unverified_without_expect_stays_compact(self):
        before = 'Window: "W"\n  [1] AXButton "A" {0,0 10x10}'
        after = 'Window: "W"\n  [1] AXButton "A" {0,0 10x10}\n  [2] AXStaticText value="x" {0,0 10x10}'

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def execute_plan(self, app, steps):
                        return {
                            "before": {"text": before},
                            "after": {"text": after},
                            "results": [{"ok": True, "method": "ax-press"}],
                        }
                return fn(Client())

        out = Backend().act("W", {"label": "A", "allow_unverified": True})
        self.assertFalse(out["ok"])
        self.assertTrue(out["dispatched"])
        self.assertEqual(out["error_type"], "allow_unverified")
        self.assertNotEqual(out["error_type"], "expect_unverified")
        self.assertTrue(out.get("full_text_omitted"))
        self.assertIn("allow_unverified:", out["text"])
        self.assertIn("allow_unverified", out["text"])

    def test_native_rpc_label_miss_returns_target_missing_taxonomy(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def state(self, app, **kwargs):
                return {"ok": True, "text": '[0] AXWindow "W"\n  [1] AXButton "Save"', "app": app}

            def _rpc(self, fn, *, retry=True):
                raise RuntimeError("RPC error -32602: Label not found: Nope. elementCount=2 axTrusted=true")

        out = Backend().act("W", {"label": "Nope", "expect": "x"})
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_type"], "target_missing")
        self.assertIn("reason: target_missing", out["text"])
        self.assertLess(len(out["text"]), 500)
        self.assertTrue(out.get("full_text_omitted"))

    def test_app_only_act_retries_cold_launch_window(self):
        calls = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        calls.append(kwargs)
                        if len(calls) == 1:
                            raise RuntimeError(f"No window for app: {app}")
                        return {
                            "app": app,
                            "text": "ready",
                            "screenshot": {"url": "file:///tmp/ready.png"},
                        }

                return fn(Client())

        out = Backend().act("Dictionary", {"app": "Dictionary"})
        self.assertTrue(out["ok"])
        self.assertTrue(out["verified"])
        self.assertTrue(any(call.get("raiseForInput") for call in calls))

    def test_mutating_act_without_expect_fails_before_dispatch(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                self.fail("must not dispatch")

        out = Backend().act("Calculator", {"label": "Equals"})
        self.assertFalse(out["ok"])
        self.assertFalse(out["dispatched"])
        self.assertEqual(out["error_type"], "verification_required")

    def test_failed_expectation_is_not_success(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        return {"windowId": 11, "text": '[1] AXStaticText value="Applications"'}

                    def click(self, app, **kwargs):
                        return {"ok": True, "method": "ax-press"}

                return fn(Client())

        out = Backend().act("Finder", {"label": "Apps", "expect": "Apps"})
        self.assertFalse(out["ok"])
        self.assertTrue(out["dispatched"])
        self.assertFalse(out["verified"])
        self.assertEqual(out["error_type"], "expect_unverified")

    def test_not_text_expectation_verifies_removal(self):
        before = '[1] AXStaticText value="Calculator"'
        after = '[1] AXStaticText value="Applications"'
        self.assertTrue(
            compact_mcp.expectation_is_new(
                {"not_text": "Calculator"}, before, after
            )
        )

    def test_value_expect_does_not_skip_sibling_text_and_lists_are_all_checked(self):
        state = {"elements": [
            {"element_index": 1, "role": "AXTextField", "label": "Name", "value": "Ada"},
            {"element_index": 2, "role": "AXTextField", "label": "Email", "value": "ada@example.com"},
        ]}
        before = ""
        after = '[1] AXTextField value="Ada"\n[2] AXStaticText value="saved"'
        both = {"value": {"label": "Name", "equals": "Ada"}, "text": "saved"}
        self.assertTrue(compact_mcp.expectation_is_new(both, before, after, None, state))
        self.assertFalse(compact_mcp.expectation_is_new(
            {"value": {"label": "Name", "equals": "Ada"}, "text": "missing"}, before, after, None, state
        ))
        expects = [
            {"value": {"label": "Name", "equals": "Ada"}},
            {"value": {"label": "Email", "equals": "ada@example.com"}},
        ]
        self.assertTrue(compact_mcp.expectation_is_new(expects, before, after, None, state))
        self.assertFalse(compact_mcp.expectation_is_new(expects, before, after, None, None))

    def test_named_control_expectation_requires_new_value(self):
        before = '[16] AXPopUpButton "style" value="Regular"'
        state = {"elements": [{"role": "AXPopUpButton", "label": "style", "value": "Bold"}]}
        expect = {"value": {"label": "style", "equals": "Bold"}}
        after = '[16] AXPopUpButton "style" value="Bold"'
        self.assertTrue(compact_mcp.expectation_is_new(expect, before, after, None, state))
        self.assertFalse(compact_mcp.expectation_is_new(expect, after, after, None, state))
        wrong = {"elements": [{"role": "AXPopUpButton", "label": "style", "value": "Regular"}]}
        self.assertFalse(compact_mcp.expectation_is_new(expect, before, before, None, wrong))

    def test_value_expect_matches_grouped_number(self):
        state = {"elements": [
            {"role": "AXTextField", "label": "Edit field", "value": "9,801"},
        ]}
        self.assertTrue(compact_mcp.expectation_is_new(
            {"value": {"label": "Edit field", "equals": "9801"}}, "", "", None, state
        ))

    def test_focus_checkbox_and_wait_reresolve_stay_pinned(self):
        clicks = []
        fills = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def __init__(self):
                        self.snaps = [
                            {"text": "", "elements": []},
                            {"text": "", "elements": [
                                {"element_index": 1, "role": "AXCheckBox", "label": "Bacon", "value": 0},
                                {"element_index": 9, "role": "AXTextField", "label": "City", "value": ""},
                            ]},
                            {"text": "", "elements": [
                                {"element_index": 4, "role": "AXTextField", "label": "City", "value": ""},
                            ]},
                            {"text": '[4] AXTextField value="Pune"', "elements": [
                                {"element_index": 4, "role": "AXTextField", "label": "City", "value": "Pune"},
                            ]},
                        ]

                    def get_app_state(self, app, **kwargs):
                        if kwargs.get("raiseForInput"):
                            return {"app": app, "text": "front", "windowId": 44, "elements": []}
                        snap = self.snaps.pop(0)
                        return {"app": app, "windowId": 44, **snap}

                    def execute_plan(self, app, steps, **kwargs):
                        raise AssertionError(f"sequential plan must not execute_plan {kwargs}")

                    def click(self, app, **kwargs):
                        clicks.append(kwargs)
                        return {"ok": True, "method": "ax-press"}

                    def set_value(self, app, element, value, window_id=None):
                        fills.append((element, value, window_id))
                        return {"ok": True, "method": "ax-set-value"}

                return fn(Client())

        out = Backend().act("App", {
            "steps": [
                {"op": "focus"},
                {"wait": 0},
                {"action": "set_checked", "label": "Bacon", "checked": False},
                {"action": "set_value", "label": "City", "value": "Pune"},
            ],
            "expect": [{"value": {"label": "City", "equals": "Pune"}}],
        })
        self.assertEqual(clicks, [])
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(fills, [(4, "Pune", 44)])

    def test_set_checked_readback_refuses_when_click_ignored(self):
        """Radio/checkbox click that leaves value unchanged must not ok:true (r11c #4)."""
        clicks = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        return {
                            "app": app,
                            "windowId": 44,
                            "text": "form",
                            "elements": [
                                {"element_index": 1, "role": "AXCheckBox", "label": "Bacon", "value": 1},
                            ],
                        }

                    def click(self, app, **kwargs):
                        clicks.append(kwargs)
                        return {"ok": True, "method": "ax-press"}

                    def execute_plan(self, app, steps, **kwargs):
                        raise AssertionError("must stay sequential")

                return fn(Client())

        out = Backend().act("App", {
            "steps": [
                {"action": "set_checked", "label": "Bacon", "checked": False},
            ],
            "expect": "x",
            "allow_unverified": True,
        })
        self.assertEqual(len(clicks), 1, clicks)
        self.assertFalse(out.get("dispatched"), out)
        blob = str(out).lower()
        self.assertIn("readback", blob)

    def test_execute_plan_keyboard_pins_observed_window(self):
        """execute_plan for key-only must pass observed windowId (r11c #3)."""
        plans = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def get_app_state(self, app, **kwargs):
                        return {
                            "app": app,
                            "windowId": 77,
                            "text": "doc",
                            "elements": [
                                {"element_index": 0, "role": "AXTextArea", "label": "Body", "value": "hi"},
                            ],
                        }

                    def press_key(self, app, key, window_id=None):
                        raise AssertionError("key-only should use execute_plan")

                    def execute_plan(self, app, steps, **kwargs):
                        plans.append((app, steps, kwargs))
                        return {
                            "ok": True,
                            "results": [{"ok": True, "method": "cgevent-pid"}],
                            "before": {"text": "doc"},
                            "after": {"text": "x"},
                        }

                return fn(Client())

        out = Backend().act("App", {
            "steps": [{"key": "Delete"}],
            "expect": "x",
            "allow_unverified": True,
        })
        self.assertEqual(len(plans), 1, plans)
        self.assertEqual(plans[0][2].get("window_id"), 77, plans)
        self.assertTrue(out.get("dispatched"), out)

    def test_sequential_press_key_pins_observed_window(self):
        """Sequential keyboard after set_checked must pin windowId (r11c #3)."""
        presses = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        return {
                            "app": app,
                            "windowId": 77,
                            "text": "form",
                            "elements": [
                                {"element_index": 1, "role": "AXCheckBox", "label": "Bacon", "value": 0},
                            ],
                        }

                    def press_key(self, app, key, window_id=None):
                        presses.append((app, key, window_id))
                        return {"ok": True, "method": "cgevent-pid"}

                    def click(self, app, **kwargs):
                        return {"ok": True, "method": "ax-press"}

                    def execute_plan(self, app, steps, **kwargs):
                        raise AssertionError("set_checked forces sequential")

                return fn(Client())

        out = Backend().act("App", {
            "steps": [
                {"action": "set_checked", "label": "Bacon", "checked": False},
                {"key": "Delete"},
            ],
            "expect": "x",
            "allow_unverified": True,
        })
        self.assertEqual(presses, [("App", "Delete", 77)], presses)
        self.assertTrue(out.get("dispatched"), out)

    def test_state_dispatches_in_process_without_cli(self):

        calls = []

        class Backend:
            def state(self, app, **kwargs):
                calls.append((app, kwargs))
                return {"ok": True, "text": "7"}

        original = compact_mcp._BACKEND
        compact_mcp._BACKEND = Backend()
        try:
            payload = compact_mcp._state_payload(
                {"app": "Calculator", "query": "7", "diff": True, "max": 12}
            )
        finally:
            compact_mcp._BACKEND = original
        self.assertEqual(payload, {"ok": True, "text": "7"})
        self.assertEqual(
            calls,
            [
                (
                    "Calculator",
                    {"query": "7", "diff": True, "max_elements": 12, "screenshot": False},
                )
            ],
        )

    def test_act_dispatches_plan_in_process_without_cli(self):
        calls = []

        class Backend:
            def act(self, app, arguments):
                calls.append((app, arguments))
                return {"ok": True, "verified": True}

        arguments = {
            "app": "Calculator",
            "steps": [{"label": "7"}],
            "expect": "7",
        }
        original = compact_mcp._BACKEND
        compact_mcp._BACKEND = Backend()
        try:
            payload = compact_mcp.handle_act(arguments)
        finally:
            compact_mcp._BACKEND = original
        self.assertEqual(payload, {"ok": True, "verified": True})
        self.assertEqual(calls, [("Calculator", arguments)])

    def test_catalog_includes_read_only_sessions(self):
        names = [tool["name"] for tool in compact_mcp.tool_schemas()]
        self.assertEqual(names, FIVE)
        self.assertFalse(hasattr(compact_mcp, "run_cli"))
        self.assertNotIn("handle_start_session", dir(compact_mcp))

    def test_instructions_encode_two_wall_clocks(self):
        text = compact_mcp.INSTRUCTIONS
        self.assertIn("Two wall clocks", text)
        self.assertIn("every known same-app step in one act", text)
        self.assertIn("Act-first", text)
        self.assertIn("Do not call verify", text)
        self.assertIn("compact AX delta", text)
        self.assertIn("Dispatch ok is never proof", text)
        self.assertIn("no desktop-global click", text)
        self.assertIn("fails the old trace", text)
        self.assertIn("app-agnostic fast_path grader", text)
        self.assertIn("CUAService", text)
        self.assertIn("ax_timeout", text)
        self.assertIn("Fallback only on miss", text)
        self.assertIn("empty AX, Stage Manager thumb", text)
        self.assertIn("screenshot:true", text)
        act = next(tool for tool in compact_mcp.tool_schemas() if tool["name"] == "act")
        self.assertIn("One native plan", act["description"])
        self.assertIn("Exact paths", act["description"])
        self.assertIn("max 50", act["description"])
        self.assertIn("outputSchema", act)
        props = act["inputSchema"]["properties"]
        self.assertEqual(props["x"]["type"], "number")
        self.assertEqual(props["y"]["type"], "number")
        self.assertEqual(props["wait"]["type"], "number")
        step_props = props["steps"]["items"]["properties"]
        self.assertEqual(step_props["x"]["type"], "number")
        self.assertEqual(step_props["wait"]["type"], "number")
        self.assertIn("open", step_props["op"]["enum"])
        self.assertIn("scroll", step_props["op"]["enum"])
        self.assertEqual(step_props["path"]["type"], "string")
        self.assertEqual(step_props["value"]["type"], "string")
        self.assertEqual(step_props["checked"]["type"], "boolean")
        self.assertEqual(props["expect"]["oneOf"][1]["properties"]["value"]["type"], "object")

    def test_instructions_report_requested_facts_before_cleanup(self):
        self.assertIn("preserve and report it before confirming completion or cleanup", compact_mcp.INSTRUCTIONS)

    def test_exact_path_uses_one_native_plan_and_verifies_result(self):
        calls = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def execute_plan(self, app, steps):
                        calls.append((app, steps))
                        return {
                            "ok": True,
                            "before": {"text": '[1] AXStaticText value="apps"'},
                            "after": {"text": '[1] AXStaticText value="voice-cua-agent"'},
                            "results": [{
                                "ok": True,
                                "method": "workspace-open",
                                "path": "/tmp/voice-cua-agent",
                            }],
                        }

                return fn(Client())

        out = Backend().act("Finder", {
            "steps": [{"op": "open", "path": "/tmp/voice-cua-agent"}],
            "expect": [
                {"path": "/tmp/voice-cua-agent"},
                {"text": "voice-cua-agent"},
            ],
        })
        self.assertTrue(out["ok"])
        self.assertTrue(out["verified"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1][0]["method"], "open_item")
        self.assertEqual(calls[0][1][0]["params"]["path"], "/tmp/voice-cua-agent")

    def test_act_omits_screenshots_when_expect_verified(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def __init__(self):
                        self.n = 0

                    def get_app_state(self, app, **kwargs):
                        self.n += 1
                        value = "0" if self.n == 1 else "7"
                        return {
                            "text": f'[1] AXStaticText value="{value}"',
                            "screenshot": {"url": f"file:///tmp/shot{self.n}.png"},
                        }

                    def click(self, app, **kwargs):
                        return {"ok": True, "method": "ax-press"}

                return fn(Client())

        out = Backend().act(
            "Calculator", {"steps": [{"label": "7"}], "expect": "7"}
        )
        self.assertIsNone(out.get("screenshot_before"))
        self.assertIsNone(out.get("screenshot_after"))
        self.assertIsNone(out.get("screenshot"))
        self.assertTrue(out["verified"])

    def test_act_keeps_screenshot_for_empty_ax(self):
        fetches = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        fetches.append(kwargs)
                        return {
                            "text": "",
                            "screenshot": {"url": "file:///tmp/empty.png"}
                            if kwargs.get("includeScreenshot")
                            else None,
                        }

                    def click(self, app, **kwargs):
                        return {"ok": False, "error": "Label not found"}

                return fn(Client())

        out = Backend().act(
            "Preview", {"steps": [{"label": "Ink"}], "expect": "signed"}
        )
        self.assertFalse(out["ok"])
        self.assertEqual(out["screenshot"]["url"], "file:///tmp/empty.png")
        self.assertTrue(any(item.get("includeScreenshot") is True for item in fetches))

    def test_act_keeps_screenshot_for_stage_manager_thumb(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def __init__(self):
                        self.n = 0

                    def get_app_state(self, app, **kwargs):
                        self.n += 1
                        value = "0" if self.n == 1 else "7"
                        return {
                            "text": f'[1] AXStaticText value="{value}"',
                            "windowWidth": 30,
                            "windowHeight": 79,
                            "screenshot": {"url": "file:///tmp/thumb.png"},
                        }

                    def click(self, app, **kwargs):
                        return {"ok": True, "method": "ax-press"}

                return fn(Client())

        out = Backend().act(
            "Calculator", {"steps": [{"label": "7"}], "expect": "7"}
        )
        self.assertTrue(out["verified"])
        self.assertEqual(out["screenshot"]["url"], "file:///tmp/thumb.png")

    def test_act_stops_after_first_failed_step(self):
        clicks = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        return {"text": '[1] AXStaticText value="0"'}

                    def click(self, app, **kwargs):
                        clicks.append(kwargs.get("label"))
                        if kwargs.get("label") == "Miss":
                            return {"ok": False, "error": "Label not found"}
                        return {"ok": True, "method": "ax-press"}

                return fn(Client())

        out = Backend().act(
            "Calculator",
            {
                "steps": [
                    {"label": "All Clear"},
                    {"label": "Miss"},
                    {"label": "Equals"},
                ],
                "expect": "0",
            },
        )
        self.assertFalse(out["ok"])
        self.assertEqual(clicks, ["All Clear", "Miss"])
        self.assertEqual(out["failure"]["completed_steps"], 1)
        self.assertEqual(out["failure"]["failed_step"], 2)

    def test_act_fails_closed_on_null_click_point(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        return {"text": '[1] AXStaticText value="0"'}

                    def click(self, app, **kwargs):
                        return {
                            "ok": True,
                            "method": "cgevent-click",
                            "point": {"x": None, "y": None},
                        }

                return fn(Client())

        out = Backend().act("App", {"steps": [{"element": 1}], "expect": "0"})
        self.assertFalse(out["ok"])
        self.assertIn("nonfinite click point", str(out.get("failure")))
        self.assertEqual(out["failure"]["failed_step"], 1)

    def test_act_set_value_by_label_and_expect_value(self):
        """compile_cua schema (action/label/value + expect.value) must dispatch fills, not clicks."""
        calls = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def __init__(self):
                        self.n = 0

                    def get_app_state(self, app, **kwargs):
                        self.n += 1
                        email = "ada@example.com" if self.n >= 2 else ""
                        name = "Ada Lovelace" if self.n >= 2 else ""
                        return {
                            "text": f'[1] AXTextField value="{name}"\n[2] AXTextField value="{email}"',
                            "elements": [
                                {"element_index": 1, "role": "AXTextField", "label": "Full name", "value": name},
                                {"element_index": 2, "role": "AXTextField", "label": "Email", "value": email},
                            ],
                            "screenshot": {"url": "file:///tmp/s.png"},
                        }

                    def set_value(self, app, element, value):
                        calls.append(("set_value", app, element, value))
                        return {"ok": True, "method": "ax-set-value"}

                    def click(self, app, **kwargs):
                        calls.append(("click", kwargs))
                        raise AssertionError("set_value-by-label must not fall through to click")

                return fn(Client())

        out = Backend().act(
            "System Settings",
            {
                "steps": [{"action": "set_value", "label": "Full name", "value": "Ada Lovelace"}],
                "expect": {"value": {"label": "Email", "equals": "ada@example.com"}},
            },
        )
        self.assertTrue(out.get("ok"), out)
        self.assertTrue(out.get("verified"), out)
        self.assertEqual(calls, [("set_value", "System Settings", 1, "Ada Lovelace")])
        evil = Backend().act(
            "System Settings",
            {
                "steps": [{"action": "set_value", "label": "Full name", "value": "Ada Lovelace"}],
                "expect": {"value": {"label": "Email", "equals": "ada@example.com.evil"}},
            },
        )
        self.assertFalse(evil.get("verified"))
        self.assertFalse(evil.get("ok"))

    def test_native_plan_resolves_label_fill_and_expect_uses_elements(self):
        """execute_plan fills must compile with element_index; after carries elements (r8 #2/#3)."""
        plans = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def get_app_state(self, app, **kwargs):
                        return {
                            "text": '[1] AXTextField "Full name"',
                            "elements": [
                                {"element_index": 1, "role": "AXTextField", "label": "Full name", "value": ""},
                                {"element_index": 2, "role": "AXTextField", "label": "Email", "value": "ada@example.com"},
                            ],
                        }

                    def execute_plan(self, app, steps):
                        plans.append(list(steps))
                        return {
                            "ok": True,
                            "before": {
                                "text": "",
                                "elements": [
                                    {"element_index": 1, "role": "AXTextField", "label": "Full name", "value": ""},
                                    {"element_index": 2, "role": "AXTextField", "label": "Email", "value": ""},
                                ],
                            },
                            "after": {
                                "text": "Ada",
                                "elements": [
                                    {"element_index": 1, "role": "AXTextField", "label": "Full name", "value": "Ada Lovelace"},
                                    {"element_index": 2, "role": "AXTextField", "label": "Email", "value": "ada@example.com"},
                                ],
                            },
                            "results": [{"ok": True, "method": "set_value"}],
                        }

                return fn(Client())

        out = Backend().act(
            "System Settings",
            {
                "steps": [{"action": "set_value", "label": "Full name", "value": "Ada Lovelace"}],
                "expect": {"value": {"label": "Full name", "equals": "Ada Lovelace"}},
            },
        )
        self.assertTrue(out.get("ok"), out)
        self.assertTrue(out.get("verified"), out)
        self.assertEqual(len(plans), 1)
        step = plans[0][0]
        self.assertEqual(step["method"], "set_value")
        self.assertEqual(step["params"].get("element_index"), 1)
        self.assertNotIn("label", step["params"])
        # Missing label fails loud before execute_plan.
        plans.clear()
        miss = Backend().act(
            "System Settings",
            {
                "steps": [{"action": "set_value", "label": "Nope", "value": "x"}],
                "expect": {"value": {"label": "Full name", "equals": "Ada Lovelace"}},
            },
        )
        self.assertFalse(miss.get("ok"))
        self.assertIn("field not found", miss.get("error", ""))
        self.assertEqual(plans, [])

    def test_act_ambiguous_duplicate_label_fails_loud(self):
        """Duplicate field labels must not silently pick the first (r9 #4)."""
        plans = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def get_app_state(self, app, **kwargs):
                        return {
                            "text": '[1] AXTextField "Name"\n[3] AXTextField "Name"',
                            "elements": [
                                {"element_index": 1, "role": "AXTextField", "label": "Name", "value": ""},
                                {"element_index": 3, "role": "AXTextField", "label": "Name", "value": ""},
                            ],
                        }

                    def execute_plan(self, app, steps):
                        plans.append(list(steps))
                        raise AssertionError("ambiguous label must fail before execute_plan")

                    def set_value(self, app, element, value):
                        raise AssertionError("ambiguous label must not dispatch set_value")

                return fn(Client())

        out = Backend().act(
            "App",
            {
                "steps": [{"action": "set_value", "label": "Name", "value": "Ada"}],
                "expect": {"value": {"label": "Name", "equals": "Ada"}},
            },
        )
        self.assertFalse(out.get("ok"))
        self.assertFalse(out.get("dispatched"))
        self.assertIn("ambiguous label", out.get("error", ""))
        self.assertEqual(plans, [])

    def test_act_label_fill_after_click_skips_stale_plan_snapshot(self):
        """Nav/click before a label fill must re-resolve (not one pre-plan snap) (r9 #3)."""
        plans = []
        states = []
        set_values = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def __init__(self):
                        self.n = 0

                    def get_app_state(self, app, **kwargs):
                        self.n += 1
                        states.append(self.n)
                        if self.n == 1:
                            # before click
                            return {
                                "text": '[1] AXButton "Next"',
                                "elements": [
                                    {"element_index": 1, "role": "AXButton", "label": "Next", "value": ""},
                                ],
                            }
                        # after click: form fields appear; Email at index 5
                        return {
                            "text": '[5] AXTextField "Email"',
                            "elements": [
                                {"element_index": 5, "role": "AXTextField", "label": "Email", "value": "ada@example.com"},
                            ],
                        }

                    def execute_plan(self, app, steps):
                        plans.append(list(steps))
                        raise AssertionError("mutation-before-fill must not use stale execute_plan compile")

                    def click(self, app, **kwargs):
                        return {"ok": True, "method": "ax-press"}

                    def set_value(self, app, element, value):
                        set_values.append((element, value))
                        return {"ok": True, "method": "ax-set-value"}

                return fn(Client())

        out = Backend().act(
            "App",
            {
                "steps": [
                    {"label": "Next"},
                    {"action": "set_value", "label": "Email", "value": "ada@example.com"},
                ],
                "expect": {"value": {"label": "Email", "equals": "ada@example.com"}},
            },
        )
        self.assertTrue(out.get("ok"), out)
        self.assertEqual(plans, [])
        self.assertEqual(set_values, [(5, "ada@example.com")])
        self.assertGreaterEqual(len(states), 2)

    def test_act_second_label_fill_re_resolves_after_first_fill(self):
        """A fill can reorder the form; the next label fill re-resolves (r10 #2)."""
        set_values = []
        plans = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        if not set_values:
                            els = [
                                {"element_index": 2, "role": "AXTextField", "label": "Country", "value": ""},
                                {"element_index": 3, "role": "AXTextField", "label": "City", "value": ""},
                            ]
                        else:
                            # Country fill inserted a State field; City moved to 4.
                            els = [
                                {"element_index": 2, "role": "AXTextField", "label": "Country", "value": "IN"},
                                {"element_index": 3, "role": "AXTextField", "label": "State", "value": ""},
                                {"element_index": 4, "role": "AXTextField", "label": "City",
                                 "value": "Pune" if len(set_values) > 1 else ""},
                            ]
                        return {"text": "", "elements": els}

                    def execute_plan(self, app, steps):
                        plans.append(list(steps))
                        raise AssertionError("fill-after-fill must not run a pre-compiled plan")

                    def set_value(self, app, element, value):
                        set_values.append((element, value))
                        return {"ok": True, "method": "ax-set-value"}

                return fn(Client())

        out = Backend().act(
            "App",
            {
                "steps": [
                    {"action": "set_value", "label": "Country", "value": "IN"},
                    {"action": "set_value", "label": "City", "value": "Pune"},
                ],
                "expect": {"value": {"label": "City", "equals": "Pune"}},
            },
        )
        self.assertEqual(plans, [])
        self.assertEqual(set_values, [(2, "IN"), (4, "Pune")])
        self.assertTrue(out.get("ok"), out)

    def test_act_expect_already_true_before_is_not_verified(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        return {
                            "text": '[16] AXTextArea value="the event horizon is a boundary"',
                            "screenshot": {"url": "file:///tmp/s.png"},
                        }

                    def set_value(self, app, element, value):
                        return {"ok": True, "method": "ax-set-value"}

                return fn(Client())

        out = Backend().act(
            "App",
            {"steps": [{"element": 35, "text": "Idea"}], "expect": "event horizon"},
        )
        self.assertFalse(out["ok"])
        self.assertTrue(out["dispatched"])
        self.assertFalse(out["verified"])

    def test_act_does_not_fetch_screenshot_when_expect_verified(self):
        calls = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def __init__(self):
                        self.n = 0

                    def get_app_state(self, app, **kwargs):
                        calls.append(kwargs)
                        self.n += 1
                        value = "0" if self.n == 1 else "7"
                        return {
                            "text": f'[1] AXStaticText value="{value}"',
                            "screenshot": None,
                        }

                    def click(self, app, **kwargs):
                        return {"ok": True, "method": "ax-press"}

                return fn(Client())

        out = Backend().act("App", {"steps": [{"label": "7"}], "expect": "7"})
        self.assertTrue(out["verified"])
        self.assertIsNone(out.get("screenshot"))
        self.assertFalse(any(item.get("includeScreenshot") is True for item in calls))

    def test_typed_failure_omits_screenshots(self):
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client(PlanRPCFixture):
                    def get_app_state(self, app, **kwargs):
                        return {
                            "text": '[1] AXStaticText value="0"',
                            "screenshot": {"url": "file:///tmp/fail.png"},
                        }

                    def click(self, app, **kwargs):
                        return {"ok": False, "error": "Label not found"}

                return fn(Client())

        out = Backend().act(
            "Calculator", {"steps": [{"label": "Nope"}], "expect": "7"}
        )
        self.assertFalse(out["ok"])
        self.assertEqual(out["error_type"], "target_missing")
        self.assertIsNone(out.get("screenshot"))

    def test_unmatched_label_with_and_without_expect_fails_closed_before_dispatch(self):
        """Unmatched label must fail closed before dispatch, never falling back to coordinate click."""
        rpc_calls = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def get_app_state(self, app, **kwargs):
                        return {"text": '[0] AXWindow "Untitled"\n[1] AXTextArea "ACU baseline: hello, 123!"'}

                    def execute_plan(self, app, steps, **kwargs):
                        rpc_calls.append(("execute_plan", steps))
                        step = steps[0]
                        params = step.get("params") or {}
                        if params.get("x") is not None and params.get("y") is not None:
                            return {
                                "ok": True,
                                "before": {"text": '[0] AXWindow "Untitled"\n[1] AXTextArea "ACU baseline: hello, 123!"'},
                                "after": {"text": '[0] AXWindow "Untitled"\n[1] AXTextArea "ACU baseline: hello, 123!"'},
                                "results": [{"ok": True, "method": "cgevent-click-pid", "point": {"x": params["x"], "y": params["y"]}}],
                            }
                        raise RuntimeError(
                            f"RPC error -32602: Label not found: {params.get('label')}. elementCount=2 axTrusted=true"
                        )

                return fn(Client())

        no_expect = Backend().act(
            "TextEdit",
            {"op": "click", "label": "Skydive nonexistent test control 8472", "x": 120, "y": 240},
        )
        self.assertFalse(no_expect["ok"])
        self.assertFalse(no_expect["dispatched"])
        self.assertEqual(no_expect["error_type"], "verification_required")
        self.assertEqual(rpc_calls, [])

        with_expect = Backend().act(
            "TextEdit",
            {
                "op": "click",
                "label": "Skydive nonexistent test control 8472",
                "x": 120,
                "y": 240,
                "expect": {"text": "ACU baseline: hello, 123!"},
            },
        )
        self.assertFalse(with_expect["ok"])
        self.assertFalse(with_expect["dispatched"])
        self.assertFalse(with_expect["verified"])
        self.assertEqual(with_expect["error_type"], "target_missing")
        self.assertEqual(len(rpc_calls), 1)
        sent_params = rpc_calls[0][1][0]["params"]
        self.assertNotIn("x", sent_params)
        self.assertNotIn("y", sent_params)



    def _act_with_click_refusal(self, message, error_type):
        """MCP act whose native execute_plan click raises the service refusal."""
        from cua_client import RPCError

        calls = []

        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def get_app_state(self, app, **kwargs):
                        return {"text": '[0] AXWindow "Doc"\n[1] AXButton "Save"\n[2] AXButton "Save"'}

                    def execute_plan(self, app, steps, **kwargs):
                        calls.append(steps)
                        raise RPCError(-32602, message, error_type=error_type)

                    def click(self, app, **kwargs):
                        calls.append(kwargs)
                        raise RPCError(-32602, message, error_type=error_type)

                return fn(Client())

        out = Backend().act(
            "App", {"steps": [{"label": "Save"}], "expect": {"text": "Saved"}}
        )
        return out, calls

    def test_act_click_ambiguous_label_reports_ambiguous_target(self):
        out, calls = self._act_with_click_refusal(
            'ambiguous_target: label Save matches 2 controls: [1] AXButton "Save"; '
            '[2] AXButton "Save". Nothing clicked; retry with element_index of the intended control.',
            "ambiguous_target",
        )
        self.assertEqual(len(calls), 1)
        self.assertFalse(out.get("ok"))
        self.assertFalse(out.get("dispatched"))
        self.assertEqual(out.get("error_type"), "ambiguous_target")
        self.assertIn("[2] AXButton", str(out.get("failure")))
        self.assertIn("element_index", out.get("text", "") + str(out.get("failure")))

    def test_act_click_weak_label_reports_weak_match(self):
        out, calls = self._act_with_click_refusal(
            'weak_match: label Clear matches only by alias: [0] AXButton "All Clear". '
            "Nothing clicked; retry with that exact label or its element_index.",
            "weak_match",
        )
        self.assertEqual(len(calls), 1)
        self.assertFalse(out.get("ok"))
        self.assertFalse(out.get("dispatched"))
        self.assertEqual(out.get("error_type"), "weak_match")
        self.assertIn("All Clear", str(out.get("failure")))


    def test_act_later_step_refusal_keeps_earlier_step_dispatched(self):
        """Step 1 ran, step 2 label unmatched: report partial dispatch + failed step."""
        class Backend(compact_mcp.CUABackend):
            def __init__(self):
                pass

            def _rpc(self, fn, *, retry=True):
                class Client:
                    def get_app_state(self, app, **kwargs):
                        return {"text": '[0] AXWindow "Doc"\n[1] AXButton "Save"'}

                    def execute_plan(self, app, steps, **kwargs):
                        return {
                            "ok": False,
                            "failed_step": 2,
                            "dispatched": True,
                            "before": {"text": '[0] AXWindow "Doc"\n[1] AXButton "Save"'},
                            "after": {"text": '[0] AXWindow "Doc"\n[1] AXButton "Save"'},
                            "results": [
                                {"ok": True, "dispatched": True, "method": "ax-press", "element_index": 1},
                                {"ok": False, "dispatched": False, "step": 2, "method": "click",
                                 "error": "RPC error -32602: Label not found: Nope. elementCount=2 axTrusted=true"},
                            ],
                        }

                return fn(Client())

        out = Backend().act(
            "App",
            {"steps": [{"label": "Save"}, {"label": "Nope"}], "expect": {"text": "Saved"}},
        )
        self.assertFalse(out.get("ok"))
        self.assertTrue(out.get("dispatched"), out)
        self.assertTrue(out.get("partial"), out)
        self.assertEqual(out.get("failed_step"), 2)
        self.assertEqual(out.get("error_type"), "target_missing")
        self.assertEqual((out.get("failure") or {}).get("completed_steps"), 1)

class CompactMcpSpecTests(unittest.TestCase):
    def test_legacy_initialize_tools_list_shape(self):
        listed = compact_mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {},
            }
        )
        init = compact_mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-11-25",
                    "capabilities": {},
                    "clientInfo": {"name": "test", "version": "0"},
                },
            }
        )
        ping = compact_mcp.handle_rpc({"jsonrpc": "2.0", "id": 3, "method": "ping"})
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(init["result"]["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(init["result"]["serverInfo"]["name"], "agent-computer-use")
        self.assertIn("instructions", init["result"])
        self.assertNotIn("resultType", init["result"])
        names = [tool["name"] for tool in listed["result"]["tools"]]
        self.assertEqual(names, FIVE)
        self.assertNotIn("resultType", listed["result"])
        self.assertEqual(ping["result"], {})
        self.assertIsNone(
            compact_mcp.handle_rpc(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            )
        )

    def test_modern_discover_and_tools_list_shape(self):
        discover = compact_mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": "discover-1",
                "method": "server/discover",
                "params": {"_meta": MODERN_META},
            }
        )
        listed = compact_mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {"_meta": MODERN_META},
            }
        )
        result = discover["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertEqual(result["supportedVersions"][0], compact_mcp.MODERN_VERSION)
        self.assertIn(compact_mcp.MODERN_VERSION, result["supportedVersions"])
        self.assertEqual(result["cacheScope"], "public")
        self.assertIsInstance(result["ttlMs"], int)
        self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(
            result["_meta"]["io.modelcontextprotocol/serverInfo"]["name"],
            "agent-computer-use",
        )
        listed_result = listed["result"]
        self.assertEqual(listed_result["resultType"], "complete")
        self.assertEqual(listed_result["cacheScope"], "public")
        self.assertIsInstance(listed_result["ttlMs"], int)
        self.assertEqual([tool["name"] for tool in listed_result["tools"]], FIVE)
        for tool in listed_result["tools"]:
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_unsupported_modern_version(self):
        reply = compact_mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/list",
                "params": {
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": "1900-01-01",
                        "io.modelcontextprotocol/clientCapabilities": {},
                    }
                },
            }
        )
        self.assertEqual(reply["error"]["code"], -32022)
        self.assertIn(compact_mcp.MODERN_VERSION, reply["error"]["data"]["supported"])

    def test_call_tool_includes_structured_content(self):
        original = compact_mcp.HANDLERS["act"]
        compact_mcp.HANDLERS["act"] = lambda _args: {
            "ok": True,
            "verified": True,
            "expect": "64",
        }
        try:
            result = compact_mcp.call_tool(
                "act",
                {"app": "Calculator", "label": "Equals", "expect": "64"},
                modern=True,
            )
        finally:
            compact_mcp.HANDLERS["act"] = original
        self.assertEqual(result["structuredContent"]["expect"], "64")
        self.assertIn("64", result["content"][0]["text"])
        self.assertFalse(result["isError"])
        self.assertEqual(result["resultType"], "complete")

    def test_modern_unknown_tool_is_protocol_error(self):
        reply = compact_mcp.handle_rpc(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "list_apps", "arguments": {}, "_meta": MODERN_META},
            }
        )
        self.assertEqual(reply["error"]["code"], -32602)


class CompactMcpProtocolTests(unittest.TestCase):
    def test_script_legacy_initialize_lists_tools(self):
        proc = _spawn([sys.executable, "-u", str(SCRIPT)])
        try:
            _send(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "0"},
                    },
                },
            )
            init = _recv(proc)
            _send(proc, {"jsonrpc": "2.0", "method": "notifications/initialized"})
            _send(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            listed = _recv(proc)
            _send(proc, {"jsonrpc": "2.0", "id": 3, "method": "ping"})
            ping = _recv(proc)
        finally:
            _close(proc)
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual(init["result"]["serverInfo"]["name"], "agent-computer-use")
        self.assertEqual(init["result"]["capabilities"]["tools"], {"listChanged": False})
        self.assertEqual([tool["name"] for tool in listed["result"]["tools"]], FIVE)
        self.assertEqual(ping["result"], {})

    def test_script_reads_content_length_writes_ndjson(self):
        self.assertTrue(os.access(LAUNCHER, os.X_OK))
        proc = _spawn([sys.executable, str(SCRIPT)])
        try:
            _send(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "capabilities": {},
                        "clientInfo": {"name": "test", "version": "0"},
                    },
                },
                framing="lsp",
            )
            init = _recv(proc)
            _send(
                proc,
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
                framing="lsp",
            )
            listed = _recv(proc)
        finally:
            _close(proc)
        self.assertEqual(init["result"]["protocolVersion"], "2025-11-25")
        self.assertEqual([tool["name"] for tool in listed["result"]["tools"]], FIVE)

    def test_script_modern_discover_lists_tools(self):
        proc = _spawn([sys.executable, str(SCRIPT)])
        try:
            _send(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": "discover-1",
                    "method": "server/discover",
                    "params": {"_meta": MODERN_META},
                },
            )
            discover = _recv(proc)
            _send(
                proc,
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/list",
                    "params": {"_meta": MODERN_META},
                },
            )
            listed = _recv(proc)
        finally:
            _close(proc)
        self.assertEqual(discover["result"]["resultType"], "complete")
        self.assertEqual(discover["result"]["supportedVersions"][0], "2026-07-28")
        self.assertEqual(listed["result"]["resultType"], "complete")
        self.assertEqual([tool["name"] for tool in listed["result"]["tools"]], FIVE)


class ExpectVerifiedTests(unittest.TestCase):
    def test_keypad_zero_does_not_false_green_display(self):
        tree = (
            '[0] AXWindow "Calculator"\n'
            '[1] AXStaticText value="3×"\n'
            '[2] AXButton "0" [pressable]\n'
            '[3] AXButton "1" [pressable]\n'
        )
        self.assertFalse(compact_mcp.expect_verified("0", tree))
        self.assertTrue(compact_mcp.expect_verified("3×", tree))

    def test_bold_toggle_verifies_changed_control_value(self):
        before = '[1] AXButton "Bold" value="0" [pressable]'
        after = '[1] AXButton "Bold" value="1" [pressable]'
        self.assertTrue(compact_mcp.expectation_is_new("1", before, after))
        self.assertFalse(compact_mcp.expectation_is_new("1", after, after))

    def test_empty_expect_is_verified(self):
        self.assertTrue(compact_mcp.expect_verified("", "[1] AXButton \"0\""))

    def test_unicode_hyphen_matches_ascii_wifi(self):
        tree = '[1] AXStaticText value="Wi\u2011Fi"'
        self.assertTrue(compact_mcp.expect_verified("Wi-Fi", tree))

    def test_bidi_mark_in_static_text(self):
        tree = '[1] AXStaticText value="\u200eChats"'
        self.assertTrue(compact_mcp.expect_verified("Chats", tree))

    def test_unrelated_button_titles_do_not_verify(self):
        tree = (
            '[0] AXWindow "Calculator"\n'
            '[16] AXButton "All Clear" [pressable]\n'
            '[30] AXButton "Add" [pressable]\n'
            '[34] AXButton "Equals" [pressable]\n'
            '[36] AXStaticText value="4"\n'
        )
        self.assertTrue(compact_mcp.expect_verified("4", tree))
        self.assertFalse(compact_mcp.expect_verified("Add", tree))
        self.assertFalse(compact_mcp.expect_verified("Equals", tree))
        self.assertFalse(compact_mcp.expect_verified("All Clear", tree))

    def test_wrong_display_value_is_not_verified(self):
        tree = '[1] AXStaticText value="2+2"\n[2] AXStaticText value="4"\n'
        self.assertFalse(compact_mcp.expect_verified("5", tree))
        self.assertFalse(compact_mcp.expect_verified("10", tree))

    def test_needle_zero_does_not_substring_ten(self):
        tree = '[1] AXStaticText value="10"'
        self.assertFalse(compact_mcp.expect_verified("0", tree))
        self.assertTrue(compact_mcp.expect_verified("10", tree))

    def test_table_cell_value_verifies(self):
        tree = (
            '[31] AXCell "The crew logged swell, wind, and visibility before the evening run."\n'
            '[11] AXButton "Table" [pressable]\n'
        )
        self.assertTrue(compact_mcp.expect_verified("crew logged swell", tree))
        self.assertFalse(compact_mcp.expect_verified("Table", tree))
        tree = '[18] AXTextArea value="battle-long-line-one battle-long-line-two battle-long-lin..."'
        self.assertFalse(
            compact_mcp.expect_verified(
                "battle-long-line-one battle-long-line-two battle-long-line-three",
                tree,
            )
        )
        self.assertTrue(compact_mcp.expect_verified("battle-long-line-one", tree))
        self.assertFalse(compact_mcp.expect_verified("unseen prefix battle-long-line-one battle-long-line-two battle-long-lin", tree))
        tree = (
            '[0] AXWindow "Untitled"\n'
            '[17] AXTextArea value="batch-cross-app"\n'
            '[2] AXButton "Open" [pressable]\n'
        )
        self.assertTrue(compact_mcp.expect_verified("batch-cross-app", tree))
        self.assertFalse(compact_mcp.expect_verified("Open", tree))

    def test_expect_same_value_restored_counts_when_steps_ran_and_values_changed(self):
        before = '[28] AXStaticText "Last Expression" value="15 × 16"\n[29] AXStaticText "Edit field" value="240"\n'
        after_same = before
        after_new = '[28] AXStaticText "Last Expression" value="16 × 15"\n[29] AXStaticText "Edit field" value="240"\n'
        ran = [{"ok": True}, {"ok": True}]
        self.assertTrue(compact_mcp.expectation_is_new("240", before, after_new, ran))
        self.assertFalse(compact_mcp.expectation_is_new("240", before, after_same, ran))
        self.assertFalse(compact_mcp.expectation_is_new("240", before, after_new, [{"ok": True}, {"ok": False}]))
        self.assertFalse(compact_mcp.expectation_is_new("240", before, after_new, None))

    def test_expect_is_new_rejects_needle_already_in_before_tree(self):
        before = '[16] AXTextArea value="the event horizon is a boundary"\n'
        after = (
            before + '[38] AXCell "Event horizon"\n'
        )
        self.assertTrue(compact_mcp.expect_verified("event horizon", before))
        self.assertFalse(
            compact_mcp.expect_is_new("event horizon", before, after)
        )
        self.assertTrue(
            compact_mcp.expect_is_new("Glowing ring of gas", before, after + '[42] AXCell "Glowing ring of gas"\n')
        )

    def test_negative_expectation_requires_an_observed_after_state(self):
        before = '[0] AXWindow "Fixture"\n[1] AXStaticText value="working"'
        self.assertFalse(compact_mcp.expectation_is_new({'not_text': 'working'}, before, '', [{'ok': True}], {'error': 'No window for app'}))
        self.assertTrue(compact_mcp.expectation_is_new({'not_text': 'working'}, before, '', [{'ok': True}], {'running': False}))
        self.assertFalse(compact_mcp.expectation_is_new({'not_text': 'missing'}, before, '', [{'ok': True}], {'running': False}))
        self.assertTrue(compact_mcp.expectation_is_new({'not_text': 'working'}, before, '[0] AXWindow "Fixture"\n[1] AXStaticText value="done"', [{'ok': True}], {}))


if __name__ == "__main__":
    unittest.main()
