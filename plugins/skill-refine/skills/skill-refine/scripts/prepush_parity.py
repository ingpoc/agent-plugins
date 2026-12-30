#!/usr/bin/env python3
"""Pre-push parity: skill_shape --strict, then tests of touched skills, then scripts/prepush.py.

A shape failure stops the hook before skill tests and before the rest of the gate.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

CHECKER = Path(__file__).resolve().parent / "skill_shape.py"


def repo_root() -> Path:
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "scripts" / "check.py").is_file() and (parent / "plugins").is_dir():
            return parent
    raise SystemExit("skill-refine: collection root not found")


def skill_for(repo: Path, rel: str) -> Path | None:
    current = repo / rel
    if not current.is_dir():
        current = current.parent
    while True:
        if (current / "SKILL.md").is_file() and (current / "principles.md").is_file():
            return current
        if current == repo or current.parent == current:
            return None
        current = current.parent


def touched_skills(repo: Path, files: list[str]) -> list[Path]:
    found: dict[Path, None] = {}
    for rel in files:
        skill = skill_for(repo, rel)
        if skill is not None:
            found.setdefault(skill, None)
    return list(found)


def shape_and_tests(repo: Path, files: list[str]) -> int:
    skills = touched_skills(repo, files)
    if not skills:
        print("pre-push skill-refine: no touched skill", file=sys.stderr)
        return 0
    proc = subprocess.run(
        [sys.executable, str(CHECKER), "--strict", *map(str, skills)],
        cwd=repo,
        check=False,
    )
    if proc.returncode:
        print("pre-push FAIL skill_shape --strict", file=sys.stderr)
        return proc.returncode or 1
    test_env = None
    for skill in skills:
        scripts = skill / "scripts"
        tests = sorted(scripts.glob("test_*.py")) if scripts.is_dir() else []
        if not tests:
            print(f"pre-push skill-refine: {skill.name} has no script tests", file=sys.stderr)
            continue
        if test_env is None:
            # Git's hook environment identifies the pushed repo, not a test's
            # disposable repo. Use the same isolation as the collection check.
            sys.path.insert(0, str(repo / "scripts"))
            import check  # noqa: PLC0415

            if Path(check.__file__).resolve() != (repo / "scripts" / "check.py").resolve():
                raise RuntimeError("pre-push: collection check module mismatch")
            test_env = check.test_environment()
        print(f"pre-push skill-refine: test {skill.name} ({len(tests)} files)", file=sys.stderr)
        for test in tests:
            ran = subprocess.run([sys.executable, str(test)], cwd=skill, env=test_env, check=False)
            if ran.returncode:
                print(f"pre-push FAIL tests {skill.name}", file=sys.stderr)
                return ran.returncode or 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--files", nargs="*", help="Changed paths relative to the repo, instead of pre-push stdin.")
    parser.add_argument("--shape-only", action="store_true", help="Stop after shape and skill tests.")
    args = parser.parse_args(argv)
    repo = repo_root()
    stdin_text = None
    if args.files is not None:
        files = list(args.files)
    else:
        import io

        stdin_text = sys.stdin.read()
        sys.path.insert(0, str(repo / "scripts"))
        import prepush  # noqa: PLC0415
        from placement import gate  # noqa: PLC0415

        ranges = prepush.pushed_ranges(stdin_text)
        if not ranges:
            return 0
        if gate(repo):
            return 1
        files = prepush.changed_files(ranges)
    code = shape_and_tests(repo, files)
    if code or args.shape_only:
        return code
    sys.path.insert(0, str(repo / "scripts"))
    import prepush  # noqa: PLC0415

    if args.files is not None:
        return prepush.main(["--files", *files])
    import io

    old = sys.stdin
    sys.stdin = io.StringIO(stdin_text or "")
    try:
        return prepush.main([])
    finally:
        sys.stdin = old


if __name__ == "__main__":
    raise SystemExit(main())
