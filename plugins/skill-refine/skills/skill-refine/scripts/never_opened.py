"""List skill reference files that a developer-observability trace never opened."""

from __future__ import annotations

import json
from pathlib import Path


def _strings(value: object) -> set[str]:
    found: set[str] = set()
    if isinstance(value, str):
        found.add(value.replace("\\", "/"))
    elif isinstance(value, dict):
        for item in value.values():
            found |= _strings(item)
    elif isinstance(value, list):
        for item in value:
            found |= _strings(item)
    return found


def _load_record(text: str) -> set[str]:
    try:
        return _strings(json.loads(text))
    except json.JSONDecodeError:
        return set()


def opened_paths(trace: Path) -> set[str]:
    paths = [trace]
    if trace.is_dir():
        paths = sorted(
            path for path in trace.rglob("*")
            if path.is_file() and path.suffix in {".json", ".jsonl"}
        )
    opened: set[str] = set()
    for path in paths:
        raw = path.read_text(encoding="utf-8", errors="replace")
        if path.suffix == ".jsonl":
            for line in raw.splitlines():
                line = line.strip()
                if line:
                    opened |= _load_record(line)
        else:
            opened |= _load_record(raw)
    return opened


def skill_opens(opened: set[str]) -> int:
    return sum(1 for item in opened if item.endswith("SKILL.md") or item == "SKILL.md")


def candidates(skill: Path, trace: Path | None) -> dict:
    refs = sorted((skill / "references").glob("*.md")) if (skill / "references").is_dir() else []
    rels = [path.relative_to(skill).as_posix() for path in refs]
    if trace is None:
        return {
            "traced": False,
            "reason": "no developer-observability trace; no deletion candidates",
            "candidates": [],
            "skill_opens": 0,
        }
    opened = opened_paths(trace)
    missed = [
        rel for rel in rels
        if not any(rel == item or item.endswith("/" + rel) or rel in item for item in opened)
    ]
    return {
        "traced": True,
        "reason": None,
        "candidates": missed,
        "skill_opens": skill_opens(opened),
    }
