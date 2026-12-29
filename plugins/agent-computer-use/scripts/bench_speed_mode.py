#!/usr/bin/env python3
"""Interleaved balanced vs fast timings on a disposable TextEdit document.

Creates a TextEdit doc, types, scrolls, and closes without saving.
N>=20, reports p50/p95 for total and phase timings. Requires macOS CUAService.
"""
from __future__ import annotations

import argparse
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "macos-cua" / "scripts"
SERVICE = PLUGIN / "skills" / "macos-cua" / "service"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SERVICE))

from compact_backend import CUABackend  # noqa: E402

APP = "TextEdit"
PHASES = ("resolve", "dispatch", "settle", "verify", "delta", "total")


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


def _open_doc() -> None:
    subprocess.run(["/usr/bin/open", "-a", APP], check=False, stdin=subprocess.DEVNULL)
    time.sleep(0.4)


def _close_without_saving() -> None:
    subprocess.run(
        ["osascript", "-e", 'tell application "TextEdit" to close every window saving no'],
        check=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )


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
    try:
        for index in range(args.n):
            for speed in ("balanced", "fast"):
                _close_without_saving()
                _open_doc()
                backend.act(APP, {"key": "cmd+n", "expect": "", "allow_unverified": True, "speed": speed})
                typed = "speed-probe-" + ("line\n" * 40) + f"{speed}-{index}"
                typed_payload = backend.act(APP, {
                    "steps": [
                        {"text": typed.replace("\n", " ")},
                    ],
                    "expect": "speed-probe-",
                    "speed": speed,
                    "allow_newline": True,
                })
                scrolled = backend.act(APP, {
                    "op": "scroll",
                    "direction": "down",
                    "expect": {"visual_change": True},
                    "speed": speed,
                })
                payload = scrolled if isinstance(scrolled, dict) else typed_payload
                timings = payload.get("timings_ms") if isinstance(payload, dict) else None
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
        _close_without_saving()
    _summarize("balanced", samples["balanced"])
    _summarize("fast", samples["fast"])
    return 0


if __name__ == "__main__":
    os.environ.setdefault("ACU_ISLAND_ACTIVITY", "0")
    raise SystemExit(main())
