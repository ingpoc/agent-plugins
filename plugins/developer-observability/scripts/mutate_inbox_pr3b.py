#!/usr/bin/env python3
"""Structural mutation checks for Inbox ranking PR 3b.

Harness: clean baseline must pass; one mutation; mutant branch text present;
named unittest fails with AssertionError on public output; restore + purge pyc.
Also replays the sibling suite against archived old tip ``f8e769e3``
(needs_recheck sort tier before score) and expects assertion failures only.
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
REPO = PLUGIN.parents[1]
RUNTIME = PLUGIN / "runtime" / "backend"
TESTS = PLUGIN / "tests"
OLD_TIP = "f8e769e34e928b9eefc33a937b08f6eca9fdc857"
SUITE = "test_inbox_ranking_pr3b"


def run_tests(pattern: str) -> tuple[int, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", pattern, "-v"],
        cwd=str(TESTS),
        env={
            **{k: v for k, v in os.environ.items()},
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
        "name": "restore_needs_recheck_sort_tier",
        "edits": [(
            RUNTIME / "inbox_ranking.py",
            "    ranked = [rank_issue(issue, now, cadence) for issue in issues]\n\n"
            "    def key(row: RankedIssue):\n"
            "        support = row.latest_support_at.timestamp() if row.latest_support_at else 0.0\n"
            "        return (\n"
            "            -row.score,\n"
            "            0 if row.needs_recheck else 1,\n"
            "            0 if row.confirmed_current_critical else 1,\n"
            "            -support,\n"
            "            f\"{row.issue.identity.project}:{row.issue.identity.key}\",\n"
            "        )\n"
            "    return sorted(ranked, key=key)\n",
            "    ranked = [rank_issue(issue, now, cadence) for issue in issues]\n\n"
            "    # MUTATION: restore needs_recheck as a sort tier ahead of score.\n"
            "    def key(row: RankedIssue):\n"
            "        support = row.latest_support_at.timestamp() if row.latest_support_at else 0.0\n"
            "        return (\n"
            "            0 if row.confirmed_current_critical else 1,\n"
            "            0 if row.needs_recheck else 1,\n"
            "            -row.score,\n"
            "            -support,\n"
            "            f\"{row.issue.identity.project}:{row.issue.identity.key}\",\n"
            "        )\n"
            "    return sorted(ranked, key=key)\n",
        )],
        "test": (
            "test_inbox_ranking_pr3b.LiveShapedFirstGlance"
            ".test_live_shaped_hero_is_actionable_critical"
        ),
        "proof": "MUTATION: restore needs_recheck as a sort tier",
    },
]


def main() -> int:
    failures = []
    print(f"== old-tip replay {OLD_TIP[:12]} ==")
    ranking_path = RUNTIME / "inbox_ranking.py"
    tip_blob = ranking_path.read_text(encoding="utf-8")
    old_blob = subprocess.run(
        ["git", "-C", str(REPO), "show",
         f"{OLD_TIP}:plugins/developer-observability/runtime/backend/inbox_ranking.py"],
        check=True, capture_output=True, text=True,
    ).stdout
    if "0 if row.needs_recheck else 1" not in old_blob:
        print("FAIL: old tip ranking missing needs_recheck sort tier")
        return 1
    # Keep tip ranking_version so snapshot contract still validates; only the
    # pre-score needs_recheck tier from f8e769e3 must drive assertion failures.
    if 'RANKING_VERSION = "inbox-priority-v1"' in old_blob:
        old_blob = old_blob.replace(
            'RANKING_VERSION = "inbox-priority-v1"',
            'RANKING_VERSION = "inbox-priority-v2"',
            1,
        )
    try:
        ranking_path.write_text(old_blob, encoding="utf-8")
        purge_pyc_for({ranking_path})
        code, out = run_tests(SUITE)
        fail_lines = [ln for ln in out.splitlines() if ln.startswith("FAIL:")]
        err_lines = [ln for ln in out.splitlines() if ln.startswith("ERROR:")]
        summary = next(
            (ln for ln in out.splitlines() if ln.startswith("FAILED") or ln == "OK"),
            "",
        )
        print(summary or out[-800:])
        if code == 0 or not fail_lines or err_lines:
            print(out[-2500:])
            failures.append("old-tip-replay")
            print("FAIL: old-tip replay did not yield assertion failures only")
        else:
            print(f"ok: old tip → {len(fail_lines)} FAIL / {len(err_lines)} ERROR")
            for ln in fail_lines[:10]:
                print(" ", ln[:220])
    finally:
        ranking_path.write_text(tip_blob, encoding="utf-8")
        purge_pyc_for({ranking_path})

    for case in CASES:
        originals = {path: path.read_text(encoding="utf-8") for path, _, _ in case["edits"]}
        print(f"== mutation {case['name']} ==")
        base_code, base_out = run_tests(case["test"])
        if base_code != 0:
            print(base_out[-1500:])
            failures.append(case["name"] + ":baseline")
            print(f"FAIL: baseline for {case['name']} did not pass")
            continue
        try:
            for path, old, new in case["edits"]:
                mutate_file(path, old, new)
            proof = case.get("proof") or "MUTATION:"
            mutated_blob = "\n".join(
                path.read_text(encoding="utf-8") for path, _, _ in case["edits"]
            )
            if proof not in mutated_blob:
                failures.append(case["name"] + ":no-proof")
                print(f"FAIL: mutation {case['name']} proof marker missing: {proof!r}")
                continue
            code, out = run_tests(case["test"])
            real_fail = code != 0 and (
                "AssertionError" in out or "FAIL:" in out
            ) and "ModuleNotFoundError" not in out and "ImportError: Failed to import" not in out
            if not real_fail:
                print(out[-2500:])
                failures.append(case["name"])
                print(
                    f"FAIL: mutation {case['name']} did not break "
                    f"{case['test']} with an assertion"
                )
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
    print("MUTATION_CHECK_OK", len(CASES), "+ old-tip replay")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
