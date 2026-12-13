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
            '            "workflow_state": issue.workflow_state,\n',
            '            "freshness": _freshness_label(row, now, cadence),\n'
            '            "confirmed_current_critical": bool(row.confirmed_current_critical),\n'
            '            "needs_recheck": bool(row.needs_recheck),\n'
            '            "latest_support_at": support,\n'
            '            "executions_30d": _execution_membership(row, now),\n'
            '            "workflow_state": issue.workflow_state,\n'
            '            "raw_age_s": (now - row.latest_support_at).total_seconds() if row.latest_support_at else None,\n'
            '            "raw_score_float": float(row.raw),\n',
        )],
        "test": "test_inbox_rebuild_pr3.MovingClockSnapshot.test_t_and_t_plus_2s_identical_snapshot_and_cursors",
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
    },
    {
        "name": "bypass_redaction_allowlist",
        "edits": [(
            RUNTIME / "inbox_public.py",
            '        "why": redact(row.why, 120),\n',
            '        "why": row.why + " SENTINEL_SECRET_PATH_~nobody/leak",\n',
        )],
        "test": "test_inbox_rebuild_pr3.RedactionAllowlist.test_public_rows_use_finding_text_redact",
    },
    {
        "name": "restore_identifier_based_inspection_dispatch",
        "edits": [(
            SERVER,
            "    if inbox:\n"
            "        from backend.unified_issues import build_inbox_evidence\n",
            "    token = str(issue_id or \"\")\n"
            "    if inbox or (\":\" in token) or token.startswith((\"col-\", \"sto-\", \"id-\")):\n"
            "        from backend.unified_issues import build_inbox_evidence\n",
        )],
        "test": "test_inbox_rebuild_pr3.LegacyInspectArgs.test_no_identifier_spelling_dispatch",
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
            "    window = ranked[start:]\n",
            "    limit = max(1, min(int(limit or 8), 500))\n"
            "    window = ranked[start:]\n"
            "    # MUTATION: dump huge titles so wire exceeds 3000 when cap is also raised\n",
        ), (
            RUNTIME / "inbox_public.py",
            "def project_compact_row(row: RankedIssue, *, now: datetime, cadence: CadencePolicy) -> dict:\n"
            "    issue = row.issue\n"
            "    return {\n"
            "        \"id\": _bound_id(issue.identity.key, 48),\n"
            "        \"title\": _title_for(row),\n"
            "        \"score\": int(row.score),\n"
            "        \"band\": row.band,\n"
            "        \"why\": redact(row.why, 40),\n"
            "        \"state\": _bound_id(issue.workflow_state or \"unknown\", 16),\n"
            "        \"fresh\": _bound_id(_fresh_label(row, now, cadence), 12),\n"
            "        \"next\": \"inspect\",\n"
            "        \"project\": _bound_id(str(issue.identity.project), 24),\n"
            "    }\n",
            "def project_compact_row(row: RankedIssue, *, now: datetime, cadence: CadencePolicy) -> dict:\n"
            "    issue = row.issue\n"
            "    return {\n"
            "        \"id\": _bound_id(issue.identity.key, 48),\n"
            "        \"title\": (\"X\" * 400) + _title_for(row),\n"
            "        \"score\": int(row.score),\n"
            "        \"band\": row.band,\n"
            "        \"why\": redact(row.why, 40) + (\"Y\" * 400),\n"
            "        \"state\": _bound_id(issue.workflow_state or \"unknown\", 16),\n"
            "        \"fresh\": _bound_id(_fresh_label(row, now, cadence), 12),\n"
            "        \"next\": \"inspect\",\n"
            "        \"project\": _bound_id(str(issue.identity.project), 24),\n"
            "        \"pad\": \"Z\" * 500,\n"
            "    }\n",
        )],
        "test": "test_inbox_rebuild_pr3.CompactContract.test_compact_under_3000_on_real_sized_corpus_full_walk",
    },
    {
        "name": "duplicate_merge_receipts",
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
            "    # MUTATION: keep duplicated merge receipts (past multi-revision fan-out)\n"
            "    receipts = list(receipts) + list(receipts)\n\n",
        )],
        "test": "test_inbox_rebuild_pr3.MergeReceiptDedupe.test_one_receipt_per_survivor_input_set",
    },
    {
        "name": "restore_mockup_band_cutoffs",
        "edits": [(
            RUNTIME / "inbox_ranking.py",
            "BAND_CRITICAL = 25\n"
            "BAND_HIGH = 20\n"
            "BAND_MEDIUM = 15\n",
            "BAND_CRITICAL = 80\n"
            "BAND_HIGH = 60\n"
            "BAND_MEDIUM = 35\n",
        )],
        "test": "test_inbox_rebuild_pr3.ScoreBandCalibration.test_real_sized_corpus_band_counts_and_score_identity",
    },
    {
        "name": "skip_rejected_descendant_accounting",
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
            "            # MUTATION: drop descendants without ledger accounting (F1 past bug)\n"
            "            finding_n = len(data.get(\"findings\") or []) if isinstance(data.get(\"findings\"), list) else 0\n"
            "            raw_issue_count, rejected_issue_count = raw_issue_count, rejected_issue_count\n",
        )],
        "test": "test_inbox_astra_pr170.F1ConservationContradictoryOwnership.test_contradictory_ownership_accounts_descendants",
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
                "    if scoped in emitted:\n"
                "        return emitted[scoped]\n"
                "    # Legacy callers may still key by bare id — only accept rows whose tracker_hash matches.\n"
                "    bare = emitted.get(issue_id) or []\n"
                "    if not bare:\n"
                "        return []\n"
                "    if not issue_hash:\n"
                "        return []\n"
                "    return [row for row in bare if str(row.get(\"tracker_hash\") or \"\") == str(issue_hash)]\n",
                "    # MUTATION: bare-id lookup with no hash filter\n"
                "    if scoped in emitted:\n"
                "        return emitted[scoped]\n"
                "    return list(emitted.get(issue_id) or [])\n",
            ),
            (
                RUNTIME / "issue_trail.py",
                "        if issue_id in _job_ids(job):\n"
                "            if issue_hash and job_hash and str(job_hash) != str(issue_hash):\n"
                "                continue\n"
                "            rows.append((job, \"recorded\"))\n",
                "        if issue_id in _job_ids(job):\n"
                "            # MUTATION: ignore tracker_hash mismatch on recorded jobs\n"
                "            rows.append((job, \"recorded\"))\n",
            ),
        ],
        "test": "test_inbox_astra_pr170.F2CrossProjectJoin.test_foreign_trail_and_job_do_not_cross_projects",
    },
    {
        "name": "discard_authority_selection",
        "edits": [(
            RUNTIME / "inbox_ingest.py",
            "        if selection.chosen is None:\n"
            "            authoritative.append(group[0])\n"
            "            continue\n"
            "        chosen_tid = str(selection.chosen.revision.tracker_id)\n"
            "        winner = next(\n"
            "            (\n"
            "                issue for issue in group\n"
            "                if not isinstance(issue.authority, Unknown)\n"
            "                and str(issue.authority.tracker_id) == chosen_tid\n"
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
            "        chosen_tid = str(selection.chosen.revision.tracker_id) if selection.chosen else \"\"\n"
            "        winner = group[0]\n"
            "        authoritative.append(winner)\n",
        )],
        "test": "test_inbox_astra_pr170.F3AuthorityPersisted.test_acu07_excluded_obs_r_active_through_build_inbox",
    },
    {
        "name": "bypass_document_cache",
        "edits": [(
            RUNTIME / "round_view.py",
            "def _read_tracker(path):\n"
            "    \"\"\"Load a tracker document once per build — reuse inbox_ingest document cache.\"\"\"\n"
            "    try:\n"
            "        from . import inbox_ingest as ingest\n"
            "    except ImportError:\n"
            "        from inbox_ingest import cached_document as _cached  # type: ignore\n"
            "        ingest = None\n"
            "    else:\n"
            "        _cached = ingest.cached_document\n"
            "    cached = _cached(path)\n"
            "    if isinstance(cached, tuple):\n"
            "        return None\n"
            "    if cached is not None:\n"
            "        return cached if _is_tracker_document(cached) else None\n"
            "    # Populate the shared cache via ingest's single-read path when available.\n"
            "    if ingest is not None:\n"
            "        data, err = ingest._read_json(Path(path))\n"
            "        if err or not isinstance(data, dict):\n"
            "            return None\n"
            "        return data if _is_tracker_document(data) else None\n"
            "    try:\n"
            "        data = json.loads(Path(path).read_text(encoding=\"utf-8\"))\n"
            "    except (OSError, ValueError):\n"
            "        return None\n"
            "    if not _is_tracker_document(data):\n"
            "        return None\n"
            "    return data\n",
            "def _read_tracker(path):\n"
            "    \"\"\"MUTATION: re-open every tracker JSON from disk (F4 past bug).\"\"\"\n"
            "    try:\n"
            "        data = json.loads(Path(path).read_text(encoding=\"utf-8\"))\n"
            "    except (OSError, ValueError):\n"
            "        return None\n"
            "    if not _is_tracker_document(data):\n"
            "        return None\n"
            "    return data\n",
        )],
        "test": "test_inbox_astra_pr170.F4SingleTrackerOpen.test_build_issues_opens_each_tracker_json_once",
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
    },
]


def main() -> int:
    failures = []
    for case in CASES:
        originals = {path: path.read_text(encoding="utf-8") for path, _, _ in case["edits"]}
        print(f"== mutation {case['name']} ==")
        try:
            for path, old, new in case["edits"]:
                mutate_file(path, old, new)
            code, out = run_tests(case["test"])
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
    if failures:
        print("MUTATION_CHECK_FAILED", failures)
        return 1
    print("MUTATION_CHECK_OK", len(CASES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
