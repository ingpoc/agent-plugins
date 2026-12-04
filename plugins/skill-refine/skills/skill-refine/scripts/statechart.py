#!/usr/bin/env python3
"""Write statechart.html for this skill and fail when the committed chart is stale."""

from __future__ import annotations

import argparse
import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "statechart.html"
STEPS = ("Text audit", "Ablation", "Never-opened", "Pre-push", "Config")


def sources() -> list[Path]:
    files = [ROOT / "SKILL.md", ROOT / "principles.md"]
    refs = ROOT / "references"
    if refs.is_dir():
        files.extend(sorted(refs.glob("*.md")))
    return [path for path in files if path.is_file()]


def source_hash() -> str:
    blob = b"".join(path.name.encode() + b"\n" + path.read_bytes() for path in sources())
    return hashlib.sha256(blob).hexdigest()


def render() -> str:
    items = "".join(f"<li>{step}</li>" for step in STEPS)
    return (
        "<!DOCTYPE html><html lang=\"en\" data-source-hash=\""
        + source_hash()
        + "\"><head><meta charset=\"utf-8\"><title>skill-refine</title></head>"
        "<body><h1>skill-refine</h1><ol>"
        + items
        + "</ol></body></html>\n"
    )


def is_current(path: Path | None = None) -> bool:
    chart = CHART if path is None else path
    if not chart.is_file():
        return False
    return f'data-source-hash="{source_hash()}"' in chart.read_text(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="Exit 1 when statechart.html is stale.")
    args = parser.parse_args(argv)
    if args.check:
        if is_current():
            return 0
        print("statechart.html is stale; run python3 scripts/statechart.py", file=sys.stderr)
        return 1
    CHART.write_text(render(), encoding="utf-8")
    print(f"wrote {CHART}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
