"""Viewer sidebar counts and New vs Triage labels on the production HTTP path."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

from inbox_prod_helpers import ROOT, production_state

sys.path.insert(0, str(ROOT / "runtime"))
import viewer  # noqa: E402
from backend.unified_issues import build_inbox  # noqa: E402


MAC_BROWSERS = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    str(Path.home() / "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    str(Path.home() / "Applications/Chromium.app/Contents/MacOS/Chromium"),
)


def _chrome():
    configured = os.environ.get("DEVOBS_TEST_BROWSER")
    if configured and Path(configured).is_file():
        return configured
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "chrome"):
        path = shutil.which(name)
        if path:
            return path
    for path in MAC_BROWSERS:
        if Path(path).is_file():
            return path
    return None


def _free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


class _Ws:
    """Minimal RFC 6455 client for Chrome DevTools on loopback."""

    def __init__(self, url, timeout=10):
        parsed = urlparse(url)
        self._sock = socket.create_connection((parsed.hostname, parsed.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = parsed.path + (("?" + parsed.query) if parsed.query else "")
        request = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {parsed.hostname}:{parsed.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self._sock.sendall(request.encode())
        header = b""
        while b"\r\n\r\n" not in header:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise AssertionError("Chrome DevTools closed the handshake")
            header += chunk
        if b"101" not in header.split(b"\r\n", 1)[0]:
            raise AssertionError(header.decode(errors="replace"))
        accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
        if accept not in header:
            raise AssertionError("Chrome DevTools handshake accept mismatch")
        self._buf = header.split(b"\r\n\r\n", 1)[1]

    def send(self, text):
        payload = text.encode()
        header = bytearray([0x81])
        mask_bit = 0x80
        n = len(payload)
        if n < 126:
            header.append(mask_bit | n)
        elif n < 65536:
            header.append(mask_bit | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(mask_bit | 127)
            header.extend(struct.pack("!Q", n))
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(header + masked)

    def recv(self):
        fragments = None
        while True:
            fin, opcode, payload = self._read_frame()
            if opcode == 0x8:
                raise AssertionError("Chrome DevTools closed the socket")
            if opcode == 0x9:
                self._send_pong(payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in {0x1, 0x2}:
                if fragments is not None:
                    raise AssertionError("Chrome DevTools sent a new data frame during an unfinished fragmented message")
                if fin:
                    return payload.decode()
                fragments = bytearray(payload)
            elif opcode == 0x0:
                if fragments is None:
                    raise AssertionError("Chrome DevTools sent an unexpected continuation")
                fragments.extend(payload)
                if fin:
                    # UTF-8 code points may straddle frame boundaries.
                    return fragments.decode()
            else:
                raise AssertionError(f"Chrome DevTools sent an unsupported opcode {opcode}")

    def close(self):
        try:
            self._sock.close()
        except OSError:
            pass

    def _send_pong(self, payload):
        header = bytearray([0x8A, 0x80 | len(payload)])
        mask = os.urandom(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        self._sock.sendall(header + masked)

    def _read_exact(self, n):
        while len(self._buf) < n:
            chunk = self._sock.recv(4096)
            if not chunk:
                raise AssertionError("Chrome DevTools closed the socket")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _read_frame(self):
        header = self._read_exact(2)
        fin = bool(header[0] & 0x80)
        opcode = header[0] & 0x0F
        masked = header[1] & 0x80
        n = header[1] & 0x7F
        if n == 126:
            n = struct.unpack("!H", self._read_exact(2))[0]
        elif n == 127:
            n = struct.unpack("!Q", self._read_exact(8))[0]
        if opcode & 0x8 and (not fin or n > 125):
            raise AssertionError("Chrome DevTools sent an invalid control frame")
        mask = self._read_exact(4) if masked else b""
        payload = self._read_exact(n)
        if masked:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        return fin, opcode, payload


class _FrameSocket:
    """In-memory server frames delivered in short reads; no browser or socket needed."""

    def __init__(self, incoming):
        self.incoming = incoming
        self.sent = []

    def recv(self, n):
        n = min(n, 7)
        chunk, self.incoming = self.incoming[:n], self.incoming[n:]
        return chunk

    def sendall(self, data):
        self.sent.append(data)


def _server_frame(opcode, payload, *, fin=True):
    header = bytes([(0x80 if fin else 0) | opcode])
    n = len(payload)
    if n < 126:
        header += bytes([n])
    elif n < 65536:
        header += b"\x7e" + struct.pack("!H", n)
    else:
        header += b"\x7f" + struct.pack("!Q", n)
    return header + payload


class WebSocketFrameTests(unittest.TestCase):
    def _ws(self, frames):
        ws = _Ws.__new__(_Ws)
        ws._sock = _FrameSocket(b"".join(frames))
        ws._buf = b""
        return ws

    def test_single_frame_with_extended_length(self):
        message = {"id": 1, "result": {"value": "a" * 200}}
        ws = self._ws([_server_frame(0x1, json.dumps(message).encode())])
        self.assertEqual(json.loads(ws.recv()), message)

    def test_fragmented_json_reassembles_utf8_and_handles_ping(self):
        message = {"id": 1, "result": {"value": "café"}}
        payload = json.dumps(message, ensure_ascii=False).encode()
        split = payload.index("é".encode()) + 1  # split inside a UTF-8 code point
        ws = self._ws([
            _server_frame(0x1, payload[:split], fin=False),
            _server_frame(0x9, b"ping"),
            _server_frame(0x0, payload[split:split + 1], fin=False),
            _server_frame(0xA, b"pong"),
            _server_frame(0x0, payload[split + 1:]),
        ])
        self.assertEqual(json.loads(ws.recv()), message)
        self.assertEqual(len(ws._sock.sent), 1)
        pong = ws._sock.sent[0]
        self.assertEqual(pong[:2], bytes([0x8A, 0x84]))
        self.assertEqual(bytes(b ^ pong[2 + i % 4] for i, b in enumerate(pong[6:])), b"ping")

    def test_fragmented_message_does_not_consume_next_message(self):
        ws = self._ws([
            _server_frame(0x1, b'{"id":', fin=False),
            _server_frame(0x0, b"1}"),
            _server_frame(0x1, b'{"id":2}'),
        ])
        self.assertEqual(json.loads(ws.recv()), {"id": 1})
        self.assertEqual(json.loads(ws.recv()), {"id": 2})

    def test_orphan_continuation_rejected(self):
        ws = self._ws([_server_frame(0x0, b"bad"), _server_frame(0x1, b"{}")])
        with self.assertRaisesRegex(AssertionError, "unexpected continuation"):
            ws.recv()

    def test_new_data_frame_mid_message_rejected(self):
        ws = self._ws([
            _server_frame(0x1, b"{", fin=False),
            _server_frame(0x1, b"{}"),
        ])
        with self.assertRaisesRegex(AssertionError, "unfinished fragmented message"):
            ws.recv()

    def test_fragmented_control_frame_rejected(self):
        ws = self._ws([
            _server_frame(0x1, b"{", fin=False),
            _server_frame(0x9, b"ping", fin=False),
            _server_frame(0x0, b"}"),
        ])
        with self.assertRaisesRegex(AssertionError, "invalid control frame"):
            ws.recv()


class _Cdp:
    def __init__(self, url):
        self._ws = _Ws(url)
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


def _tracker_row(key, status, first_seen, **extra):
    row = {
        "id": key,
        "status": status,
        "first_seen_at": first_seen,
        "headline": key,
    }
    row.update(extra)
    return row


def _complete_check(check_id, timestamp, verdict):
    return {
        "checked": "Read the last row",
        "expected": "Fully visible",
        "observed": "Visible",
        "build": "Scoped build",
        "session": "test",
        "reference": "fixture.png",
        "check_id": check_id,
        "timestamp": timestamp,
        "verdict": verdict,
    }


class InboxSidebarTests(unittest.TestCase):
    def _require_chrome(self):
        chrome = _chrome()
        if chrome:
            return chrome
        if os.environ.get("CI"):
            self.fail("Chrome is required in CI to measure sidebar count layout")
        self.skipTest("Chrome is not installed")

    def _serve(self, root):
        httpd, url = viewer.serve(
            "likeminded", port=_free_port(), state_dir=str(root),
            server_class=ThreadingHTTPServer,
        )
        thread = threading.Thread(target=httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(httpd.shutdown)
        self.addCleanup(httpd.server_close)
        return url

    def _open_viewer(self, chrome, url, width=1280, height=900):
        debug_port = _free_port()
        profile = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(profile.cleanup)
        proc = subprocess.Popen(
            [
                chrome, "--headless=new", "--disable-gpu", "--no-sandbox",
                f"--user-data-dir={profile.name}",
                f"--remote-debugging-port={debug_port}",
                f"--window-size={width},{height}",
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
        cdp.call("Emulation.setDeviceMetricsOverride", width=width, height=height, deviceScaleFactor=1, mobile=False)
        cdp.call("Page.navigate", url=url)
        return cdp

    def _wait_counts(self, cdp):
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
                  const hint = document.querySelector('.nav-hint');
                  const hintRect = hint ? hint.getBoundingClientRect() : null;
                  const hintBox = hintRect ? {top: hintRect.top, right: hintRect.right, bottom: hintRect.bottom, height: hintRect.height} : null;
                  const projects = [...document.querySelectorAll('.do-nav .nav-item[data-proj]')];
                  const projectRect = projects[0] ? projects[0].getBoundingClientRect() : null;
                  const projectBox = projectRect ? {top: projectRect.top, bottom: projectRect.bottom, height: projectRect.height} : null;
                  const nav = document.querySelector('.do-nav');
                  const navRect = nav ? nav.getBoundingClientRect() : null;
                  const navBox = navRect ? {top: navRect.top, right: navRect.right, bottom: navRect.bottom} : null;
                  const status = document.querySelector('.view-pad[role=status]')?.textContent || '';
                  return {
                    counts,
                    hint: hint?.textContent || '',
                    hintBox,
                    projectBox,
                    navBox,
                    status,
                    innerHeight: window.innerHeight,
                    scale: getComputedStyle(document.documentElement).getPropertyValue('--scale').trim(),
                  };
                })()"""
            )
            if snapshot and snapshot["counts"].get("new", {}).get("count") != "":
                return snapshot
            time.sleep(0.2)
        self.assertIsNotNone(snapshot)
        return snapshot

    def _seed_backlog(self):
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
        return [{
            "project": "likeminded",
            "name": "pending",
            "written": fresh,
            "findings": verifying + recheck,
        }]

    def test_two_digit_counts_stay_on_one_line_and_new_is_not_triage(self):
        chrome = self._require_chrome()
        trackers = self._seed_backlog()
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

            url = self._serve(root)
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

            cdp = self._open_viewer(chrome, url)
            snapshot = self._wait_counts(cdp)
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
            self.assertIn("Triage: active or needs a decision", hint)
            self.assertIn("New: first seen in 48h, not Regressed", hint)
            self.assertNotIn("any open state", hint)
            self.assertIn("Active issues or ones that need a decision", counts["triage"]["title"])
            self.assertIn("First seen in the last 48 hours, not flagged Regressed", counts["new"]["title"])
            self.assertIn("No issues to triage in this snapshot.", snapshot["status"])
            self.assertIn(f"{new_n} first seen in 48h, not Regressed, are outside triage.", snapshot["status"])

            cdp.call("Emulation.setDeviceMetricsOverride", width=800, height=640, deviceScaleFactor=1, mobile=False)
            cdp.eval("document.documentElement.style.setProperty('--scale', '1.375')")
            time.sleep(0.3)
            narrow = self._wait_counts(cdp)
            self.assertEqual(narrow["counts"]["Verifying"]["count"], str(verifying_n))
            self.assertLess(narrow["counts"]["Verifying"]["height"], narrow["counts"]["triage"]["height"] * 1.6)
            self.assertIsNotNone(narrow["projectBox"], "projects list missing from sidebar")
            self.assertGreater(narrow["projectBox"]["height"], 0)
            self.assertLessEqual(narrow["hintBox"]["right"], narrow["navBox"]["right"] + 1)
            self.assertLessEqual(
                narrow["projectBox"]["bottom"],
                narrow["innerHeight"] + 1,
                f"projects list was pushed off-screen: {narrow['projectBox']}",
            )
            self.assertGreaterEqual(narrow["projectBox"]["top"], 0)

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

    def test_fresh_regression_is_not_counted_or_filtered_as_new(self):
        chrome = self._require_chrome()
        now = datetime.now(timezone.utc)
        fresh = (now - timedelta(hours=2)).isoformat().replace("+00:00", "Z")
        passed = (now - timedelta(hours=3)).isoformat().replace("+00:00", "Z")
        failed = (now - timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        trackers = [{
            "project": "likeminded",
            "name": "checks",
            "written": fresh,
            "findings": [
                _tracker_row("NEW-1", "verified_fixed", fresh),
                _tracker_row(
                    "REOPENED",
                    "verified_fixed",
                    fresh,
                    verification_evidence=[
                        _complete_check("pass", passed, "Passing because the last row is visible."),
                        _complete_check("fail", failed, "Failing because the last row clips again."),
                    ],
                ),
            ],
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
            visible = list(page["rows"])
            hero = page.get("hero")
            if hero and not any(row["id"] == hero["id"] for row in visible):
                visible.append(hero)
            flags = {row["id"]: row["flag"] for row in visible}
            self.assertEqual(flags.get("likeminded:REOPENED"), "Regressed")
            self.assertEqual(flags.get("likeminded:NEW-1"), "New")
            self.assertEqual(page["counts"]["new"]["value"], 1)
            self.assertEqual(page["counts"]["regressions"]["value"], 1)
            self.assertEqual(sum(1 for row in visible if row["flag"] == "New"), 1)
            self.assertEqual(sum(1 for row in visible if row["flag"] == "Regressed"), 1)

            url = self._serve(root)
            cdp = self._open_viewer(chrome, url)
            snapshot = self._wait_counts(cdp)
            self.assertEqual(snapshot["counts"]["new"]["count"], "1")
            self.assertEqual(snapshot["counts"]["regressed"]["count"], "1")
            self.assertIn("not Regressed", snapshot["hint"])
            self.assertIn("not flagged Regressed", snapshot["counts"]["new"]["title"])

            cdp.eval("document.querySelector('[data-filt=new]').click()")
            new_ids = None
            deadline = time.time() + 8
            while time.time() < deadline:
                new_ids = cdp.eval(
                    """(() => ({
                      filt: document.querySelector('.do-nav .nav-item[aria-current=true]')?.dataset.filt,
                      ids: [...document.querySelectorAll('.do-row')].map(row => row.dataset.open),
                      hero: document.querySelector('[data-hero-title]')?.textContent || '',
                    }))()"""
                )
                if new_ids and new_ids.get("filt") == "new":
                    break
                time.sleep(0.2)
            self.assertEqual(new_ids["filt"], "new")
            self.assertTrue(
                "NEW-1" in new_ids["hero"] or "likeminded:NEW-1" in new_ids["ids"],
                new_ids,
            )
            self.assertNotIn("likeminded:REOPENED", new_ids["ids"])
            self.assertNotIn("REOPENED", new_ids["hero"])

            cdp.eval("document.querySelector('[data-filt=regressed]').click()")
            reg_ids = None
            deadline = time.time() + 8
            while time.time() < deadline:
                reg_ids = cdp.eval(
                    """(() => ({
                      filt: document.querySelector('.do-nav .nav-item[aria-current=true]')?.dataset.filt,
                      ids: [...document.querySelectorAll('.do-row')].map(row => row.dataset.open),
                      hero: document.querySelector('[data-hero-title]')?.textContent || '',
                    }))()"""
                )
                if reg_ids and reg_ids.get("filt") == "regressed":
                    break
                time.sleep(0.2)
            self.assertEqual(reg_ids["filt"], "regressed")
            self.assertTrue(
                "REOPENED" in reg_ids["hero"] or "likeminded:REOPENED" in reg_ids["ids"],
                reg_ids,
            )
            self.assertNotIn("likeminded:NEW-1", reg_ids["ids"])
            self.assertNotIn("NEW-1", reg_ids["hero"])


if __name__ == "__main__":
    unittest.main()
