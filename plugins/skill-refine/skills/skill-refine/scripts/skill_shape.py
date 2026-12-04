#!/usr/bin/env python3
"""Strict skill shape: principles template, specific-line count, When table, chart."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import config  # noqa: E402

TEMPLATE = (
    Path(__file__).resolve().parents[1] / "references" / "principles-template.md"
).read_text(encoding="utf-8").splitlines()
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")


def trigger_table(text: str) -> bool:
    for line in text.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if "When" in cells and ("Load" in cells or "Reference" in cells):
            return True
    return False


def specific_lines(lines: list[str]) -> list[str]:
    body = lines[len(TEMPLATE):]
    return [line.strip() for line in body if line.strip()]


def link_errors(skill: Path, text: str) -> list[str]:
    errors: list[str] = []
    count = text.count("[principles.md](principles.md)")
    if count != 1:
        errors.append(f"{skill / 'SKILL.md'}: principles.md link appears {count} times; want 1")
    for target in LINK_RE.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        relative = target.split("#", 1)[0]
        if not relative:
            continue
        path = (skill / relative).resolve()
        if not path.is_file():
            errors.append(f"{skill / 'SKILL.md'}: missing link target {target}")
    return errors


def check_skill(skill: Path) -> list[str]:
    errors: list[str] = []
    skill = skill.resolve()
    skill_md = skill / "SKILL.md"
    principles = skill / "principles.md"
    if not skill_md.is_file():
        return [f"{skill}: SKILL.md is missing"]
    if not principles.is_file():
        return [f"{skill}: principles.md is missing"]
    try:
        cfg = config.load_config(skill)
    except ValueError as exc:
        return [str(exc)]
    lines = principles.read_text(encoding="utf-8").splitlines()
    prefix = lines[: len(TEMPLATE)]
    if prefix != TEMPLATE:
        errors.append(f"{principles}: template prefix does not match principles-template.md")
    else:
        count = len(specific_lines(lines))
        low = int(cfg["principles_specific_min"])
        high = int(cfg["principles_specific_max"])
        if not low <= count <= high:
            errors.append(
                f"{principles}: {count} skill-specific lines; allowed {low}-{high}"
            )
    text = skill_md.read_text(encoding="utf-8")
    if not trigger_table(text):
        errors.append(f"{skill_md}: missing When → Load (or Reference) table")
    errors.extend(link_errors(skill, text))
    chart = skill / "scripts" / "statechart.py"
    if chart.is_file():
        proc = subprocess.run(
            [sys.executable, str(chart), "--check"],
            cwd=skill,
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode:
            detail = (proc.stdout + proc.stderr).strip() or f"statechart.py --check exited {proc.returncode}"
            errors.append(f"{skill}: {detail}")
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--strict", action="store_true", help="Exit 1 when any skill fails shape.")
    parser.add_argument("skills", nargs="+", type=Path)
    args = parser.parse_args(argv)
    if not args.strict:
        print("skill_shape: pass --strict", file=sys.stderr)
        return 2
    failed = False
    for skill in args.skills:
        errors = check_skill(skill)
        if errors:
            failed = True
            print("\n".join(errors), file=sys.stderr)
        else:
            print(f"strict skill_shape PASS {skill}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
