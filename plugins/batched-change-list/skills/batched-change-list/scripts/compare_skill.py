#!/usr/bin/env python3
"""Compare deterministic skill shape signals against a frozen skill."""
import argparse
import json
from pathlib import Path


def _read(path):
    root = Path(path)
    text = (root / "SKILL.md").read_text()
    refs = {name.name for name in (root / "references").glob("*.md")}
    eval_path = root / "evals/evals.json"
    eval_data = json.loads(eval_path.read_text()) if eval_path.exists() else []
    evals = eval_data.get("evals", []) if isinstance(eval_data, dict) else eval_data
    if not isinstance(evals, list):
        evals = []
    return text, refs, evals


def score(path):
    text, refs, evals = _read(path)
    return sum(("| Step | When | Load | Run |" in text,
                not refs,
                len(evals) >= 3,
                "python3 scripts/statechart.py" in text))


def keeps_router_and_evals(path):
    """A missing router or eval set is not an improvement, even when the point total is higher."""
    text, _, evals = _read(path)
    return "| Step | When | Load | Run |" in text and len(evals) >= 3


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("current")
    parser.add_argument("frozen")
    args = parser.parse_args()
    new, old = score(args.current), score(args.frozen)
    print(f"current={new}/4 frozen={old}/4")
    # `not refs` is one point. A copy that drops the router and the evals still
    # has no reference files, so that point alone used to beat the 0.1.37 baseline.
    if not keeps_router_and_evals(args.current) or new <= old:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
