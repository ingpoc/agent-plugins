"""On-demand loopback OTLP/HTTP receiver for Codex metrics/logs (127.0.0.1 only).

Exits after --idle-seconds with no POSTs. No LaunchAgent / KeepAlive.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(ROOT / "runtime" / "collector"))

from collector import codex_otel  # noqa: E402
from ensure_codex_otel import OTEL_HOST, OTEL_PORT, IDLE_SECONDS, lock_path  # noqa: E402

_last_post = time.monotonic()
_last_lock = threading.Lock()


def _touch():
    global _last_post
    with _last_lock:
        _last_post = time.monotonic()


def _last():
    with _last_lock:
        return _last_post


class OtelHandler(BaseHTTPRequestHandler):
    server_version = "devobs-otel/0.1"

    def log_message(self, *_):
        pass

    def _host_ok(self) -> bool:
        port = self.server.server_address[1]
        return self.headers.get("Host") in {
            f"{OTEL_HOST}:{port}", f"127.0.0.1:{port}", f"localhost:{port}",
        }

    def _read_body(self) -> bytes:
        size = int(self.headers.get("Content-Length", "0") or 0)
        if size < 0 or size > 8 * 1024 * 1024:
            return b""
        return self.rfile.read(size) if size else b""

    def _send_json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._host_ok():
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        if path in ("/health", "/api/health"):
            self._send_json({"ok": True, "service": "developer-observability-otel"})
            return
        self.send_error(404)

    def do_POST(self):
        if not self._host_ok():
            self.send_error(403)
            return
        path = urlsplit(self.path).path
        raw = self._read_body()
        database = os.environ.get("OBSERVABILITY_TASK_USAGE_DB")
        try:
            if path.endswith("/v1/metrics") or path == "/v1/metrics":
                _touch()
                result = codex_otel.ingest_metrics_body(raw, database=database, environ=os.environ)
                self._send_json({"partialSuccess": {}, "result": result})
                return
            if path.endswith("/v1/logs") or path == "/v1/logs":
                _touch()
                result = codex_otel.ingest_logs_body(raw, database=database, environ=os.environ)
                self._send_json({"partialSuccess": {}, "result": result})
                return
            if path.endswith("/v1/traces") or path == "/v1/traces":
                _touch()
                self._send_json({"partialSuccess": {}})
                return
        except Exception as exc:
            self._send_json({"error": type(exc).__name__}, status=400)
            return
        self.send_error(404)


def serve(host=OTEL_HOST, port=None):
    if host not in ("127.0.0.1", "localhost"):
        raise ValueError("otel receiver binds loopback only")
    bound = OTEL_PORT if port is None else int(port)
    httpd = ThreadingHTTPServer((host, bound), OtelHandler)
    return httpd, f"http://{host}:{httpd.server_address[1]}"


def _idle_watchdog(httpd, idle_seconds: int, lock: Path | None):
    while True:
        time.sleep(min(5, max(1, idle_seconds // 12)))
        if time.monotonic() - _last() >= idle_seconds:
            httpd.shutdown()
            break
    if lock is not None:
        try:
            lock.unlink(missing_ok=True)
        except OSError:
            pass


def main(argv=None):
    parser = argparse.ArgumentParser(prog="developer-observability otel-serve")
    parser.add_argument("--host", default=OTEL_HOST)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--idle-seconds", type=int, default=None)
    parser.add_argument("--home", default=None)
    args = parser.parse_args(argv)
    idle = IDLE_SECONDS if args.idle_seconds is None else int(args.idle_seconds)
    httpd, url = serve(host=args.host, port=args.port)
    bound = httpd.server_address[1]
    lock = lock_path(home=args.home, port=bound)
    # Refresh lock contents with our pid if we own the listen socket.
    try:
        lock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        lock.write_text(f"{os.getpid()}\n")
        os.chmod(lock, 0o600)
    except OSError:
        lock = None
    _touch()
    watcher = threading.Thread(
        target=_idle_watchdog, args=(httpd, idle, lock), daemon=True,
    )
    watcher.start()
    print(url, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
        if lock is not None:
            try:
                lock.unlink(missing_ok=True)
            except OSError:
                pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
