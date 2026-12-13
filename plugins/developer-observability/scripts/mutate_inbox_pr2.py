#!/usr/bin/env python3
"""Real production-source mutation checks for Inbox rebuild PR 2.

Each case patches a production file, runs the named unittest through the
production entry point, expects FAILURE, then restores the file.

Usage (from repo root or plugin root):
  python3 plugins/developer-observability/scripts/mutate_inbox_pr2.py
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
RUNTIME = PLUGIN / "runtime" / "backend"
TESTS = PLUGIN / "tests"


def run_tests(pattern: str) -> tuple[int, str]:
    """`pattern` is like `test_inbox_rebuild_pr2.OwnersListIndexing.test_...`."""
    env_python = sys.executable
    proc = subprocess.run(
        [env_python, "-m", "unittest", pattern, "-v"],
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
        "name": "drop_owners_list_indexing",
        "edits": [(
            RUNTIME / "inbox_authority.py",
            "                # Real Mini config indexes per-project owners (e.g. owner:samantha).\n                for owner in value.get(\"owners\") or []:\n                    if isinstance(owner, str) and owner.strip():\n                        mapping[owner.strip()] = canon\n                        mapping[owner.strip().lower()] = canon\n                        if owner.startswith(\"owner:\") and len(owner) > 6:\n                            tail = owner[6:].strip()\n                            if tail:\n                                mapping[tail] = canon\n                                mapping[tail.lower()] = canon\n",
            "                # MUTATION: owners list ignored\n",
        )],
        "test": "test_inbox_rebuild_pr2.OwnersListIndexing.test_config_owners_map_through_real_ingest",
    },
    {
        "name": "admit_generated_timestamps_as_freshness",
        "edits": [(
            RUNTIME / "inbox_ranking.py",
            "def freshness_F(\n    latest_support_at: datetime | None,\n    now: datetime,\n    cadence: CadencePolicy,\n) -> tuple[float, str]:\n    \"\"\"Only dated EvidenceEvent.observed_at supplies freshness — never generated time.\"\"\"\n    if latest_support_at is None:\n        return F_UNKNOWN, \"unknown\"\n",
            "def freshness_F(\n    latest_support_at: datetime | None,\n    now: datetime,\n    cadence: CadencePolicy,\n) -> tuple[float, str]:\n    \"\"\"MUTATION: treat missing support as current (generated-time fallacy).\"\"\"\n    if latest_support_at is None:\n        return F_CURRENT, \"current\"\n",
        )],
        "test": "test_inbox_rebuild_pr2.GeneratedTimeNotFreshness.test_generated_at_does_not_supply_freshness",
    },
    {
        "name": "join_bare_ids",
        "edits": [(
            RUNTIME / "inbox_ingest.py",
            "def jobs_for_issue(\n"
            "    inventory: Inventory,\n"
            "    *,\n"
            "    tracker_path: Path,\n"
            "    issue_id: str,\n"
            "    project: ProjectId | None = None,\n"
            ") -> list[dict]:\n"
            "    \"\"\"Exact hash join + finding_ids membership. Never bare-ID across trackers.\"\"\"\n"
            "    path_hash = authority.tracker_path_hash(tracker_path)\n"
            "    rows = list(inventory.jobs_by_hash.get(path_hash) or ())\n"
            "    rows.extend(inventory.trail_events_by_hash.get(path_hash) or ())\n"
            "    matched = []\n"
            "    for row in rows:\n"
            "        ids = row.get(\"finding_ids\") if isinstance(row.get(\"finding_ids\"), list) else []\n"
            "        extra = row.get(\"ids\") if isinstance(row.get(\"ids\"), list) else []\n"
            "        if issue_id not in {str(x) for x in (*ids, *extra) if x}:\n"
            "            continue\n"
            "        job_dir = row.get(\"_job_dir\") or row.get(\"tracker_hash\")\n"
            "        if job_dir and str(job_dir) != path_hash:\n"
            "            continue\n"
            "        if project is not None and not authority.job_matches_tracker(\n"
            "            row, tracker_path=tracker_path, tracker_project=project, path_hash=path_hash,\n"
            "        ):\n"
            "            # Hash match with contradictory owners is rejected inside job_matches_tracker\n"
            "            if job_dir == path_hash:\n"
            "                continue\n"
            "        matched.append(row)\n"
            "    return matched\n",
            "def jobs_for_issue(\n"
            "    inventory: Inventory,\n"
            "    *,\n"
            "    tracker_path: Path,\n"
            "    issue_id: str,\n"
            "    project: ProjectId | None = None,\n"
            ") -> list[dict]:\n"
            "    \"\"\"MUTATION: bare-ID join across every on-disk events.jsonl (F2 past bug).\"\"\"\n"
            "    path_hash = authority.tracker_path_hash(tracker_path)\n"
            "    rows = []\n"
            "    root = Path(tracker_path).parents[1] if len(Path(tracker_path).parents) > 1 else Path(tracker_path).parent\n"
            "    for events_path in root.glob(\"*/events.jsonl\"):\n"
            "        try:\n"
            "            for line in events_path.read_text(encoding=\"utf-8\").splitlines():\n"
            "                if not line.strip():\n"
            "                    continue\n"
            "                import json as _json\n"
            "                row = _json.loads(line)\n"
            "                if isinstance(row, dict):\n"
            "                    rows.append({**row, \"_job_dir\": events_path.parent.name, \"tracker_hash\": events_path.parent.name})\n"
            "        except (OSError, ValueError):\n"
            "            pass\n"
            "    matched = []\n"
            "    for row in rows:\n"
            "        ids = row.get(\"finding_ids\") if isinstance(row.get(\"finding_ids\"), list) else []\n"
            "        extra = row.get(\"ids\") if isinstance(row.get(\"ids\"), list) else []\n"
            "        if issue_id not in {str(x) for x in (*ids, *extra) if x}:\n"
            "            continue\n"
            "        matched.append(row)\n"
            "    return matched\n",
        )],
        "test": "test_inbox_rebuild_pr1.OwnershipAndJobs.test_unrelated_hash_dir_does_not_join_by_bare_id",
    },
    {
        "name": "drop_run_id_dedupe",
        "edits": [
            (
                RUNTIME / "inbox_ingest.py",
                "            if run_raw.strip() in seen_run and outcome == Outcome.FAILED:\n                continue  # run_id dedupe at ingest boundary for mirrors\n            if outcome == Outcome.FAILED:\n                seen_run.add(run_raw.strip())\n",
                "            if False and run_raw.strip() in seen_run and outcome == Outcome.FAILED:\n                continue\n            if outcome == Outcome.FAILED:\n                seen_run.add(run_raw.strip())\n",
            ),
            (
                RUNTIME / "inbox_ranking.py",
                "        if isinstance(ev.run_id, Known):\n            ids.add(str(ev.run_id.value))\n        else:\n            incomplete = True\n",
                "        if isinstance(ev.run_id, Known):\n            ids.add(f\"{ev.run_id.value}:{ev.evidence_id}\")\n        else:\n            incomplete = True\n",
            ),
        ],
        "test": "test_inbox_rebuild_pr2.ReconcileInvariants.test_permutation_invariant_unions",
    },
    {
        "name": "remove_tracker_write_extraction",
        "edits": [(
            RUNTIME / "inbox_authority.py",
            "    for key in (\"last_written_at\", \"written_at\"):\n        at = parse_instant(tracking.get(key))\n        if at is not None:\n            return known(at, \"declared\")\n    return unknown(UnknownReason.ABSENT)\n",
            "    # MUTATION: treat workflow.updated_at / mtime as write chronology (past bug)\n"
            "    for key in (\"last_written_at\", \"written_at\", \"mtime\", \"updated_at\"):\n"
            "        at = parse_instant(tracking.get(key))\n"
            "        if at is not None:\n"
            "            return known(at, \"declared\")\n"
            "    wf = tracking.get(\"workflow\") if isinstance(tracking.get(\"workflow\"), dict) else {}\n"
            "    at = parse_instant(wf.get(\"updated_at\") or wf.get(\"mtime\"))\n"
            "    if at is not None:\n"
            "        return known(at, \"declared\")\n"
            "    return unknown(UnknownReason.ABSENT)\n",
        )],
        "test": "test_inbox_rebuild_pr1.RolloverAuthority.test_write_extraction_ignores_workflow_mtime",
    },
    {
        "name": "remove_filter_after_merge_invariance",
        "edits": [(
            RUNTIME / "unified_issues.py",
            "    inventory = load_inventory(paths, now=now)\n    reconciled = global_inventory(inventory)\n    scoped = reconciled.filter_project(project)\n",
            "    inventory = load_inventory(paths, now=now)\n    if project:\n        inventory.issues = [\n            i for i in inventory.issues\n            if str(i.identity.project) == str(project)\n        ]\n    reconciled = global_inventory(inventory)\n    scoped = reconciled.filter_project(project)\n",
        )],
        "test": "test_inbox_rebuild_pr2.ReconcileInvariants.test_filter_after_merge_identity_invariance",
    },
    {
        "name": "drop_ancestor_sync_root_relative",
        "edits": [(
            RUNTIME / "inbox_ingest.py",
            "def is_sync_cache_path(path: Path, state_root: Path) -> bool:\n    \"\"\"State-root-relative: first relative segment must be `sync`.\"\"\"\n    path = Path(path)\n    try:\n        rel = path.resolve().relative_to(Path(state_root).resolve())\n        return bool(rel.parts) and rel.parts[0].lower() == \"sync\"\n    except ValueError:\n        return False\n",
            "def is_sync_cache_path(path: Path, state_root: Path) -> bool:\n    \"\"\"MUTATION: substring sync anywhere (matches other-sync-app decoy).\"\"\"\n    return \"sync\" in str(path).lower()\n",
        )],
        "test": "test_inbox_rebuild_pr1.InventoryConservation.test_ancestor_named_sync_is_not_cache_but_root_sync_is",
    },
    {
        "name": "env_steals_explicit_config_path",
        "edits": [(
            RUNTIME / "inbox_authority.py",
            "    if config_path is not None:\n"
            "        path = Path(config_path).expanduser()\n"
            "    else:\n"
            "        raw = os.environ.get(\"OBSERVABILITY_CONFIG\")\n"
            "        path = Path(raw).expanduser() if raw else _DEFAULT_CONFIG\n",
            "    # MUTATION: OBSERVABILITY_CONFIG env steals explicit config_path (past bug)\n"
            "    raw = os.environ.get(\"OBSERVABILITY_CONFIG\")\n"
            "    path = Path(raw).expanduser() if raw else (Path(config_path).expanduser() if config_path else _DEFAULT_CONFIG)\n",
        )],
        "test": "test_inbox_rebuild_pr2.BuildIsolation.test_explicit_config_wins_over_stale_observability_config_env",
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
            purge_pyc_for(set(originals))
    if failures:
        print("MUTATION_CHECK_FAILED", failures)
        return 1
    print("MUTATION_CHECK_OK", len(CASES))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
