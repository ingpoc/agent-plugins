#!/usr/bin/env python3
"""Fixture coverage for text audit, ablation, never-opened, pre-push shape, and config."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
SKILL = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import ablation  # noqa: E402
import config  # noqa: E402
import never_opened  # noqa: E402
import prepush_parity  # noqa: E402
import refine  # noqa: E402
import skill_shape  # noqa: E402
import text_audit  # noqa: E402

TEMPLATE = (SKILL / "references" / "principles-template.md").read_text(encoding="utf-8")
SPECIFIC = (
    "Keep the widget lease on one window.\n"
    "A missed locator is a retry, not a new driver.\n"
    "Report the trace id with the failure.\n"
)


def write_skill(root: Path, specific: str = SPECIFIC, big: bool = False) -> Path:
    skill = root / "skills" / "widget"
    (skill / "references").mkdir(parents=True)
    (skill / "scripts").mkdir()
    (skill / "principles.md").write_text(TEMPLATE + specific, encoding="utf-8")
    (skill / "SKILL.md").write_text(
        "---\nname: widget\ndescription: Use when exercising skill-refine on a foreign skill repo.\n---\n\n"
        "# Widget\n\n"
        "Editing this skill? Read [principles.md](principles.md) first so edits pass it.\n\n"
        "| When | Load |\n| --- | --- |\n"
        "| Operating the widget | [used.md](references/used.md) |\n",
        encoding="utf-8",
    )
    (skill / "references" / "used.md").write_text("Open the widget from the lease.\n", encoding="utf-8")
    (skill / "references" / "unused.md").write_text("This file is planted unread.\n", encoding="utf-8")
    (skill / "references" / "judge.md").write_text(
        "Prefer the smaller text when the scores tie.\n", encoding="utf-8"
    )
    (skill / "references" / "enforce.md").write_text(
        "A table must have at most 5 data rows.\n", encoding="utf-8"
    )
    (skill / "references" / "restated.md").write_text(
        "Call `save_record` before returning.\n", encoding="utf-8"
    )
    (skill / "scripts" / "widget.py").write_text("def save_record():\n    return None\n", encoding="utf-8")
    if big:
        (skill / "references" / "big.md").write_text("x" * 21000 + "\n", encoding="utf-8")
    return skill


def snapshot(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


class RefineFixtureTests(unittest.TestCase):
    def test_missing_config_uses_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = write_skill(Path(directory))
            cfg = config.load_config(skill)
        self.assertIsNone(cfg["source"])
        for key, value in config.DEFAULTS.items():
            self.assertEqual(cfg[key], value)

    def test_partial_config_keeps_other_defaults(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / ".git").mkdir()
            (root / ".skill-refine.toml").write_text("prune_margin = 3\n", encoding="utf-8")
            skill = write_skill(root)
            cfg = config.load_config(skill)
        self.assertEqual(cfg["prune_margin"], 3)
        self.assertEqual(cfg["principles_specific_min"], 3)
        self.assertEqual(cfg["ablation_size_gate_bytes"], 20480)

    def test_text_audit_classes(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = write_skill(Path(directory))
            rows = text_audit.audit(skill)["rows"]
        by_class = {row["class"] for row in rows}
        self.assertEqual(by_class, {"restates-code", "enforceable", "judgement"})
        actions = {row["class"]: row["action"] for row in rows}
        self.assertEqual(actions["restates-code"], "delete")
        self.assertEqual(actions["enforceable"], "test/lint then delete")
        self.assertEqual(actions["judgement"], "keep")
        self.assertTrue(text_audit.table(rows).startswith("| claim | class | action |"))

    def test_small_skill_skips_ablation_and_large_skill_runs_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            small = write_skill(root / "small")
            large = write_skill(root / "large", big=True)
            cfg = config.load_config(small)
            skipped = ablation.run(small, cfg)
            ran = ablation.run(large, cfg)
            decided = ablation.run(
                large, cfg, scores={"A": [9, 9, 9], "B": [9, 9, 9], "C": [9, 9, 9]}
            )
            kept_b = ablation.run(
                large, cfg, scores={"A": [9, 9, 9], "B": [11, 11, 11], "C": [9, 9, 9]}
            )
        self.assertFalse(skipped["ran"])
        self.assertIn("skip ablation", skipped["reason"])
        self.assertIn(str(skipped["agent_bytes"]), skipped["reason"])
        self.assertTrue(ran["ran"])
        self.assertEqual(ran["reps"], 3)
        self.assertIsNone(ran["decision"])
        self.assertEqual(set(ran["sets"]), {"A", "B", "C"})
        self.assertGreater(ran["sets"]["A"]["bytes"], ran["sets"]["C"]["bytes"])
        self.assertEqual(decided["decision"], "C")
        self.assertEqual(kept_b["decision"], "B")

    def test_frequent_skill_runs_ablation_under_the_size_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            skill = write_skill(Path(directory))
            cfg = config.load_config(skill)
            cfg["frequently_loaded"] = True
            result = ablation.run(skill, cfg)
        self.assertLessEqual(result["agent_bytes"], result["gate_bytes"])
        self.assertTrue(result["ran"])

    def test_never_opened_lists_the_planted_unused_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            skill = write_skill(root)
            trace = root / "traces" / "spans.jsonl"
            trace.parent.mkdir()
            trace.write_text(
                json.dumps({"attributes": {"file.path": "references/used.md"}}) + "\n",
                encoding="utf-8",
            )
            report = never_opened.candidates(skill, trace)
        self.assertIn("references/unused.md", report["candidates"])
        self.assertNotIn("references/used.md", report["candidates"])
        self.assertEqual(never_opened.candidates(skill, None)["candidates"], [])

    def test_shape_blocks_a_principles_line_count_violation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ok = write_skill(root / "ok")
            bad = write_skill(root / "bad", specific=SPECIFIC + "Extra editor line.\n" * 4)
            self.assertEqual(skill_shape.check_skill(ok), [])
            errors = skill_shape.check_skill(bad)
            self.assertTrue(any("7 skill-specific lines" in error for error in errors))
            code = prepush_parity.shape_and_tests(root / "bad", ["skills/widget/principles.md"])
            self.assertEqual(code, 1)

    def test_prepush_skill_tests_do_not_inherit_hook_git_repository(self):
        local_vars = subprocess.check_output(
            ["git", "rev-parse", "--local-env-vars"], text=True
        ).splitlines()
        fixture_env = {key: value for key, value in os.environ.items() if key not in local_vars}
        fixture_env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
        with tempfile.TemporaryDirectory(prefix="prepush-git-fixture-") as directory:
            root = Path(directory).resolve()
            parent = root / "parent"
            parent.mkdir()
            child = root / "child"
            child.mkdir()

            def git(*args):
                return subprocess.check_output(
                    ["git", "-C", str(parent), *args], env=fixture_env, text=True
                ).strip()

            git("init", "-q")
            git("config", "user.name", "Parent Sentinel")
            git("config", "user.email", "parent@example.invalid")
            git("remote", "add", "github", "https://example.invalid/parent")
            before = (parent / ".git" / "config").read_bytes()
            skill = write_skill(root)
            (skill / "scripts" / "test_fixture.py").write_text(
                "import os, subprocess\n"
                "from pathlib import Path\n"
                f"child = Path({str(child)!r})\n"
                "def git(*args):\n"
                "    return subprocess.check_output(['git', '-C', str(child), *args], text=True).strip()\n"
                "git('init', '-q')\n"
                "git('config', 'user.name', 'Child Fixture')\n"
                "git('config', 'user.email', 'child@example.invalid')\n"
                "git('remote', 'add', 'github', 'https://example.invalid/child')\n"
                "assert Path(git('rev-parse', '--show-toplevel')).resolve() == child\n"
                "assert (child / '.git' / 'config').is_file()\n"
                f"assert not set({local_vars!r}).intersection(os.environ)\n"
                "assert os.environ['PREPUSH_FIXTURE_SENTINEL'] == 'keep'\n"
                "assert os.environ['DEVOBS_SKIP_LAUNCHCTL'] == '1'\n",
                encoding="utf-8",
            )
            hook_env = dict(fixture_env, GIT_DIR=str(parent / ".git"),
                            GIT_WORK_TREE=str(parent), GIT_INDEX_FILE=str(parent / ".git" / "index"),
                            PREPUSH_FIXTURE_SENTINEL="keep")
            # Keep the actual strict checker and child subprocess. Only the
            # touched-skill selection is substituted to point at disposable files.
            with mock.patch.dict(os.environ, hook_env, clear=True), mock.patch.object(
                prepush_parity, "touched_skills", return_value=[skill]
            ):
                code = prepush_parity.shape_and_tests(prepush_parity.repo_root(), [])
                self.assertEqual(os.environ["GIT_DIR"], str(parent / ".git"))
            self.assertEqual(code, 0)
            self.assertTrue((child / ".git" / "config").is_file())
            self.assertEqual((parent / ".git" / "config").read_bytes(), before)

    def test_foreign_repo_refine_does_not_edit_the_skill(self):
        with tempfile.TemporaryDirectory(prefix="other-skill-repo-") as directory:
            root = Path(directory)
            self.assertNotIn("agent-plugins", root.parts)
            skill = write_skill(root)
            trace = root / "trace.jsonl"
            trace.write_text(json.dumps({"path": "references/used.md"}) + "\n", encoding="utf-8")
            before = snapshot(root)
            report = refine.run(skill, traces=trace)
            after = snapshot(root)
        self.assertEqual(before, after)
        self.assertIsNone(report["config"]["source"])
        self.assertEqual(report["config"]["principles_specific_min"], 3)
        self.assertFalse(report["ablation"]["ran"])
        self.assertIn("references/unused.md", report["never_opened"]["candidates"])
        self.assertTrue(any(row["class"] == "restates-code" for row in report["text_audit"]["rows"]))
        self.assertEqual(report["shape"], [])


if __name__ == "__main__":
    unittest.main()
