#!/usr/bin/env python3
"""Structural mutation + full-parent fail-before for Inbox ranking (PR 3b/3c).

Clean baseline must pass. Each mutant must break a named public-behavior test
with AssertionError. Fail-before checks out the FULL parent tip in a worktree
(not a swapped ranker with a rewritten version) and counts assertion failures
only — KeyError/ImportError is not proof.
"""
from __future__ import annotations

import os
import shutil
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


def run_tests(pattern: str, *, cwd: Path | None = None, runtime: Path | None = None) -> tuple[int, str]:
    tests = (cwd / "tests") if cwd else TESTS
    runtime_root = (cwd / "runtime") if cwd else (PLUGIN / "runtime")
    proc = subprocess.run(
        [sys.executable, "-m", "unittest", pattern, "-v"],
        cwd=str(tests),
        env={
            **{k: v for k, v in os.environ.items()},
            "PYTHONPATH": f"{runtime_root}:{tests}",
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
    {
        "name": "reverse_exact_score_recheck_preference",
        "edits": [(
            RUNTIME / "inbox_ranking.py",
            "            -row.score,\n"
            "            0 if row.needs_recheck else 1,\n"
            "            0 if row.confirmed_current_critical else 1,\n",
            "            -row.score,\n"
            "            # MUTATION: reverse exact-score recheck preference\n"
            "            0 if (not row.needs_recheck) else 1,\n"
            "            0 if row.confirmed_current_critical else 1,\n",
        )],
        "test": "test_inbox_ranking_pr3b.PropertyScorePrimaryRanking.test_exact_score_tie_prefers_needs_recheck",
        "proof": "MUTATION: reverse exact-score recheck preference",
    },
    {
        "name": "select_rank_two_as_hero",
        "edits": [(
            RUNTIME / "inbox_public.py",
            "    # Hero is always rank-1; list pages the remainder so hero is never repeated.\n"
            "    hero_row = ranked[0] if ranked else None\n"
            "    list_ranked = ranked[1:] if ranked else []\n",
            "    # MUTATION: select rank two as hero\n"
            "    hero_row = ranked[1] if len(ranked) > 1 else (ranked[0] if ranked else None)\n"
            "    list_ranked = [r for r in ranked if r is not hero_row]\n",
        )],
        "test": (
            "test_inbox_ranking_pr3b.PropertyScorePrimaryRanking"
            ".test_pagination_cursors_preserve_global_score_order"
        ),
        "proof": "MUTATION: select rank two as hero",
    },
    {
        "name": "pagination_skips_one_row",
        "edits": [(
            RUNTIME / "inbox_public.py",
            "    returned = len(rows)\n"
            "    more = (start + returned) < len(list_ranked)\n"
            "    next_offset = start + returned\n",
            "    returned = len(rows)\n"
            "    more = (start + returned) < len(list_ranked)\n"
            "    # MUTATION: full pagination advances one extra row\n"
            "    next_offset = start + returned + 1\n",
        )],
        "test": (
            "test_inbox_ranking_pr3b.PropertyScorePrimaryRanking"
            ".test_pagination_cursors_preserve_global_score_order"
        ),
        "proof": "MUTATION: full pagination advances one extra row",
    },
    {
        "name": "reverse_compact_candidate_order",
        "edits": [(
            RUNTIME / "inbox_public.py",
            "    limit = max(1, min(int(limit or 8), 20))\n"
            "    window = list_ranked[start:]\n",
            "    limit = max(1, min(int(limit or 8), 20))\n"
            "    # MUTATION: reverse compact candidate order\n"
            "    window = list(reversed(list_ranked[start:]))\n",
        )],
        "test": (
            "test_inbox_ranking_pr3b.PropertyScorePrimaryRanking"
            ".test_seeded_live_shaped_invariants_across_permutations"
        ),
        "proof": "MUTATION: reverse compact candidate order",
    },
]


def _count_assertion_failures(out: str) -> tuple[list[str], list[str]]:
    fails = [ln for ln in out.splitlines() if ln.startswith("FAIL:")]
    errors = [ln for ln in out.splitlines() if ln.startswith("ERROR:")]
    return fails, errors


def fail_before_full_parent() -> list[str]:
    """Checkout FULL parent commit; overlay tip ranking tests; count assertions."""
    failures: list[str] = []
    print(f"== full-parent fail-before {OLD_TIP[:12]} ==")
    tip_test = TESTS / "test_inbox_ranking_pr3b.py"
    if not tip_test.is_file():
        return ["fail-before:missing-tip-test"]
    with tempfile.TemporaryDirectory(prefix="inbox-pr3b-failbefore-") as td:
        wt = Path(td) / "wt"
        proc = subprocess.run(
            ["git", "-C", str(REPO), "worktree", "add", "--detach", str(wt), OLD_TIP],
            capture_output=True, text=True,
        )
        if proc.returncode != 0:
            print(proc.stderr or proc.stdout)
            return ["fail-before:worktree"]
        try:
            dest = wt / "plugins" / "developer-observability" / "tests" / "test_inbox_ranking_pr3b.py"
            dest.write_text(tip_test.read_text(encoding="utf-8"), encoding="utf-8")
            # Helpers the tip test imports must exist on the parent tip.
            for name in ("inbox_prod_helpers.py",):
                src = TESTS / name
                if src.is_file():
                    shutil.copy2(src, dest.parent / name)
            code, out = run_tests(SUITE, cwd=wt / "plugins" / "developer-observability")
            fails, errors = _count_assertion_failures(out)
            summary = next(
                (ln for ln in out.splitlines() if ln.startswith("FAILED") or ln == "OK"),
                "",
            )
            print(summary or out[-800:])
            print(
                f"fail-before counts: assertion_FAIL_reports={len(fails)} "
                f"ERROR={len(errors)} exit={code}"
            )
            for ln in fails:
                print("  FAIL", ln[:220])
            for ln in errors:
                print("  ERROR", ln[:220])
            # Tip tests on f8e769e3: exactly these 4 assertion-failing methods
            # (seeded contributes 5 FAIL reports). ERROR KeyError:7 on seeded
            # cleanup is not fail-before proof. (Old bc1fdd64 tests on the same
            # tip: 3 assertion methods + KeyError ranking_version on pagination.)
            methods = {ln.split("(")[0].replace("FAIL: ", "").strip() for ln in fails}
            expected = {
                "test_live_shaped_hero_is_actionable_critical",
                "test_filtered_hero_is_max_score_in_scope",
                "test_pagination_cursors_preserve_global_score_order",
                "test_seeded_live_shaped_invariants_across_permutations",
            }
            if methods != expected:
                print(out[-3000:])
                failures.append("fail-before:assertion-methods-mismatch")
                print(
                    f"FAIL: expected exactly {sorted(expected)}, got {sorted(methods)}"
                )
            else:
                print(
                    f"ok: fail-before assertion methods={sorted(methods)} "
                    f"(reports={len(fails)}; ERROR not counted)"
                )
            if code == 0:
                failures.append("fail-before:suite-passed")
        finally:
            subprocess.run(
                ["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)],
                capture_output=True, text=True,
            )
    return failures


def main() -> int:
    failures: list[str] = []
    failures.extend(fail_before_full_parent())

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
                    f"FAIL: mutation {case['name']} SURVIVED "
                    f"{case['test']} (no assertion failure)"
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
    print("MUTATION_CHECK_OK", len(CASES), "+ full-parent fail-before")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
