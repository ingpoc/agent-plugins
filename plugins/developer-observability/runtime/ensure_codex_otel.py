"""Idempotent Codex [otel] config merge + on-demand loopback OTLP receiver.

No LaunchAgent / KeepAlive. The receiver is started detached when missing
(ensure / codex-hook) and exits after an idle timeout with no POSTs.

Never edits live ~/.codex/config.toml from tests — pass home= temp dirs.
Backs up config.toml once before the first managed rewrite.
"""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OTEL_PORT = int(os.environ.get("DEVELOPER_OBSERVABILITY_OTEL_PORT") or "7438")
OTEL_HOST = "127.0.0.1"
IDLE_SECONDS = int(os.environ.get("DEVELOPER_OBSERVABILITY_OTEL_IDLE") or "1800")
MARKER_BEGIN = "# BEGIN developer-observability-otel"
MARKER_END = "# END developer-observability-otel"


def endpoint_base(port: int | None = None) -> str:
    return f"http://{OTEL_HOST}:{int(port or OTEL_PORT)}"


def managed_otel_block(port: int | None = None) -> str:
    base = endpoint_base(port)
    return (
        f"{MARKER_BEGIN}\n"
        f"[otel]\n"
        f"log_user_prompt = false\n"
        f"log_agent_responses = false\n"
        f'exporter = {{ otlp-http = {{ endpoint = "{base}/v1/logs", protocol = "json" }} }}\n'
        f'metrics_exporter = {{ otlp-http = {{ endpoint = "{base}/v1/metrics", protocol = "json" }} }}\n'
        f"{MARKER_END}\n"
    )


def _strip_managed(text: str) -> str:
    pattern = re.compile(
        re.escape(MARKER_BEGIN) + r".*?" + re.escape(MARKER_END) + r"\n?",
        re.DOTALL,
    )
    return pattern.sub("", text)


def _split_sections(text: str) -> list[tuple[str | None, str]]:
    lines = (text or "").splitlines(keepends=True)
    sections: list[tuple[str | None, str]] = []
    header: str | None = None
    buf: list[str] = []
    header_re = re.compile(r"^\[([^\]\n]+)\]\s*(?:#.*)?$")
    for line in lines:
        m = header_re.match(line.rstrip("\n"))
        if m:
            sections.append((header, "".join(buf)))
            header = m.group(1).strip()
            buf = [line]
        else:
            buf.append(line)
    sections.append((header, "".join(buf)))
    return sections


def merge_codex_otel_config(text: str, port: int | None = None) -> str:
    """Merge managed [otel] keys. Exactly one managed block after any number of runs."""
    block = managed_otel_block(port)
    stripped = _strip_managed(text or "")
    sections = _split_sections(stripped)
    out: list[str] = []
    saw_otel = False
    managed_keys = {
        "log_user_prompt", "log_agent_responses", "exporter", "metrics_exporter",
    }
    for header, body in sections:
        if header is None:
            out.append(body)
            continue
        if header != "otel":
            out.append(body)
            continue
        saw_otel = True
        foreign_otel_lines: list[str] = []
        for line in body.splitlines(keepends=True):
            if line.startswith("[otel]"):
                continue
            key = line.split("=", 1)[0].strip() if "=" in line else ""
            if key in managed_keys:
                continue
            if line.strip().startswith("#") or key:
                foreign_otel_lines.append(line)
        rebuilt = "[otel]\n" + "".join(foreign_otel_lines)
        managed_body = "\n".join(block.splitlines()[2:-1]) + "\n"
        out.append(f"{MARKER_BEGIN}\n{rebuilt}{managed_body}{MARKER_END}\n")
    if not saw_otel:
        body = "".join(out)
        if body and not body.endswith("\n"):
            body += "\n"
        if body and not body.endswith("\n\n"):
            body += "\n"
        return body + block
    return "".join(out)


def _otel_config_already_correct(text: str, port: int | None = None) -> bool:
    if not text or text.count(MARKER_BEGIN) != 1 or text.count(MARKER_END) != 1:
        return False
    if text.count("[otel]") != 1:
        return False
    base = endpoint_base(port)
    return (
        "log_user_prompt = false" in text
        and "log_agent_responses = false" in text
        and f"{base}/v1/logs" in text
        and f"{base}/v1/metrics" in text
    )


def write_codex_otel_config(home=None, port: int | None = None) -> dict:
    root = Path(home or os.environ.get("HOME") or Path.home())
    path = root / ".codex" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    existing = path.read_text() if path.is_file() else ""
    if _otel_config_already_correct(existing, port=port):
        return {"status": "unchanged", "path": str(path), "endpoint": endpoint_base(port)}
    desired = merge_codex_otel_config(existing, port=port)
    if existing == desired:
        return {"status": "unchanged", "path": str(path), "endpoint": endpoint_base(port)}
    if desired.count(MARKER_BEGIN) != 1 or desired.count(MARKER_END) != 1:
        raise RuntimeError("otel merge produced duplicate managed blocks")
    backup = path.with_suffix(path.suffix + ".bak.developer-observability")
    if path.is_file() and not backup.is_file():
        shutil.copy2(path, backup)
    path.write_text(desired)
    os.chmod(path, 0o600)
    return {
        "status": "updated",
        "path": str(path),
        "backup": str(backup) if backup.is_file() else None,
        "endpoint": endpoint_base(port),
    }


def port_listening(host: str = OTEL_HOST, port: int | None = None) -> bool:
    bound = int(port or OTEL_PORT)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.2)
        try:
            return sock.connect_ex((host, bound)) == 0
        except OSError:
            return False


def lock_path(home=None, port: int | None = None) -> Path:
    root = Path(home or os.environ.get("HOME") or Path.home())
    return root / ".local/share/developer-observability" / f"otel-{int(port or OTEL_PORT)}.lock"


def start_receiver_if_needed(home=None, port: int | None = None,
                             idle_seconds: int | None = None) -> dict:
    """Start otel-serve detached if 127.0.0.1:port is not listening. Single-instance lock."""
    bound = int(port or OTEL_PORT)
    idle = int(IDLE_SECONDS if idle_seconds is None else idle_seconds)
    if port_listening(port=bound):
        return {"status": "already_running", "port": bound}
    lock = lock_path(home=home, port=bound)
    lock.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Exclusive create — another starter lost the race.
    try:
        fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        # Wait briefly for the winner to bind.
        for _ in range(20):
            if port_listening(port=bound):
                return {"status": "already_running", "port": bound}
            time.sleep(0.05)
        # Stale lock: remove and retry once.
        try:
            lock.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            fd = os.open(str(lock), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            return {"status": "lock_busy", "port": bound}
    try:
        os.write(fd, f"{os.getpid()}\n".encode())
    finally:
        os.close(fd)
    if port_listening(port=bound):
        return {"status": "already_running", "port": bound}
    py = os.environ.get("OBSERVABILITY_PYTHON") or sys.executable
    server = ROOT / "runtime" / "otel_server.py"
    log = lock.parent / "logs" / "otel.log"
    log.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    env = dict(os.environ)
    env["DEVELOPER_OBSERVABILITY_OTEL_PORT"] = str(bound)
    # Detached: don't inherit test/CI controlling terminal; close fds.
    with open(log, "a", encoding="utf-8") as logf:
        proc = subprocess.Popen(
            [py, str(server), "--port", str(bound), "--idle-seconds", str(idle)],
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=subprocess.STDOUT,
            env=env,
            start_new_session=True,
            close_fds=True,
        )
    # Wait for bind.
    for _ in range(40):
        if port_listening(port=bound):
            return {"status": "started", "port": bound, "pid": proc.pid, "idle_seconds": idle}
        if proc.poll() is not None:
            try:
                lock.unlink(missing_ok=True)
            except OSError:
                pass
            return {"status": "start_failed", "port": bound, "returncode": proc.returncode}
        time.sleep(0.05)
    return {"status": "start_timeout", "port": bound, "pid": proc.pid}


def ensure(home=None, plugin_root=None, port: int | None = None,
           start_receiver: bool = True) -> dict:
    """Merge [otel] config and optionally start the on-demand receiver. No plist."""
    del plugin_root
    if os.environ.get("DEVELOPER_OBSERVABILITY_ENSURE_OTEL", "1") == "0":
        return {"status": "skipped"}
    cfg = write_codex_otel_config(home=home, port=port)
    receiver = None
    if start_receiver and os.environ.get("DEVELOPER_OBSERVABILITY_START_OTEL", "1") != "0":
        receiver = start_receiver_if_needed(home=home, port=port)
    return {
        "status": "ok",
        "config": cfg,
        "receiver": receiver,
        "endpoint": endpoint_base(port),
        "daemon": "on_demand_idle_exit",
    }


def main(argv=None):
    import argparse
    import json
    parser = argparse.ArgumentParser(prog="developer-observability ensure-codex-otel")
    parser.add_argument("--home", default=None)
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--no-start", action="store_true",
                        help="only merge config; do not start the receiver")
    args = parser.parse_args(argv)
    print(json.dumps(
        ensure(home=args.home, port=args.port, start_receiver=not args.no_start),
        sort_keys=True,
    ))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
