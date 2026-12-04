"""Size-gated A/B/C ablation. The keep-cut rule is fixed before any score is read."""

from __future__ import annotations

import statistics
from pathlib import Path

RULE = (
    "keep the larger set only if its median is at least prune_margin "
    "above the smaller; otherwise the smaller set wins"
)


def agent_files(skill: Path) -> list[Path]:
    files: list[Path] = []
    for name in ("SKILL.md", "principles.md"):
        path = skill / name
        if path.is_file():
            files.append(path)
    refs = skill / "references"
    if refs.is_dir():
        files.extend(sorted(path for path in refs.glob("*.md") if path.is_file()))
    return files


def _bytes(paths: list[Path]) -> int:
    return sum(path.stat().st_size for path in paths)


def sets(skill: Path) -> dict[str, dict]:
    files = agent_files(skill)
    principles = [path for path in files if path.name == "principles.md"]
    references = [path for path in files if path.parent.name == "references"]
    skill_md = [path for path in files if path.name == "SKILL.md"]
    groups = {
        "A": files,
        "B": principles + references,
        "C": skill_md,
    }
    described = {}
    for name, paths in groups.items():
        described[name] = {
            "bytes": _bytes(paths),
            "files": [path.relative_to(skill).as_posix() for path in paths],
        }
    return described


def frequently_loaded(cfg: dict, skill_opens: int) -> bool:
    if cfg.get("frequently_loaded"):
        return True
    return skill_opens >= int(cfg["frequent_load_min"])


def decide(scores: dict, margin: int) -> str:
    """B vs C, then A vs that winner. Each set needs exactly 3 numeric reps."""
    medians = {}
    for name in ("A", "B", "C"):
        reps = scores.get(name)
        if not isinstance(reps, list) or len(reps) != 3:
            raise ValueError(f"set {name} needs 3 replicates")
        if any(isinstance(item, bool) or not isinstance(item, (int, float)) for item in reps):
            raise ValueError(f"set {name} replicates must be numbers")
        medians[name] = statistics.median(reps)
    winner = "B" if medians["B"] >= medians["C"] + margin else "C"
    if medians["A"] >= medians[winner] + margin:
        winner = "A"
    return winner


def run(skill: Path, cfg: dict, scores: dict | None = None, skill_opens: int = 0) -> dict:
    described = sets(skill)
    size = described["A"]["bytes"]
    gate = int(cfg["ablation_size_gate_bytes"])
    margin = int(cfg["prune_margin"])
    loaded = frequently_loaded(cfg, skill_opens)
    base = {
        "reps": 3,
        "margin": margin,
        "rule": RULE,
        "agent_bytes": size,
        "gate_bytes": gate,
        "sets": described,
        "scores": scores,
        "decision": None,
    }
    if size <= gate and not loaded:
        why = (
            f"skip ablation: agent text {size} bytes is within {gate} "
            "and the skill is not frequently loaded"
        )
        return {**base, "ran": False, "reason": why}
    result = {**base, "ran": True, "reason": None}
    if scores is not None:
        result["decision"] = decide(scores, margin)
    return result
