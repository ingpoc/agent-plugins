#!/usr/bin/env python3
"""PR 3c mutation gates: compact hero drop + collector last-write-wins."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
RUNTIME = PLUGIN / "runtime" / "backend"
TESTS = PLUGIN / "tests"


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
    return proc.returncode, (proc.stdout or "") + (proc.stderr or "")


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
        for pyc in cache.glob(f"{path.stem}.*.pyc"):
            try:
                pyc.unlink()
            except OSError:
                pass


CASES = [
    {
        "name": "compact_drop_hero_on_pressure",
        "edits": [(
            RUNTIME / "inbox_public.py",
            "    # Reserve envelope + hero first. Trim only rows. Never null the hero and\n"
            "    # never promote rank-2 into the hero slot to buy bytes (Astra #176 P1).\n"
            "    envelope = pack([], start < len(list_ranked), start, hero_obj=hero, band_value=band)\n"
            "    if wire_bytes(envelope) > COMPACT_BUDGET:\n"
            "        raise ValueError(\n"
            "            \"compact_overflow: inbox compact hero+envelope exceeds budget\"\n"
            "        )\n",
            "    # MUTATION: drop hero under budget pressure (pre-3c behavior)\n"
            "    envelope = pack([], start < len(list_ranked), start, hero_obj=None, band_value=\"Low\")\n"
            "    hero = None\n"
            "    band = \"Low\"\n",
        )],
        "test": (
            "test_inbox_pr3c_invariants.Inv6TypedOverflowErrors"
            ".test_property_long_unicode_projects_typed_error_not_success"
        ),
        "proof": "MUTATION: drop hero under budget pressure",
    },
    {
        "name": "collector_last_write_wins",
        "edits": [(
            RUNTIME / "inbox_reconcile.py",
            "    for issue in sorted(issues, key=_identity_key):\n"
            "        if issue.identity.family == \"collector\":\n"
            "            key = issue.identity.key\n"
            "            prior = collectors.get(key)\n"
            "            collectors[key] = issue if prior is None else _merge_pair(prior, issue)\n"
            "        else:\n"
            "            trackers.append(issue)\n",
            "    # MUTATION: last-write-wins duplicate collectors\n"
            "    for issue in issues:\n"
            "        if issue.identity.family == \"collector\":\n"
            "            collectors[issue.identity.key] = issue\n"
            "        else:\n"
            "            trackers.append(issue)\n",
        )],
        "test": (
            "test_inbox_pr3c_invariants.InvCollectorDuplicatePermutation"
            ".test_duplicate_collector_key_order_invariant"
        ),
        "proof": "MUTATION: last-write-wins duplicate collectors",
    },
]


def main() -> int:
    failures = []
    for case in CASES:
        originals = {path: path.read_text(encoding="utf-8") for path, _, _ in case["edits"]}
        print(f"== mutation {case['name']} ==")
        base_code, base_out = run_tests(case["test"])
        if base_code != 0:
            print(base_out[-1500:])
            failures.append(case["name"] + ":baseline")
            continue
        try:
            for path, old, new in case["edits"]:
                mutate_file(path, old, new)
            if case["proof"] not in "\n".join(
                path.read_text(encoding="utf-8") for path, _, _ in case["edits"]
            ):
                failures.append(case["name"] + ":no-proof")
                continue
            code, out = run_tests(case["test"])
            real_fail = code != 0 and ("AssertionError" in out or "FAIL:" in out)
            if not real_fail:
                print(out[-2500:])
                failures.append(case["name"])
                print(f"FAIL: mutation {case['name']} survived")
            else:
                print(f"ok: mutation broke the test (exit {code})")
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
