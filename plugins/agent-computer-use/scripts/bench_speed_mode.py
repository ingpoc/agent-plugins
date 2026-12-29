#!/usr/bin/env python3
"""Interleaved balanced vs fast act timings for a live Mac tester.

Runs N>=20 samples of the same Calculator click, alternating speed modes,
and prints p50/p95 for total and verify. Requires a running CUAService.
"""
from __future__ import annotations

import argparse
import os
import statistics
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
SCRIPTS = PLUGIN / "skills" / "macos-cua" / "scripts"
SERVICE = PLUGIN / "skills" / "macos-cua" / "service"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SERVICE))

from compact_backend import CUABackend  # noqa: E402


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


def _summarize(label: str, totals: list[float], verifies: list[float]) -> None:
    print(
        f"{label} n={len(totals)} "
        f"total_p50={_percentile(totals, 0.50):.0f}ms "
        f"total_p95={_percentile(totals, 0.95):.0f}ms "
        f"verify_p50={_percentile(verifies, 0.50):.0f}ms "
        f"verify_p95={_percentile(verifies, 0.95):.0f}ms "
        f"mean={statistics.mean(totals):.0f}ms"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", default="Calculator")
    parser.add_argument("--label", default="1")
    parser.add_argument("--expect", default="1")
    parser.add_argument("-n", type=int, default=20)
    args = parser.parse_args()
    if args.n < 20:
        parser.error("N must be >= 20")
    if sys.platform != "darwin":
        print("bench_speed_mode.py needs macOS CUAService", file=sys.stderr)
        return 2

    backend = CUABackend()
    backend.state(args.app)
    samples = {"balanced": {"total": [], "verify": []}, "fast": {"total": [], "verify": []}}
    for index in range(args.n):
        for speed in ("balanced", "fast"):
            try:
                backend.act(args.app, {"label": "All Clear", "expect": "0", "speed": speed, "allow_unverified": True})
            except Exception:
                backend.act(args.app, {"label": "Clear", "expect": "0", "speed": speed, "allow_unverified": True})
            payload = backend.act(args.app, {
                "label": args.label,
                "expect": args.expect,
                "speed": speed,
            })
            timings = payload.get("timings_ms") if isinstance(payload, dict) else None
            if not isinstance(timings, dict):
                print(f"missing timings_ms on sample {index} {speed}: {payload}", file=sys.stderr)
                return 1
            samples[speed]["total"].append(float(timings.get("total") or 0))
            samples[speed]["verify"].append(float(timings.get("verify") or 0))
            print(
                f"sample={index} speed={speed} ok={payload.get('ok')} "
                f"verified={payload.get('verified')} "
                f"total={timings.get('total')} verify={timings.get('verify')}"
            )
    _summarize("balanced", samples["balanced"]["total"], samples["balanced"]["verify"])
    _summarize("fast", samples["fast"]["total"], samples["fast"]["verify"])
    return 0


if __name__ == "__main__":
    os.environ.setdefault("ACU_ISLAND_ACTIVITY", "0")
    raise SystemExit(main())
