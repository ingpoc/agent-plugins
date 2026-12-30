#!/usr/bin/env python3
"""Interleaved balanced vs fast timings on one bench-owned TextEdit file.

Creates a plain-text file under ~/Library/Caches/agent-plugins-rollout/,
opens only that document in the background, types, scrolls, closes only
the windows this bench opened, and deletes the file. Never closes other
TextEdit windows and never writes iCloud or /tmp documents.
N>=20, reports p50/p95 for total and phase timings. Requires macOS CUAService.
"""
from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import time
import uuid
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "macos-cua" / "scripts"
SERVICE = PLUGIN / "skills" / "macos-cua" / "service"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SERVICE))

from compact_backend import CUABackend  # noqa: E402

APP = "TextEdit"
PHASES = ("resolve", "dispatch", "settle", "verify", "delta", "total")
CACHE_ROOT = Path.home() / "Library" / "Caches" / "agent-plugins-rollout"


def bench_cache_dir() -> Path:
    """Bench files live only under the rollout cache, never iCloud or /tmp."""
    root = CACHE_ROOT
    text = str(root)
    if "/tmp" in text or "Mobile Documents" in text or "iCloud" in text:
        raise RuntimeError(f"bench cache path is not allowed: {root}")
    return root


def create_bench_document() -> Path:
    folder = bench_cache_dir()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"acu-speed-probe-{uuid.uuid4().hex}.txt"
    path.write_text("speed-probe-\n" + ("Speed Probe Line\n" * 40), encoding="utf-8")
    return path


def open_bench_document(path: Path) -> None:
    """Open only this file, in the background."""
    subprocess.run(
        ["/usr/bin/open", "-g", "-a", APP, str(path)],
        check=False, stdin=subprocess.DEVNULL,
    )
    time.sleep(0.4)


def close_bench_windows(path: Path) -> None:
    """Close only windows whose document is this bench file."""
    target = str(path)
    script = (
        'tell application "TextEdit"\n'
        "  set targetPath to POSIX file " + json_quote(target) + "\n"
        "  repeat with doc in (documents as list)\n"
        "    try\n"
        "      if (path of doc as string) is (POSIX path of targetPath) then\n"
        "        close doc saving no\n"
        "      end if\n"
        "    end try\n"
        "  end repeat\n"
        "end tell"
    )
    subprocess.run(
        ["osascript", "-e", script],
        check=False, stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


def json_quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def delete_bench_document(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _percentile(samples: list[float], pct: float) -> float:
    if not samples:
        return float("nan")
    ordered = sorted(samples)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * pct
    lo = int(rank)
    hi = min(lo + 1, len(ordered) - 1)
    frac = rank - lo
    return ordered[lo] * (1.0 - frac) + ordered[hi] * frac


def _summarize(label: str, rows: list[dict]) -> None:
    totals = [float(row["total"]) for row in rows]
    print(
        f"{label} n={len(rows)} "
        f"total_p50={_percentile(totals, 0.50):.0f}ms "
        f"total_p95={_percentile(totals, 0.95):.0f}ms "
        f"mean={statistics.mean(totals):.0f}ms"
    )
    for phase in PHASES:
        values = [float(row.get(phase) or 0) for row in rows]
        print(
            f"  {phase} p50={_percentile(values, 0.50):.0f}ms "
            f"p95={_percentile(values, 0.95):.0f}ms"
        )


def _read_timings(payload: dict | None) -> dict | None:
    if isinstance(payload, dict) and isinstance(payload.get("timings_ms"), dict):
        return payload["timings_ms"]
    log = Path(os.environ.get("MACOS_CUA_CACHE_DIR") or Path.home() / ".cache" / "macos-cua") / "acu-act.jsonl"
    if not log.is_file():
        return None
    try:
        row = json_loads_last(log)
    except (OSError, ValueError):
        return None
    timings = row.get("timings_ms") if isinstance(row, dict) else None
    return timings if isinstance(timings, dict) else None


def json_loads_last(path: Path) -> dict:
    import json
    line = path.read_text(encoding="utf-8").splitlines()[-1]
    return json.loads(line)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("-n", type=int, default=20)
    args = parser.parse_args()
    if args.n < 20:
        parser.error("N must be >= 20")
    if sys.platform != "darwin":
        print("bench_speed_mode.py needs macOS CUAService", file=sys.stderr)
        return 2

    backend = CUABackend()
    samples = {"balanced": [], "fast": []}
    owned: Path | None = None
    try:
        owned = create_bench_document()
        for index in range(args.n):
            for speed in ("balanced", "fast"):
                close_bench_windows(owned)
                open_bench_document(owned)
                typed_payload = backend.act(APP, {
                    "text": f"speed-probe-{speed}-{index}",
                    "expect": "speed-probe-",
                    "speed": speed,
                    "timings": True,
                })
                scrolled = backend.act(APP, {
                    "op": "scroll",
                    "direction": "down",
                    "expect": {"visual_change": True},
                    "speed": speed,
                    "timings": True,
                })
                payload = scrolled if isinstance(scrolled, dict) else typed_payload
                timings = _read_timings(payload if isinstance(payload, dict) else None)
                if not isinstance(timings, dict):
                    print(f"missing timings_ms on sample {index} {speed}: {payload}", file=sys.stderr)
                    return 1
                samples[speed].append(timings)
                print(
                    f"sample={index} speed={speed} ok={payload.get('ok')} "
                    f"verified={payload.get('verified')} "
                    + " ".join(f"{phase}={timings.get(phase)}" for phase in PHASES)
                )
    finally:
        if owned is not None:
            close_bench_windows(owned)
            delete_bench_document(owned)
    _summarize("balanced", samples["balanced"])
    _summarize("fast", samples["fast"])
    return 0


if __name__ == "__main__":
    os.environ.setdefault("ACU_ISLAND_ACTIVITY", "0")
    raise SystemExit(main())
