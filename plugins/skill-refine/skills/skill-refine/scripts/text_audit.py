"""Inventory agent-facing claims as restates-code, enforceable, or judgement."""

from __future__ import annotations

import re
from pathlib import Path

DEF_RE = re.compile(r"^(?:async\s+def|def|class)\s+([A-Za-z_][A-Za-z0-9_]*)", re.M)
TICK_RE = re.compile(r"`([^`]+)`")
ENFORCE_RE = re.compile(
    r"\b(must|never|at most|at least|exactly|no more than|no fewer than)\b",
    re.I,
)
ACTIONS = {
    "restates-code": "delete",
    "enforceable": "test/lint then delete",
    "judgement": "keep",
}


def agent_markdown(skill: Path) -> list[Path]:
    files: list[Path] = []
    for name in ("SKILL.md", "principles.md"):
        path = skill / name
        if path.is_file():
            files.append(path)
    refs = skill / "references"
    if refs.is_dir():
        files.extend(sorted(path for path in refs.glob("*.md") if path.is_file()))
    return files


def code_names(skill: Path) -> set[str]:
    names: set[str] = set()
    for path in skill.rglob("*.py"):
        if any(part in {".git", "__pycache__"} for part in path.parts):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        names.update(DEF_RE.findall(text))
    return names


def prose_lines(text: str) -> list[str]:
    lines: list[str] = []
    fenced = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            fenced = not fenced
            continue
        if fenced or not stripped:
            continue
        if stripped.startswith(("#", "|", "<!--")) or stripped == "---":
            continue
        lines.append(stripped)
    return lines


def template_lines(skill: Path) -> set[str]:
    path = skill / "references" / "principles-template.md"
    if not path.is_file():
        checker = Path(__file__).resolve().parents[1] / "references" / "principles-template.md"
        path = checker if checker.is_file() else path
    if not path.is_file():
        return set()
    return {line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()}


def classify(claim: str, names: set[str], shared: set[str]) -> str:
    if claim in shared:
        return "judgement"
    for token in TICK_RE.findall(claim):
        head = token.split("(")[0].strip().split(".")[-1]
        if head in names:
            return "restates-code"
    if ENFORCE_RE.search(claim):
        return "enforceable"
    return "judgement"


def audit(skill: Path) -> dict:
    names = code_names(skill)
    shared = template_lines(skill)
    rows: list[dict[str, str]] = []
    for path in agent_markdown(skill):
        rel = path.relative_to(skill).as_posix()
        for line in prose_lines(path.read_text(encoding="utf-8")):
            kind = classify(line, names, shared)
            rows.append({
                "claim": f"{rel}: {line}",
                "class": kind,
                "action": ACTIONS[kind],
            })
    return {"rows": rows, "table": table(rows)}


def table(rows: list[dict[str, str]]) -> str:
    body = ["| claim | class | action |", "| --- | --- | --- |"]
    for row in rows:
        cells = [row[key].replace("|", "/") for key in ("claim", "class", "action")]
        body.append("| " + " | ".join(cells) + " |")
    return "\n".join(body) + "\n"
