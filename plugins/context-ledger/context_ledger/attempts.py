"""Append-only attempt log outside SQLite. A database failure still leaves a line."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any


class AttemptLog:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.drops = 0

    def write(self, record: dict[str, Any], *, echo: bool = True) -> None:
        line = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
        stored = self._append(line)
        echoed = True
        if echo:
            echoed = self._stderr(line)
        if not stored or not echoed:
            self.drops += 1
            self._stderr(json.dumps({"event": "log_drop", "n": self.drops}, separators=(",", ":")) + "\n")

    def has_direct(self, attempt_id: str, escalate: str) -> bool:
        if self.path.is_symlink() or not self.path.is_file():
            return False
        try:
            text = self.path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            return False
        for line in text.splitlines():
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if (
                isinstance(row, dict)
                and row.get("attempt_id") == attempt_id
                and row.get("path") == "direct"
                and row.get("escalate") == escalate
            ):
                return True
        return False

    def _append(self, line: str) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            if self.path.is_symlink() or (self.path.exists() and not self.path.is_file()):
                return False
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
            return True
        except OSError:
            return False

    @staticmethod
    def _stderr(line: str) -> bool:
        try:
            sys.stderr.write(line)
            sys.stderr.flush()
            return True
        except OSError:
            return False
