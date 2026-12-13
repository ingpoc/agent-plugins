#!/usr/bin/env python3
"""AST + entry-receipt boundary lint for Inbox production-path tests (PR 4).

Inbox tests may import the public facade, corpus harness, disk writers and
transports. Calls/imports of deleted adapters and internal authority/ranking
helpers from migrated suites fail (alias-aware). Suites must record a
production entry receipt. Legacy suite exemption removed in PR 4.

`tracker_path_hash` may be called to materialize hashed job dirs (writer algorithm).
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "plugins" / "developer-observability"
TESTS = ROOT / "tests"

MIGRATED_GLOBS = (
    "test_inbox_rebuild*.py",
    "test_inbox_astra*.py",
    "test_inbox_corpus*.py",
    "test_inbox_prod_discipline.py",
    "test_inbox_snapshot_schema.py",
    "test_inbox_ui*.py",
)

# Meta lints that police other suites — no production entry of their own.
ENTRY_EXEMPT = {
    "test_inbox_prod_discipline.py",
}

FORBIDDEN_NAMES = {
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
    # Tautological / internal helpers — assert via load_inventory / build_inbox
    "select_authoritative",
    "extract_written_at",
    "tracker_aliases",
    "is_sync_cache_path",
    "_classify_coverage",
    "global_inventory",
    "rank_inventory",
    "rank_issue",
    "golden_score_example",
    "recurrence_R",
    "breadth_B",
    "freshness_F",
    "impact_I",
    "regression_G",
    "age_A",
}

FORBIDDEN_CALL_KWARGS = {
    "bcl_issues",
    "source_metas",
    "findings_meta",
    "revisions",
}

ENTRY_CALLS = {
    "load_inventory",
    "build_inbox",
    "build_inbox_evidence",
    "validate_inbox_snapshot",
    "assert_single_reads",
}


def _migrated_files() -> list[Path]:
    files: list[Path] = []
    for pattern in MIGRATED_GLOBS:
        files.extend(TESTS.glob(pattern))
    return sorted({path.resolve() for path in files if path.is_file() and path.suffix == ".py"})


def _display(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT.resolve()))
    except ValueError:
        return path.name


def check_file(path: Path) -> list[str]:
    errors: list[str] = []
    try:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
    except SyntaxError as error:
        return [f"{path}: syntax error: {error}"]

    aliases: dict[str, str] = {}
    entry_seen = False
    seen_err: set[str] = set()
    label = _display(path)

    def add(msg: str) -> None:
        if msg not in seen_err:
            seen_err.add(msg)
            errors.append(msg)

    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                local = alias.asname or alias.name
                aliases[local] = alias.name
                if alias.name in FORBIDDEN_NAMES:
                    add(
                        f"{label}:{node.lineno}: "
                        f"forbidden import {alias.name!r} — use load_inventory / build_inbox / public facade"
                    )
        if isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg in FORBIDDEN_CALL_KWARGS:
                    add(
                        f"{label}:{node.lineno}: "
                        f"forbidden kwarg {kw.arg!r} — do not inject preprocessing results"
                    )
            resolved = None
            if isinstance(node.func, ast.Name):
                resolved = aliases.get(node.func.id, node.func.id)
            elif isinstance(node.func, ast.Attribute):
                resolved = node.func.attr
            if resolved in FORBIDDEN_NAMES:
                add(
                    f"{label}:{node.lineno}: "
                    f"forbidden call {resolved!r} — production ingest / build_inbox only"
                )
            if resolved in ENTRY_CALLS:
                entry_seen = True
            if isinstance(node.func, ast.Attribute) and node.func.attr in ENTRY_CALLS:
                entry_seen = True

    if path.name not in ENTRY_EXEMPT and not entry_seen:
        add(
            f"{label}: missing production entry receipt "
            f"(call load_inventory / build_inbox / build_inbox_evidence / validate_inbox_snapshot)"
        )
    return errors


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    files = _migrated_files()
    if not files and "--allow-empty" not in argv:
        print("check_inbox_boundaries: no migrated Inbox test suites found", file=sys.stderr)
        return 1
    errors: list[str] = []
    for path in files:
        errors.extend(check_file(path))
    if errors:
        print("\n".join(errors), file=sys.stderr)
        return 1
    print(f"check_inbox_boundaries ok ({len(files)} migrated file(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
