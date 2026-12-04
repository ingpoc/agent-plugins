#!/usr/bin/env python3
"""Run one refine pass and print a report. Does not edit the skill."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import ablation  # noqa: E402
import config  # noqa: E402
import never_opened  # noqa: E402
import skill_shape  # noqa: E402
import text_audit  # noqa: E402


def run(skill: Path, traces: Path | None = None, scores: dict | None = None) -> dict:
    cfg = config.load_config(skill)
    opened = never_opened.candidates(skill, traces)
    return {
        "skill": str(skill),
        "config": {key: cfg[key] for key in (*config.DEFAULTS, "source")},
        "text_audit": text_audit.audit(skill),
        "ablation": ablation.run(skill, cfg, scores=scores, skill_opens=opened["skill_opens"]),
        "never_opened": opened,
        "shape": skill_shape.check_skill(skill),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("skill", type=Path)
    parser.add_argument("--traces", type=Path)
    parser.add_argument("--scores", type=Path, help="JSON object of A/B/C lists, three numbers each.")
    parser.add_argument("--report", type=Path, help="Also write the JSON report here.")
    args = parser.parse_args(argv)
    scores = None
    if args.scores is not None:
        scores = json.loads(args.scores.read_text(encoding="utf-8"))
    report = run(args.skill, args.traces, scores)
    text = json.dumps(report, indent=2) + "\n"
    sys.stdout.write(text)
    if args.report is not None:
        args.report.write_text(text, encoding="utf-8")
    return 1 if report["shape"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
