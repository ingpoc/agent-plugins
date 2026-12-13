#!/usr/bin/env python3
"""AST + entrypoint boundary lint for Inbox production-path tests (PR 1).

Inbox tests may import the public facade, corpus harness, disk writers and
transports. Calls/imports of internal merge/ranking/authority adapters from
*migrated* suites fail. Legacy suites are temporarily exempt until PR 4.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "developer-observability"
TESTS = ROOT / "tests"

# Migrated suites — enforced now
MIGRATED_GLOBS = (
    "test_inbox_rebuild*.py",
    "test_inbox_corpus*.py",
    "test_inbox_prod_discipline.py",
    "inbox_corpus/**/*.py",
)

# Temporary legacy exemption (removed in PR 4)
LEGACY_EXEMPT = {
    "test_unified_inbox.py",
    "test_inbox_round2.py",
    "test_inbox_round3.py",
    "test_inbox_round4.py",
    "test_inbox_ui.mjs",
}

FORBIDDEN_IMPORTS = {
    "merge_inbox",
    "finding_to_record",
    "bcl_to_record",
    "score_priority",
    "compact_inbox",
    "paginate_inbox",
    "_dedupe_latest_pr",
    "_carry_failures",
    "_issue_authority_key",
    "_normalize_verification_evidence",
    "load_bcl_issues_safe",
}

FORBIDDEN_CALL_KWARGS = {
    # Hand-injected preprocessing into production facade
    "bcl_issues",
    "source_metas",
    "findings_meta",
    "revisions",
}

ALLOWED_MODULES = {
    "inbox_ingest",
    "inbox_authority",
    "inbox_domain",
    "inbox_reconcile",
    "inbox_ranking",
    "inbox_snapshot",
    "inbox_public",
    "unified_issues",
    "inbox_prod_helpers",
    "inbox_corpus",
    "finding_text",
}


def _migrated_files() -> list[Path]:
    files: list[Path] = []
    for pattern in MIGRATED_GLOBS:
        files.extend(TESTS.glob(pattern))
    return sorted({path.resolve() for path in files if path.is_file() and path.suffix == ".py"})


def check_file(path: Path) -> list[str]:
    errors: list[str] = []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as error:
        return [f"{path}: syntax error: {error}"]
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                name = alias.name
                if name in FORBIDDEN_IMPORTS:
                    errors.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}: "
                        f"forbidden import {name!r} — use load_inventory / public facade"
                    )
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg in FORBIDDEN_CALL_KWARGS:
                    errors.append(
                        f"{path.relative_to(ROOT)}:{node.lineno}: "
                        f"forbidden kwarg {kw.arg!r} — do not inject preprocessing results"
                    )
            # Forbidden direct helper calls
            func = node.func
            name = None
            if isinstance(func, ast.Name):
                name = func.id
            elif isinstance(func, ast.Attribute):
                name = func.attr
            if name in FORBIDDEN_IMPORTS:
                errors.append(
                    f"{path.relative_to(ROOT)}:{node.lineno}: "
                    f"forbidden call {name!r} — production ingest only"
                )
    return errors


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    files = _migrated_files()
    if not files and "--allow-empty" not in argv:
        # PR 1 must ship at least one migrated suite
        print("check_inbox_boundaries: no migrated Inbox test suites found", file=sys.stderr)
        return 1
    errors: list[str] = []
    for path in files:
        if path.name in LEGACY_EXEMPT:
            continue
        errors.extend(check_file(path))
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"check_inbox_boundaries ok ({len(files)} migrated file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
