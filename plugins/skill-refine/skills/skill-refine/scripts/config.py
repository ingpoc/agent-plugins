"""Per-repo skill-refine settings. A missing file resolves to the defaults."""

from __future__ import annotations

import tomllib
from pathlib import Path

DEFAULTS = {
    "principles_specific_min": 3,
    "principles_specific_max": 6,
    "ablation_size_gate_bytes": 20480,
    "prune_margin": 2,
    "frequent_load_min": 5,
    "frequently_loaded": False,
}
INT_KEYS = (
    "principles_specific_min",
    "principles_specific_max",
    "ablation_size_gate_bytes",
    "prune_margin",
    "frequent_load_min",
)


def load_config(start: Path) -> dict:
    """Walk from `start` to the git root. Missing `.skill-refine.toml` keeps DEFAULTS."""
    cfg = dict(DEFAULTS)
    cfg["source"] = None
    current = start if start.is_dir() else start.parent
    found: Path | None = None
    while True:
        candidate = current / ".skill-refine.toml"
        if candidate.is_file():
            found = candidate
            break
        if (current / ".git").exists() or current.parent == current:
            break
        current = current.parent
    if found is None:
        return cfg
    data = tomllib.loads(found.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"{found}: expected a table")
    for key in INT_KEYS:
        if key not in data:
            continue
        value = data[key]
        if isinstance(value, bool) or not isinstance(value, int):
            raise ValueError(f"{found}: {key} must be an integer")
        cfg[key] = value
    if "frequently_loaded" in data:
        value = data["frequently_loaded"]
        if not isinstance(value, bool):
            raise ValueError(f"{found}: frequently_loaded must be true or false")
        cfg["frequently_loaded"] = value
    if cfg["principles_specific_min"] > cfg["principles_specific_max"]:
        raise ValueError(f"{found}: principles_specific_min exceeds principles_specific_max")
    cfg["source"] = str(found)
    return cfg
