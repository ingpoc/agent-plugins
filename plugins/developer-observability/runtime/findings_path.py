"""One resolver for the collected findings snapshot every read path opens."""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_OUT = "~/.local/share/developer-observability/collected"
DEFAULT_CONFIG = "~/.config/developer-observability/config.json"


def load_config(path=None):
    config_path = Path(path or os.environ.get("OBSERVABILITY_CONFIG") or DEFAULT_CONFIG).expanduser()
    try:
        config = json.loads(config_path.read_text())
    except (OSError, ValueError):
        return {}
    return config if isinstance(config, dict) else {}


def resolve_collected_dir(config=None):
    """Directory that holds findings.json: collector.out, else the default out dir."""
    config = load_config() if config is None else config
    settings = config.get("collector") if isinstance(config.get("collector"), dict) else {}
    return Path(settings.get("out") or DEFAULT_OUT).expanduser()


def resolve_findings_path(config=None):
    """Snapshot file: DEVOBS_FINDINGS_JSON, else config collector.out, else the default."""
    env = os.environ.get("DEVOBS_FINDINGS_JSON")
    if env:
        return Path(env).expanduser()
    return resolve_collected_dir(config) / "findings.json"
