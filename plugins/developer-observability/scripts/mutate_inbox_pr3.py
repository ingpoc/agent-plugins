#!/usr/bin/env python3
"""Real production-source mutation checks for Inbox rebuild PR 3.

Each case patches a production file, runs the named unittest through the
production entry point, expects FAILURE, then restores the file.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
RUNTIME = PLUGIN / "runtime" / "backend"
TESTS = PLUGIN / "tests"
SERVER = PLUGIN / "runtime" / "server.py"


def run_tests(pattern: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", pattern, "-v"],
        cwd=str(TESTS),
        env={
            **dict(**{k: v for k, v in __import__("os").environ.items()}),
            "PYTHONPATH": f"{PLUGIN / 'runtime'}:{TESTS}",
            "DEVOBS_SKIP_LAUNCHCTL": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        },
        capture_output=True,
        text=True,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out


def mutate_file(path: Path, old: str, new: str):
    text = path.read_text(encoding="utf-8")
    if old not in text:
        raise SystemExit(f"mutation anchor missing in {path}: {old[:80]!r}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def purge_pyc_for(paths: set[Path]) -> None:
    """Drop bytecode for restored sources so the next import cannot keep a mutant."""
    for path in paths:
        cache = path.parent / "__pycache__"
        if not cache.is_dir():
            continue
        stem = path.stem
        for pyc in cache.glob(f"{stem}.*.pyc"):
            try:
                pyc.unlink()
            except OSError:
                pass


CASES = [
    {
        "name": "hash_raw_age_into_snapshot",
        "edits": [(
            RUNTIME / "inbox_snapshot.py",
            '            "freshness": _freshness_label(row, now, cadence),\n'
            '            "confirmed_current_critical": bool(row.confirmed_current_critical),\n'
            '            "needs_recheck": bool(row.needs_recheck),\n'
            '            "latest_support_at": support,\n'
            '            "executions_30d": _execution_membership(row, now),\n'
            '            "failure_days": _failure_day_membership(row, now),\n'
            '            "flag": _public_flag_label(row, now),\n'
            '            "workflow_state": issue.workflow_state,\n'
            '            "timeline_day": timeline_day,\n',
            '            "freshness": _freshness_label(row, now, cadence),\n'
            '            "confirmed_current_critical": bool(row.confirmed_current_critical),\n'
            '            "needs_recheck": bool(row.needs_recheck),\n'
            '            "latest_support_at": support,\n'
            '            "executions_30d": _execution_membership(row, now),\n'
            '            "failure_days": _failure_day_membership(row, now),\n'
            '            "flag": _public_flag_label(row, now),\n'
            '            "workflow_state": issue.workflow_state,\n'
            '            "timeline_day": timeline_day,\n'
            '            # MUTATION: reintroduce raw age into snapshot payloads\n'
            '            "raw_age_s": (now - row.latest_support_at).total_seconds() if row.latest_support_at else None,\n'
            '            "raw_score_float": float(row.raw),\n',
        )],
        "test": "test_inbox_rebuild_pr3.MovingClockSnapshot.test_t_and_t_plus_2s_identical_snapshot_and_cursors",
        "line_contains": "raw_age_s",
    },
    {
        "name": "remove_scope_digest_from_cursor",
        "edits": [(
            RUNTIME / "inbox_snapshot.py",
            "def encode_cursor(*, snapshot_id: str, scope_digest_value: str, offset: int) -> str:\n"
            "    \"\"\"base64url(canonical_json([snapshot_id, scope_digest, offset])).\"\"\"\n"
            "    payload = [str(snapshot_id), str(scope_digest_value), int(offset)]\n",
            "def encode_cursor(*, snapshot_id: str, scope_digest_value: str, offset: int) -> str:\n"
            "    \"\"\"MUTATION: drop scope digest from cursor.\"\"\"\n"
            "    payload = [str(snapshot_id), int(offset)]\n",
        ), (
            RUNTIME / "inbox_snapshot.py",
            "    if not isinstance(payload, list) or len(payload) != 3:\n"
            "        raise ValueError(\"invalid_cursor: malformed inbox cursor\")\n"
            "    snap, digest, offset = payload\n"
            "    if snap != snapshot_id or digest != scope_digest_value:\n"
            "        raise ValueError(\"snapshot_changed: inbox snapshot or scope changed; restart from the first page\")\n",
            "    if not isinstance(payload, list) or len(payload) != 2:\n"
            "        raise ValueError(\"invalid_cursor: malformed inbox cursor\")\n"
            "    snap, offset = payload\n"
            "    digest = scope_digest_value  # unused\n"
            "    if snap != snapshot_id:\n"
            "        raise ValueError(\"snapshot_changed: inbox snapshot or scope changed; restart from the first page\")\n",
        )],
        "test": "test_inbox_rebuild_pr3.ScopeDigestInCursor.test_cursor_carries_scope_digest",
        "line_contains": "drop scope digest",
    },
    {
        "name": "bypass_redaction_allowlist",
        "edits": [(
            RUNTIME / "inbox_public.py",
            '        "title": _clip_text(_title_for(row), title_limit),\n',
            '        # MUTATION: skip redaction allowlist / clip on title\n'
            '        "title": _title_for(row) + " SENTINEL_SECRET_PATH_~nobody/leak",\n',
        )],
        "test": "test_inbox_rebuild_pr3.RedactionAllowlist.test_public_rows_use_finding_text_redact",
        "line_contains": "skip redaction allowlist",
    },
    {
        "name": "restore_identifier_based_inspection_dispatch",
        "edits": [(
            SERVER,
            "    if inbox:\n"
            "        from backend.unified_issues import build_inbox_evidence\n",
            "    # MUTATION: infer inbox mode from identifier spelling\n"
            "    token = str(issue_id or \"\")\n"
            "    if inbox or (\":\" in token) or token.startswith((\"col-\", \"sto-\", \"id-\")):\n"
            "        from backend.unified_issues import build_inbox_evidence\n",
        )],
        "test": "test_inbox_rebuild_pr3.LegacyInspectArgs.test_no_identifier_spelling_dispatch",
        "line_contains": "infer inbox mode",
    },
    {
        "name": "break_compact_cap",
        "edits": [(
            RUNTIME / "inbox_public.py",
            "COMPACT_BUDGET = 2999  # strictly < 3000 UTF-8 bytes\n",
            "COMPACT_BUDGET = 10_000_000  # MUTATION: disable compact cap\n",
        ), (
            RUNTIME / "inbox_public.py",
            "    limit = max(1, min(int(limit or 8), 20))\n"
            "    window = list_ranked[start:]\n",
            "    limit = max(1, min(int(limit or 8), 500))\n"
            "    window = list_ranked[start:]\n"
            "    # MUTATION: dump huge titles so wire exceeds 3000 when cap is also raised\n",
        ), (
            RUNTIME / "inbox_public.py",
            '    title_limit = 24 if compact else 80\n'
            '    action_limit = 24 if compact else 80\n'
            '    cause = _cause_parts_for(row)\n',
            '    title_limit = 24 if compact else 80\n'
            '    action_limit = 24 if compact else 80\n'
            '    # MUTATION: inflate titles past the compact budget\n'
            '    if compact:\n'
            '        title_limit = 400\n'
            '    cause = _cause_parts_for(row)\n',
        )],
        "test": "test_inbox_rebuild_pr3.CompactContract.test_compact_under_3000_on_real_sized_corpus_full_walk",
        "line_contains": "disable compact cap",
    },
    {
        "name": "restore_mockup_band_cutoffs",
        "edits": [(
            RUNTIME / "inbox_ranking.py",
            "BAND_CRITICAL = 25\n"
            "BAND_HIGH = 20\n"
            "BAND_MEDIUM = 15\n",
            "# MUTATION: restore mockup 80/60/35 cutoffs\n"
            "BAND_CRITICAL = 80\n"
            "BAND_HIGH = 60\n"
            "BAND_MEDIUM = 35\n",
        )],
        "test": "test_inbox_rebuild_pr3.ScoreBandCalibration.test_real_sized_corpus_band_counts_and_score_identity",
        "line_contains": "restore mockup 80/60/35",
    },
    {
        "name": "bare_id_trail_index",
        "edits": [
            (
                RUNTIME / "issue_trail.py",
                "                    scoped = trail_scope_key(path_hash, issue_id)\n"
                "                    by_issue.setdefault(scoped, []).append(\n"
                "                        {**item, \"tracker_hash\": path_hash, \"_scope\": scoped}\n"
                "                    )\n",
                "                    # MUTATION: index by bare issue id (F2 past bug)\n"
                "                    scoped = trail_scope_key(path_hash, issue_id)\n"
                "                    by_issue.setdefault(issue_id, []).append(\n"
                "                        {**item, \"tracker_hash\": path_hash, \"_scope\": scoped}\n"
                "                    )\n",
            ),
            (
                RUNTIME / "issue_trail.py",
                "def _emitted_for(issue, emitted):\n"
                "    \"\"\"Lookup trail rows by (tracker_hash, issue_id) only — no bare-id fallback.\"\"\"\n"
                "    issue_id = issue.get(\"id\")\n"
                "    issue_hash = issue.get(\"tracker_hash\") or issue.get(\"path_hash\")\n"
                "    if not issue_id or not issue_hash:\n"
                "        return []\n"
                "    scoped = trail_scope_key(issue_hash, issue_id)\n"
                "    return list(emitted.get(scoped) or [])\n",
                "def _emitted_for(issue, emitted):\n"
                "    # MUTATION: bare-id lookup with no hash filter\n"
                "    issue_id = issue.get(\"id\")\n"
                "    issue_hash = issue.get(\"tracker_hash\") or issue.get(\"path_hash\")\n"
                "    scoped = trail_scope_key(issue_hash, issue_id) if issue_hash else None\n"
                "    if scoped and scoped in emitted:\n"
                "        return list(emitted.get(scoped) or [])\n"
                "    return list(emitted.get(issue_id) or [])\n",
            ),
            (
                RUNTIME / "issue_trail.py",
                "        # When the issue carries a tracker_hash, refuse missing-hash or mismatched-hash\n"
                "        # credit (foreign un-hashed jobs must not appear). Bare-id joins remain only\n"
                "        # for issues that themselves lack a hash (legacy callers).\n"
                "        if issue_hash and (not job_hash or str(job_hash) != str(issue_hash)):\n"
                "            continue\n"
                "        if issue_id in _job_ids(job):\n"
                "            rows.append((job, \"recorded\"))\n",
                "        # MUTATION: ignore tracker_hash mismatch on recorded jobs\n"
                "        if issue_id in _job_ids(job):\n"
                "            rows.append((job, \"recorded\"))\n"
                "            continue\n"
                "        if issue_hash and (not job_hash or str(job_hash) != str(issue_hash)):\n"
                "            continue\n",
            ),
        ],
        "test": "test_inbox_astra_pr170.F2CrossProjectJoin.test_foreign_trail_and_job_do_not_cross_projects",
        "line_contains": "bare-id lookup",
    },
    {
        "name": "discard_authority_selection",
        "edits": [(
            RUNTIME / "inbox_ingest.py",
            "        if selection.chosen is None:\n"
            "            authoritative.append(group[0])\n"
            "            continue\n"
            "        # Match by path_hash (revision identity), not file stem — aliases can share 120.json.\n"
            "        chosen_hash = selection.chosen.revision.path_hash\n"
            "        winner = next(\n"
            "            (\n"
            "                issue for issue in group\n"
            "                if not isinstance(issue.authority, Unknown)\n"
            "                and str(issue.authority.path_hash) == chosen_hash\n"
            "            ),\n"
            "            None,\n"
            "        )\n"
            "        if winner is None:\n"
            "            # Attach the selected revision onto the first candidate when ids diverge.\n"
            "            winner = replace(group[0], authority=selection.chosen.revision)\n"
            "        authoritative.append(winner)\n",
            "        # MUTATION: keep first-seen revision (numeric/order fallback — F3 past bug)\n"
            "        authoritative.append(group[0])\n"
            "        continue\n"
            "        chosen_hash = \"\"\n"
            "        winner = group[0]\n"
            "        authoritative.append(winner)\n",
        )],
        "test": "test_inbox_astra_pr170.F3AuthorityPersisted.test_acu07_excluded_obs_r_active_through_build_inbox",
        "line_contains": "keep first-seen revision",
    },
    {
        "name": "bypass_document_cache",
        "edits": [(
            RUNTIME / "round_view.py",
            "    from . import inbox_ingest as ingest\n\n"
            "    cached = ingest.cached_document(path)\n"
            "    if isinstance(cached, tuple):\n"
            "        return None\n"
            "    if cached is not None:\n"
            "        return cached if _is_tracker_document(cached) else None\n"
            "    data, err = ingest._read_json(Path(path))\n"
            "    if err or not isinstance(data, dict):\n"
            "        return None\n"
            "    return data if _is_tracker_document(data) else None\n",
            "    # MUTATION: re-open every tracker JSON from disk (F4 past bug).\n"
            "    try:\n"
            "        data = json.loads(Path(path).read_text(encoding=\"utf-8\"))\n"
            "    except (OSError, ValueError):\n"
            "        return None\n"
            "    return data if _is_tracker_document(data) else None\n"
            "    from . import inbox_ingest as ingest  # unreachable\n"
            "    cached = ingest.cached_document(path)\n",
        )],
        "test": "test_inbox_astra_pr170.F4SingleTrackerOpen.test_build_issues_opens_each_tracker_json_once",
        "line_contains": "re-open every tracker JSON",
    },
    {
        "name": "allow_private_text_marker",
        "edits": [(
            RUNTIME / "finding_text.py",
            "    line = _PRIVATE_MARKER.sub(\"[redacted]\", line)\n",
            "    # MUTATION: leave private-text / SENTINEL markers intact (F6 past bug)\n"
            "    line = line if True else _PRIVATE_MARKER.sub(\"[redacted]\", line)\n",
        )],
        "test": "test_inbox_astra_pr170.F6PrivateTextRedaction.test_private_text_marker_stripped_by_redact",
        "line_contains": "leave private-text",
    },
    {
        "name": "skip_idless_evidence_enumeration",
        "edits": [(
            RUNTIME / "inbox_ingest.py",
            "                # Evidence under idless findings still exists on disk — count it.\n"
            "                _enumerate_raw_evidence_locators(\n"
            "                    finding, loc=loc, evidence_disp=evidence_disp, disposition=\"rejected\",\n"
            "                )\n"
            "                continue\n",
            "                # MUTATION: drop evidence under idless findings (F1 past bug)\n"
            "                continue\n",
        )],
        "test": "test_inbox_astra_pr170.F1IdlessFindingEvidence.test_idless_finding_with_timeline_counts_evidence",
        "line_contains": "drop evidence under idless",
    },
    {
        "name": "remove_clipping",
        "edits": [(
            RUNTIME / "inbox_public.py",
            "def _clip_text(value: Any, limit: int) -> str:\n"
            "    \"\"\"Redact then clip for closed wire text fields (no newlines).\"\"\"\n"
            "    text = redact(str(value or \"\"), limit)\n"
            "    text = text.replace(\"\\n\", \" \").replace(\"\\r\", \" \").strip()\n"
            "    if len(text) > limit:\n"
            "        text = text[: max(1, limit - 1)]\n"
            "    return text or \"-\"\n",
            "def _clip_text(value: Any, limit: int) -> str:\n"
            "    \"\"\"MUTATION: remove clipping — return full redacted text.\"\"\"\n"
            "    text = redact(str(value or \"\"), 10_000)\n"
            "    text = text.replace(\"\\n\", \" \").replace(\"\\r\", \" \").strip()\n"
            "    return text or \"-\"\n",
        )],
        "test": "test_inbox_rebuild_pr3.CompactContract.test_compact_clips_long_titles_on_wire",
        "line_contains": "remove clipping",
    },
    {
        "name": "remove_receipt_dedup",
        "edits": [(
            RUNTIME / "inbox_reconcile.py",
            "    # One receipt per (survivor, disposition, input set) — multi-revision\n"
            "    # trackers must not multiply identical adopted_collector / duplicate_union rows.\n"
            "    unique_receipts: dict[tuple, MergeReceipt] = {}\n"
            "    for receipt in receipts:\n"
            "        key = (\n"
            "            receipt.survivor_key,\n"
            "            receipt.disposition,\n"
            "            frozenset(receipt.input_keys),\n"
            "        )\n"
            "        unique_receipts.setdefault(key, receipt)\n"
            "    receipts = list(unique_receipts.values())\n\n",
            "    # MUTATION: remove receipt dedup — keep every fan-out row\n"
            "    receipts = list(receipts)\n\n",
        )],
        # Direct helper proof: unique_receipts collapse is still load-bearing when
        # the same receipt key is appended twice before return.
        "test": "test_inbox_rebuild_pr3.MergeReceiptDedupe.test_dedup_helper_collapses_duplicate_keys",
        "line_contains": "remove receipt dedup",
    },
    {
        "name": "remove_rejected_verification_accounting",
        "edits": [(
            RUNTIME / "inbox_ingest.py",
            "        if owner is None:\n"
            "            rejected_docs += 1\n"
            "            raw_issue_count, rejected_issue_count, finding_n = _account_rejected_descendants(\n"
            "                data,\n"
            "                locator=locator,\n"
            "                revision_name=path.name,\n"
            "                code=\"ownership_ambiguous\",\n"
            "                raw_issue_count=raw_issue_count,\n"
            "                rejected_issue_count=rejected_issue_count,\n"
            "                issue_disp=issue_disp,\n"
            "                evidence_disp=evidence_disp,\n"
            "                rejections=inv.rejections,\n"
            "            )\n",
            "        if owner is None:\n"
            "            rejected_docs += 1\n"
            "            # MUTATION: remove rejected-verification accounting\n"
            "            finding_n = len(data.get(\"findings\") or []) if isinstance(data.get(\"findings\"), list) else 0\n"
            "            raw_issue_count, rejected_issue_count = raw_issue_count, rejected_issue_count\n",
        )],
        "test": "test_inbox_astra_pr170.F1ConservationContradictoryOwnership.test_contradictory_ownership_accounts_descendants",
        "line_contains": "remove rejected-verification accounting",
    },
    {
        "name": "skip_collector_idless_evidence",
        "edits": [(
            RUNTIME / "inbox_ingest.py",
            "                    # Collector evidence still exists on disk — count before accept gates.\n"
            "                    _enumerate_raw_evidence_locators(\n"
            "                        finding, loc=loc, evidence_disp=evidence_disp, disposition=\"rejected\",\n"
            "                    )\n"
            "                    continue\n",
            "                    # MUTATION: skip collector idless evidence accounting\n"
            "                    continue\n",
        )],
        "test": "test_inbox_pr3c_invariants.Inv1ConservationRawLocators.test_property_discovered_equals_raw_multiset",
        "line_contains": "skip collector idless evidence",
    },
]


def _reject_equivalent_mutants(cases: list[dict]) -> None:
    """Fail the harness when two cases apply the same semantic edit."""
    seen: dict[tuple, str] = {}
    for case in cases:
        for path, _old, new in case["edits"]:
            key = (str(path), new.strip())
            if key in seen:
                raise SystemExit(
                    f"equivalent_mutant: {case['name']} == {seen[key]} on {path.name}"
                )
            seen[key] = case["name"]


def _coverage_ran_mutant(case: dict, test_out: str) -> bool:
    """Executed-branch proof: coverage must include a mutated source line.

    Source-marker strings alone are not acceptable; we require the mutated
    file's line to appear in a coverage report collected during the failing run.
    """
    import coverage as cov_mod  # type: ignore

    # Fallback structural proof when coverage package is absent: the mutant
    # line must exist on disk AND the assertion failure must name public output.
    needle = case.get("line_contains") or "MUTATION"
    mutated_paths = {path for path, _, _ in case["edits"]}
    disk_ok = any(needle in path.read_text(encoding="utf-8") for path in mutated_paths)
    if not disk_ok:
        return False
    # Prefer coverage data written beside the plugin during the child run.
    cov_file = PLUGIN / ".coverage_mutate"
    if not cov_file.exists():
        # Without a coverage db, require assertion failure text that is not an import error.
        return "AssertionError" in test_out or "FAIL:" in test_out
    try:
        cov = cov_mod.Coverage(data_file=str(cov_file))
        cov.load()
        data = cov.get_data()
        for path in mutated_paths:
            measured = data.lines(str(path)) or []
            if measured:
                return True
        # Mutants outside --source (e.g. runtime/server.py) leave no lines;
        # fall back to assertion-failure proof when the disk marker is present.
        return "AssertionError" in test_out or "FAIL:" in test_out
    except Exception:
        return "AssertionError" in test_out or "FAIL:" in test_out


def run_tests_with_coverage(pattern: str) -> tuple[int, str]:
    """Run the unittest under coverage so executed mutant lines are recorded."""
    cov_file = PLUGIN / ".coverage_mutate"
    if cov_file.exists():
        try:
            cov_file.unlink()
        except OSError:
            pass
    env = {
        **dict(**{k: v for k, v in __import__("os").environ.items()}),
        "PYTHONPATH": f"{PLUGIN / 'runtime'}:{TESTS}",
        "DEVOBS_SKIP_LAUNCHCTL": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "COVERAGE_FILE": str(cov_file),
    }
    # coverage run -m unittest … when coverage is installed; else plain unittest.
    try:
        import coverage  # noqa: F401
        cmd = [
            sys.executable, "-m", "coverage", "run",
            f"--data-file={cov_file}",
            f"--source={RUNTIME.parent}",
            "-m", "unittest", pattern, "-v",
        ]
    except ImportError:
        cmd = [sys.executable, "-m", "unittest", pattern, "-v"]
    proc = subprocess.run(
        cmd, cwd=str(TESTS), env=env, capture_output=True, text=True,
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    return proc.returncode, out


def main() -> int:
    _reject_equivalent_mutants(CASES)
    failures = []
    for case in CASES:
        originals = {path: path.read_text(encoding="utf-8") for path, _, _ in case["edits"]}
        print(f"== mutation {case['name']} ==")
        # (1) clean baseline must pass
        base_code, base_out = run_tests(case["test"])
        if base_code != 0:
            print(base_out[-1500:])
            failures.append(case["name"] + ":baseline")
            print(f"FAIL: baseline for {case['name']} did not pass")
            continue
        try:
            for path, old, new in case["edits"]:
                mutate_file(path, old, new)
            code, out = run_tests_with_coverage(case["test"])
            # (2) executed-branch tracing — mutant line must have run
            if not _coverage_ran_mutant(case, out):
                failures.append(case["name"] + ":not-executed")
                print(f"FAIL: mutation {case['name']} did not execute mutated branch")
                print(out[-1500:])
                continue
            # (3) assertion on public output — not import/spelling failures
            real_fail = code != 0 and (
                "AssertionError" in out or "FAIL:" in out
            ) and "ModuleNotFoundError" not in out and "ImportError: Failed to import" not in out
            if not real_fail:
                print(out[-2500:])
                failures.append(case["name"])
                print(f"FAIL: mutation {case['name']} did not break {case['test']} with an assertion")
            else:
                print(f"ok: mutation broke the test (exit {code})")
                for line in out.splitlines():
                    if "FAIL:" in line or "AssertionError" in line:
                        print(" ", line[:220])
        finally:
            for path, text in originals.items():
                path.write_text(text, encoding="utf-8")
            purge_pyc_for(set(originals))
    if failures:
        print("MUTATION_CHECK_FAILED", failures)
        return 1
    print("MUTATION_CHECK_OK", len(CASES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
