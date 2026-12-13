#!/usr/bin/env python3
"""Private Mini capture utility (read-only). Writes outside the public repo.

Guru runs this on the real machine; output is redacted before any public commit.
"""
from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--state-dir",
        type=Path,
        default=Path.home() / ".agents/state/batched-change-list",
    )
    parser.add_argument(
        "--findings",
        type=Path,
        default=Path.home() / ".local/share/developer-observability/collected/findings.json",
    )
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Private output directory (must NOT be inside the public repository)",
    )
    args = parser.parse_args()
    out = args.out.expanduser().resolve()
    out.mkdir(parents=True, exist_ok=True)
    meta = {"state_dir": str(args.state_dir), "findings": str(args.findings), "trackers": 0}
    trackers = out / "trackers"
    trackers.mkdir(exist_ok=True)
    if args.state_dir.is_dir():
        for path in sorted(args.state_dir.glob("*/*.json")):
            dest = trackers / path.parent.name / path.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, dest)
            meta["trackers"] += 1
        for events in args.state_dir.glob("**/events.jsonl"):
            rel = events.relative_to(args.state_dir)
            dest = out / "events" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(events, dest)
    if args.findings.is_file():
        shutil.copy2(args.findings, out / "findings.json")
    (out / "capture_meta.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps({"ok": True, "out": str(out), **meta}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
