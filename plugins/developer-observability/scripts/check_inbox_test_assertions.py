#!/usr/bin/env python3
"""Lint: fail tests that compute expected/got/actual values without asserting them.

Catches the #176 weak pattern (test_inbox_ranking_pr3b.py:209-224) where expected
and actual ID lists were built then discarded (`_ = expected`) so pagination
mutants survived.
"""
from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]  # repo root
TESTS = ROOT / "plugins" / "developer-observability" / "tests"

WATCH = frozenset({"expected", "got", "actual", "want", "have"})


class _Visitor(ast.NodeVisitor):
    def __init__(self) -> None:
        self.assigned: dict[str, int] = {}
        self.asserted: set[str] = set()
        self.discarded: dict[str, int] = {}

    def visit_Assign(self, node: ast.Assign) -> None:
        for target in node.targets:
            self._note_target(target, node.lineno)
        self.generic_visit(node)

    def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
        if node.target is not None:
            self._note_target(node.target, node.lineno)
        self.generic_visit(node)

    def _note_target(self, target: ast.AST, lineno: int) -> None:
        if isinstance(target, ast.Name) and target.id in WATCH:
            self.assigned.setdefault(target.id, lineno)
        if isinstance(target, ast.Tuple):
            for elt in target.elts:
                self._note_target(elt, lineno)

    def visit_Assert(self, node: ast.Assert) -> None:
        self._loads(node.test)
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        name = ""
        if isinstance(node.func, ast.Attribute):
            name = node.func.attr
        elif isinstance(node.func, ast.Name):
            name = node.func.id
        if name.startswith("assert"):
            for arg in node.args:
                self._loads(arg)
            for kw in node.keywords:
                self._loads(kw.value)
        # `_ = expected` discard
        self.generic_visit(node)

    def visit_Expr(self, node: ast.Expr) -> None:
        # `_ = expected`
        if isinstance(node.value, ast.Name) and node.value.id in WATCH:
            self.discarded.setdefault(node.value.id, node.lineno)
        self.generic_visit(node)

    def _loads(self, node: ast.AST) -> None:
        for child in ast.walk(node):
            if isinstance(child, ast.Name) and child.id in WATCH:
                self.asserted.add(child.id)


def check_file(path: Path) -> list[str]:
    errors: list[str] = []
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except SyntaxError as exc:
        return [f"{path}: syntax error: {exc}"]
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        for item in node.body:
            if not isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not item.name.startswith("test_"):
                continue
            vis = _Visitor()
            vis.visit(item)
            # Also catch `_ = expected` inside the function.
            for child in ast.walk(item):
                if (
                    isinstance(child, ast.Assign)
                    and len(child.targets) == 1
                    and isinstance(child.targets[0], ast.Name)
                    and child.targets[0].id == "_"
                    and isinstance(child.value, ast.Name)
                    and child.value.id in WATCH
                ):
                    errors.append(
                        f"{path}:{child.lineno}: discards {child.value.id!r} without asserting "
                        f"it (in {node.name}.{item.name})"
                    )
            unused = set(vis.assigned) - vis.asserted
            for name in sorted(unused):
                # Allow if only used as assert message context via load — already in asserted.
                errors.append(
                    f"{path}:{vis.assigned[name]}: computes {name!r} without asserting "
                    f"it (in {node.name}.{item.name})"
                )
    return errors


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    paths = [Path(a) for a in args] if args else sorted(TESTS.glob("test_inbox*.py"))
    errors: list[str] = []
    for path in paths:
        if path.is_file():
            errors.extend(check_file(path))
    if errors:
        print("check_inbox_test_assertions FAILED")
        for err in errors:
            print(err)
        return 1
    print(f"check_inbox_test_assertions ok ({len(paths)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
