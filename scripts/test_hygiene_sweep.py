#!/usr/bin/env python3
"""Fixture tests for `hygiene sweep`.

One temporary repo carries every class the command has to tell apart:
merged (ancestor and patch-equivalent), superseded, unmerged (owner prefix and
none), dirty, open pull request, misplaced, recent (file mtime and commit),
protected, and an extra clone under `<checkout>/.wt`. The canonical checkout
and the default branch stay. A repo named in `exceptions.checkouts` or
`exceptions.local_only` is protected. `--only` and `--exclude` limit the rows.
`hygiene.py selftest` calls `fixture_failures`.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
import sys

sys.path.insert(0, str(HERE))
import hygiene as hy  # noqa: E402
import hygiene_sweep as hs  # noqa: E402

OLD_DAYS = 30


def _run(cmd: list[str], cwd: Path, when: str | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_EDITOR"] = "true"
    env["GIT_MERGE_AUTOEDIT"] = "no"
    if when is not None:
        env["GIT_AUTHOR_DATE"] = when
        env["GIT_COMMITTER_DATE"] = when
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise AssertionError(f"{' '.join(cmd)} -> {proc.returncode}\n{proc.stderr}")
    return proc


def _git(repo: Path, *args: str, when: str | None = None) -> subprocess.CompletedProcess:
    return _run(["git", "-C", str(repo), *args], repo, when)


def _init(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _run(["git", "init", "-q", "-b", "main"], repo)
    _git(repo, "config", "user.email", "t@t")
    _git(repo, "config", "user.name", "t")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "core.filemode", "false")


def _commit(repo: Path, message: str, when: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message, when=when)


def _utime_tree(path: Path, stamp: float) -> None:
    for dirpath, dirnames, filenames in os.walk(path):
        if ".git" in dirnames:
            dirnames.remove(".git")
        os.utime(dirpath, (stamp, stamp))
        for name in filenames:
            os.utime(Path(dirpath) / name, (stamp, stamp))


def _row(rows: list[dict], name: str) -> dict:
    hits = [row for row in rows if Path(row["path"]).name == name or row["path"] == name]
    if len(hits) != 1:
        shown = [(row["kind"], row["path"], row["class"], row["action"]) for row in rows]
        raise AssertionError(f"{name}: {len(hits)} rows in {shown}")
    return hits[0]


def _ref(repo: Path, branch: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", str(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"],
        capture_output=True, check=False,
    )
    return proc.returncode == 0


def fixture_failures() -> list[str]:
    """Build the fixture, dry-run, apply, then apply with --include-unmerged."""
    fails: list[str] = []

    def expect(name: str, cond: bool, detail: str = "") -> None:
        if not cond:
            fails.append(f"{name}: {detail}" if detail else name)

    for exercise in (_exercise, _exercise_only_apply):
        try:
            exercise(expect)
        except Exception as exc:  # noqa: BLE001 - one fixture failure should name itself
            fails.append(f"{exercise.__name__} raised {type(exc).__name__}: {exc}")
    return fails


def _exercise(expect) -> None:
    now = time.time()
    old = now - OLD_DAYS * 86400
    old_s = str(int(old))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        checkout = root / "checkouts"
        repo = checkout / "demo"
        wt_root = root / "worktrees"
        archive = root / "archive"
        trash = root / "Trash"
        record = root / "state" / "sweep-last.json"
        outside = root / "private-tmp" / "misplaced"
        messy = root / "private-tmp" / "messy"
        protected = wt_root / "demo" / "protected"
        _init(repo)
        (repo / "a.txt").write_text("base\n")
        _commit(repo, "init", old_s)

        def branch_commit(name: str, filename: str, text: str, message: str) -> None:
            _git(repo, "switch", "-c", name)
            (repo / filename).write_text(text)
            _commit(repo, message, old_s)
            _git(repo, "switch", "main")

        def ff(name: str) -> None:
            _git(repo, "merge", "--ff-only", name)

        branch_commit("old-merged", "a.txt", "merged\n", "merged")
        ff("old-merged")
        branch_commit("old-super", "only.txt", "branch-version\n", "super")
        (repo / "only.txt").write_text("main-version\n")
        _commit(repo, "main moves only.txt", old_s)
        branch_commit("cherry-eq", "cherry.txt", "cherry\n", "cherry")
        _git(repo, "cherry-pick", "cherry-eq", when=old_s)
        branch_commit("cursor/still-open", "brand.txt", "unique\n", "unmerged")
        branch_commit("pr-head", "pr.txt", "pr\n", "pr")
        branch_commit("stray-topic", "stray.txt", "stray\n", "stray")
        branch_commit("dirty-merged", "a.txt", "dirty-base\n", "dirty")
        ff("dirty-merged")
        branch_commit("misplaced-clean", "mis.txt", "mis\n", "misplaced")
        branch_commit("mess-topic", "mess.txt", "mess\n", "mess")
        branch_commit("protected-old", "a.txt", "protected-base\n", "protected")
        ff("protected-old")
        branch_commit("recent-file", "a.txt", "recent-file\n", "recent file")
        ff("recent-file")
        branch_commit("kept-name", "kept.txt", "kept\n", "kept")
        ff("kept-name")

        trees = {
            "merged": "old-merged",
            "superseded": "old-super",
            "unmerged": "cursor/still-open",
            "dirty": "dirty-merged",
            "open-pr": "pr-head",
            "stray": "stray-topic",
            "recent": "recent-file",
        }
        for folder, branch in trees.items():
            _git(repo, "worktree", "add", "-q", str(wt_root / "demo" / folder), branch)
        _git(repo, "worktree", "add", "-q", str(outside), "misplaced-clean")
        _git(repo, "worktree", "add", "-q", str(messy), "mess-topic")
        _git(repo, "worktree", "add", "-q", str(protected), "protected-old")
        dirty_tree = wt_root / "demo" / "dirty"
        (dirty_tree / "a.txt").write_text("dirty-base\nDIRTY_MARKER\n")
        (dirty_tree / "scratch.bin").write_text("scratch")
        (messy / "mess.txt").write_text("mess\nSTILL_DIRTY\n")

        for folder in trees:
            _utime_tree(wt_root / "demo" / folder, old)
        _utime_tree(outside, old)
        _utime_tree(messy, old)
        _utime_tree(protected, old)
        recent_file = wt_root / "demo" / "recent" / "a.txt"
        os.utime(recent_file, (now, now))

        _git(repo, "switch", "-c", "recent-commit")
        (repo / "a.txt").write_text("recent-commit\n")
        _commit(repo, "recent commit", str(int(now)))
        _git(repo, "switch", "main")
        _git(repo, "merge", "--ff-only", "recent-commit")

        extra = checkout / ".wt" / "demo-copy"
        _init(extra)
        (extra / "a.txt").write_text("copy\n")
        _commit(extra, "copy", old_s)
        _utime_tree(extra, old)

        site = root / "code" / "agent-plugins-site"
        _init(site)
        (site / "site.txt").write_text("site\n")
        _commit(site, "site", old_s)
        _utime_tree(site, old)
        named = root / "external" / "kept-checkout"
        _init(named)
        (named / "kept.txt").write_text("named\n")
        _commit(named, "named", old_s)
        _utime_tree(named, old)
        stray_clone = root / "code" / "stray-clone"
        _init(stray_clone)
        (stray_clone / "a.txt").write_text("stray-clone\n")
        _commit(stray_clone, "stray-clone", old_s)
        _utime_tree(stray_clone, old)

        manifest = {
            "paths": {
                "checkout_root": str(checkout),
                "worktree_root": str(wt_root),
                "archive": str(archive),
            },
            "scan": {
                "roots": [str(checkout), str(wt_root), str(root / "code"), str(root / "external")],
                "depth": 4,
            },
            "exceptions": {
                "worktrees": [],
                "worktree_roots": [],
                "checkouts": [str(named)],
                "local_only": [{"repo": str(site)}],
            },
            "protected": {"paths": [str(protected)], "branches": ["kept-name"]},
        }
        calls: list[str] = []

        def remote_delete(clone: Path, branch: str) -> None:
            calls.append(branch)
            if branch == "old-super":
                bundles = list((archive / "git-bundles").rglob("demo-old-super-*.bundle"))
                verified = bool(bundles) and all(
                    subprocess.run(
                        ["git", "-C", str(repo), "bundle", "verify", str(bundle)],
                        capture_output=True,
                    ).returncode == 0
                    for bundle in bundles
                )
                expect("superseded bundle verifies before remote delete", verified,
                       str([bundle.name for bundle in bundles]))
            return None

        def query(_clone: Path) -> set[str]:
            return {"pr-head"}

        common = dict(
            older_than="7d", now=now, trash_dir=trash, open_pr_query=query,
            remote_delete=remote_delete,
        )
        dry = hs.sweep(manifest, record_path=record, **common)
        again = hs.sweep(manifest, **common)
        public = lambda rows: [tuple(row[key] for key in hs.PUBLIC_FIELDS) for row in rows]  # noqa: E731
        expect("dry run is idempotent", public(dry.rows) == public(again.rows))
        expect("dry run leaves the trash empty", not trash.exists())
        expect("canonical checkout is not a row",
               all(Path(row["path"]) != repo.resolve() for row in dry.rows))
        expect("default branch is not a row", all(row["path"] != "main" for row in dry.rows))

        def check(name: str, class_: str, action: str, kind: str | None = None) -> dict:
            row = _row(dry.rows, name)
            expect(f"{name} class", row["class"] == class_, row["class"])
            expect(f"{name} action", row["action"] == action, row["action"])
            if kind:
                expect(f"{name} kind", row["kind"] == kind, row["kind"])
            return row

        check("merged", "merged", "would-delete", "worktree")
        check("superseded", "superseded", "would-delete", "worktree")
        check("cherry-eq", "merged", "would-delete", "branch")
        unmerged = check("unmerged", "unmerged", "keep-unmerged", "worktree")
        expect("unmerged owner", unmerged["owner"] == "cursor", unmerged["owner"])
        check("dirty", "merged", "would-delete", "worktree")
        check("open-pr", "unmerged", "keep-open-pr", "worktree")
        stray = check("stray", "unmerged", "keep-unmerged", "worktree")
        expect("stray has no owner", stray["owner"] == "", repr(stray["owner"]))
        check("misplaced", "misplaced", "would-delete", "worktree")
        check("messy", "misplaced", "keep-dirty", "worktree")
        check("recent", "recent", "keep-recent", "worktree")
        check("recent-commit", "recent", "keep-recent", "branch")
        check("protected", "protected", "keep-protected", "worktree")
        check("kept-name", "protected", "keep-protected", "branch")
        check("demo-copy", "merged", "would-delete", "clone")
        check("agent-plugins-site", "protected", "keep-protected", "clone")
        check("kept-checkout", "protected", "keep-protected", "clone")
        check("stray-clone", "merged", "would-delete", "clone")
        only_merged = hs.sweep(manifest, only=[str(wt_root / "demo" / "merged")], **common)
        expect("only limits the dry run to that path",
               [Path(row["path"]).name for row in only_merged.rows] == ["merged"],
               str([row["path"] for row in only_merged.rows]))
        expect("only a deletable row exits 0", only_merged.exit_code == 0, str(only_merged.exit_code))
        only_branch = hs.sweep(manifest, only=["cherry-eq"], **common)
        expect("only matches a branch name", [row["path"] for row in only_branch.rows] == ["cherry-eq"],
               str(only_branch.rows))
        ref_only = hs.sweep(manifest, only=["refs/heads/cherry-eq"], **common)
        expect("only matches refs/heads", [row["path"] for row in ref_only.rows] == ["cherry-eq"])
        folder_only = hs.sweep(manifest, only=["superseded"], **common)
        expect("only matches a worktree directory name",
               [Path(row["path"]).name for row in folder_only.rows] == ["superseded"],
               str([row["path"] for row in folder_only.rows]))
        excluded = hs.sweep(
            manifest, exclude=[str(wt_root / "demo" / "merged"), "cherry-eq"], **common,
        )
        expect("exclude drops the path and the branch",
               all(Path(row["path"]).name != "merged" and row["path"] != "cherry-eq" for row in excluded.rows))
        expect("exclude keeps a sibling",
               any(Path(row["path"]).name == "superseded" for row in excluded.rows))
        both = hs.sweep(manifest, only=["cherry-eq", "old-super"], exclude=["old-super"], **common)
        expect("exclude wins when both match", [row["path"] for row in both.rows] == ["cherry-eq"],
               str([row["path"] for row in both.rows]))
        expect("dry-run exit asks Guru", dry.exit_code == 3, str(dry.exit_code))
        expect("dry-run lists the cursor owner", dry.owners == ["cursor"], str(dry.owners))
        expect("dry-run names the ownerless branch",
               any("stray-topic" in line for line in dry.guru), str(dry.guru))
        sample = hs.format_row(_row(dry.rows, "merged"))
        expect("sample row has six fields", len(sample.split("\t")) == 6, sample)
        expect("sample row names the class and action",
               "\tmerged\t" in sample and sample.endswith("\twould-delete"), sample)
        saved = json.loads(record.read_text())
        expect("sweep-last records the dry run",
               saved["exit"] == 3 and saved["apply"] is False and saved["rows"])

        applied = hs.sweep(manifest, apply=True, record_path=record, **common)
        expect("apply exit still needs Guru", applied.exit_code == 3, str(applied.exit_code))
        for folder in ("merged", "superseded", "dirty"):
            expect(f"apply removed {folder}", not (wt_root / "demo" / folder).exists())
        expect("apply removed the misplaced worktree", not outside.exists())
        expect("apply kept the dirty misplaced worktree", messy.exists() and _ref(repo, "mess-topic"))
        expect("apply removed the extra clone", not extra.exists())
        expect("apply removed the unnamed extra clone", not stray_clone.exists())
        expect("apply kept the local-only repo", site.is_dir() and (site / "site.txt").exists())
        expect("apply kept the named checkout", named.is_dir() and (named / "kept.txt").exists())
        expect("apply kept the canonical checkout", repo.is_dir() and (repo / "a.txt").exists())
        for folder in ("unmerged", "open-pr", "stray", "recent", "protected"):
            expect(f"apply kept {folder}", (wt_root / "demo" / folder).exists() or folder == "protected" and protected.exists())
        expect("apply kept protected", protected.exists())
        expect("apply deleted the merged branch", not _ref(repo, "old-merged"))
        expect("apply deleted the cherry branch", not _ref(repo, "cherry-eq"))
        expect("apply kept the open PR branch", _ref(repo, "pr-head"))
        expect("apply kept the owner branch", _ref(repo, "cursor/still-open"))
        expect("apply kept main", _ref(repo, "main"))
        expect("remote delete ran for merged and superseded branches",
               {"old-merged", "cherry-eq", "dirty-merged", "old-super"} <= set(calls), str(calls))
        bundles = list((archive / "git-bundles").rglob("*.bundle"))
        expect("bundles exist", len(bundles) >= 4, str(len(bundles)))
        verified = all(
            subprocess.run(["git", "-C", str(repo), "bundle", "verify", str(bundle)],
                           capture_output=True).returncode == 0
            for bundle in bundles
        )
        expect("bundles verify", verified)
        patches = list((archive / "git-bundles").rglob("*.patch"))
        expect("dirty patch archived",
               len(patches) == 1 and "DIRTY_MARKER" in patches[0].read_text(),
               str([p.name for p in patches]))
        tars = list((archive / "git-bundles").rglob("*-untracked.tar"))
        names: list[str] = []
        if len(tars) == 1:
            with tarfile.open(tars[0]) as tar:
                names = tar.getnames()
        expect("untracked tar archived", names == ["scratch.bin"] or "scratch.bin" in names, str(names))
        expect("trash holds moved directories", trash.is_dir() and any(trash.iterdir()))
        expect("apply rows say deleted",
               all(row["action"] == "deleted" for row in applied.rows if row["class"] in ("merged", "superseded") or Path(row["path"]).name == "misplaced"))

        included = hs.sweep(manifest, apply=True, include_unmerged=True, record_path=record, **common)
        expect("include-unmerged exits clean", included.exit_code == 0, str(included.exit_code))
        expect("include removed the owner worktree", not (wt_root / "demo" / "unmerged").exists())
        expect("include removed the stray worktree", not (wt_root / "demo" / "stray").exists())
        expect("include removed the dirty misplaced worktree", not messy.exists() and not _ref(repo, "mess-topic"))
        expect("include kept the open PR", (wt_root / "demo" / "open-pr").exists() and _ref(repo, "pr-head"))
        expect("include kept recent and protected",
               (wt_root / "demo" / "recent").exists() and protected.exists()
               and _ref(repo, "recent-commit") and _ref(repo, "kept-name"))
        expect("include kept the canonical checkout", repo.is_dir())
        expect("include kept the local-only repo", site.is_dir())
        expect("include kept the named checkout", named.is_dir())
        after = hs.sweep(manifest, **common)
        final = hs.sweep(manifest, apply=True, include_unmerged=True, **common)
        expect("second apply is a no-op",
               final.exit_code == 0 and public(final.rows) == public(after.rows),
               f"exit {final.exit_code} after={public(after.rows)} final={public(final.rows)}")
        expect("second apply deletes nothing new",
               (wt_root / "demo" / "open-pr").exists() and repo.is_dir())


def _exercise_only_apply(expect) -> None:
    """`--only` retires one worktree. `--exclude` leaves its neighbor in place."""
    now = time.time()
    old = now - OLD_DAYS * 86400
    old_s = str(int(old))
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        repo = root / "checkouts" / "demo"
        keep = root / "worktrees" / "demo" / "keep"
        drop = root / "worktrees" / "demo" / "drop"
        _init(repo)
        (repo / "a.txt").write_text("base\n")
        _commit(repo, "init", old_s)

        def merged(branch: str, text: str) -> None:
            _git(repo, "switch", "-c", branch)
            (repo / "a.txt").write_text(text)
            _commit(repo, branch, old_s)
            _git(repo, "switch", "main")
            _git(repo, "merge", "--ff-only", branch)

        merged("old-keep", "keep\n")
        merged("old-drop", "drop\n")
        _git(repo, "worktree", "add", "-q", str(keep), "old-keep")
        _git(repo, "worktree", "add", "-q", str(drop), "old-drop")
        _utime_tree(keep, old)
        _utime_tree(drop, old)
        manifest = {
            "paths": {
                "checkout_root": str(root / "checkouts"),
                "worktree_root": str(root / "worktrees"),
                "archive": str(root / "archive"),
            },
            "scan": {"roots": [str(root / "checkouts")], "depth": 4},
            "protected": {},
        }
        calls: list[str] = []
        common = dict(
            older_than="7d", now=now, trash_dir=root / "Trash",
            open_pr_query=lambda _clone: set(),
            remote_delete=lambda _clone, branch: calls.append(branch) or None,
        )
        applied = hs.sweep(manifest, apply=True, only=[str(drop)], **common)
        expect("only apply exits clean", applied.exit_code == 0, str(applied.exit_code))
        expect("only apply removed the selected worktree", not drop.exists())
        expect("only apply kept the neighbor", keep.exists() and _ref(repo, "old-keep"))
        expect("only apply deleted the selected branch", not _ref(repo, "old-drop"))
        expect("only apply remote-deleted just that branch", calls == ["old-drop"], str(calls))
        skipped = hs.sweep(manifest, apply=True, exclude=[str(keep)], **common)
        expect("exclude apply kept the excluded worktree", keep.exists() and _ref(repo, "old-keep"))
        expect("exclude apply deleted nothing", skipped.exit_code == 0 and keep.exists())


class SweepTest(unittest.TestCase):
    def test_fixture_cases(self) -> None:
        self.assertEqual(fixture_failures(), [])

    def test_selftest_entrypoint_runs_the_fixture(self) -> None:
        manifest = {
            "paths": {"checkout_root": "/tmp/hygiene-sweep-selftest"},
            "render": {"begin_marker": "<!--B-->", "end_marker": "<!--E-->"},
        }
        with mock.patch.object(hy, "load_manifest", return_value=manifest):
            code = hy.selftest()
        self.assertEqual(code, 0)

    def test_duration_parser(self) -> None:
        self.assertEqual(hs.parse_older_than("7d"), 7 * 86400)
        self.assertEqual(hs.parse_older_than("7"), 7 * 86400)
        self.assertEqual(hs.parse_older_than("2h"), 7200)
        self.assertEqual(hs.parse_older_than("30m"), 1800)
        with self.assertRaises(hs.SweepError):
            hs.parse_older_than("week")

    def test_forge_slug_and_pr_json(self) -> None:
        self.assertEqual(hs.forge_slug("https://github.com/ingpoc/agent-plugins.git"),
                         ("github", "ingpoc/agent-plugins"))
        self.assertEqual(hs.forge_slug("git@github.com:ingpoc/agent-plugins.git"),
                         ("github", "ingpoc/agent-plugins"))
        self.assertEqual(
            hs.forge_slug("https://cursor.com/codebase/gurusharan/agent-plugins"),
            ("origin", "gurusharan/agent-plugins"),
        )
        self.assertIsNone(hs.forge_slug("https://example.test/demo.git"))
        parsed = hs._branches_from_json('[{"headRef":"cursor/sweep"},{"headRefName":"refs/heads/codex/x"}]')
        self.assertEqual(parsed, {"cursor/sweep", "codex/x"})
        self.assertIsNone(hs._branches_from_json("not-json"))

    def test_unknown_pull_requests_block_deletion(self) -> None:
        now = time.time()
        old = str(int(now - OLD_DAYS * 86400))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "checkouts" / "demo"
            tree = root / "worktrees" / "demo" / "merged"
            _init(repo)
            (repo / "a.txt").write_text("base\n")
            _commit(repo, "init", old)
            _git(repo, "switch", "-c", "old-merged")
            (repo / "a.txt").write_text("merged\n")
            _commit(repo, "merged", old)
            _git(repo, "switch", "main")
            _git(repo, "merge", "--ff-only", "old-merged")
            _git(repo, "worktree", "add", "-q", str(tree), "old-merged")
            _utime_tree(tree, now - OLD_DAYS * 86400)
            _git(repo, "remote", "add", "origin", "https://github.com/example/demo.git")
            manifest = {
                "paths": {
                    "checkout_root": str(root / "checkouts"),
                    "worktree_root": str(root / "worktrees"),
                    "archive": str(root / "archive"),
                },
                "scan": {"roots": [str(root / "checkouts")], "depth": 4},
                "protected": {},
            }
            result = hs.sweep(
                manifest, older_than="7d", now=now, trash_dir=root / "Trash",
                open_pr_query=lambda _clone: None, remote_delete=lambda *_a: None,
            )
            self.assertEqual(result.exit_code, 3)
            row = _row(result.rows, "merged")
            self.assertEqual(row["action"], "keep-pr-unknown")
            self.assertTrue(tree.is_dir())
            self.assertTrue(_ref(repo, "old-merged"))

    def test_owner_unmerged_exits_2_and_stays(self) -> None:
        now = time.time()
        old = str(int(now - OLD_DAYS * 86400))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "checkouts" / "demo"
            tree = root / "worktrees" / "demo" / "held"
            _init(repo)
            (repo / "a.txt").write_text("base\n")
            _commit(repo, "init", old)
            _git(repo, "switch", "-c", "cursor/held")
            (repo / "note.txt").write_text("keep\n")
            _commit(repo, "held", old)
            _git(repo, "switch", "main")
            _git(repo, "worktree", "add", "-q", str(tree), "cursor/held")
            _utime_tree(tree, now - OLD_DAYS * 86400)
            manifest = {
                "paths": {
                    "checkout_root": str(root / "checkouts"),
                    "worktree_root": str(root / "worktrees"),
                    "archive": str(root / "archive"),
                },
                "scan": {"roots": [str(root / "checkouts")], "depth": 4},
                "protected": {},
            }
            result = hs.sweep(
                manifest, older_than="7d", apply=True, now=now, trash_dir=root / "Trash",
                open_pr_query=lambda _clone: set(), record_path=root / "sweep-last.json",
            )
            self.assertEqual(result.exit_code, 2)
            self.assertEqual(result.owners, ["cursor"])
            row = _row(result.rows, "held")
            self.assertEqual(row["action"], "keep-unmerged")
            self.assertEqual(row["owner"], "cursor")
            self.assertTrue(tree.is_dir())
            self.assertTrue(_ref(repo, "cursor/held"))
            saved = json.loads((root / "sweep-last.json").read_text())
            self.assertEqual(saved["owners"], ["cursor"])
            self.assertEqual(saved["exit"], 2)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / "home"
            checkout = home / "checkouts"
            checkout.mkdir(parents=True)
            manifest = {
                "paths": {
                    "checkout_root": str(checkout),
                    "worktree_root": str(home / "worktrees"),
                    "archive": str(home / "archive"),
                },
                "scan": {"roots": [str(checkout)], "depth": 2},
            }
            with mock.patch.dict(os.environ, {"HOME": str(home)}), \
                    mock.patch.object(hy, "load_manifest", return_value=manifest), \
                    mock.patch.object(hy, "start_map", return_value=None):
                buf = io.StringIO()
                with mock.patch("sys.stdout", buf):
                    code = hy.main(["sweep", "--json", "--older-than", "7d"])
                self.assertEqual(code, 0, buf.getvalue())
                self.assertEqual(json.loads(buf.getvalue()), [])
                saved = json.loads((home / ".agents" / "hygiene" / "sweep-last.json").read_text())
                self.assertEqual(saved["exit"], 0)
                self.assertEqual(saved["older_than"], "7d")
                self.assertFalse(saved["apply"])
                self.assertEqual(saved["only"], [])
                self.assertEqual(saved["exclude"], [])
                with mock.patch("sys.stdout", io.StringIO()):
                    filtered = hy.main([
                        "sweep", "--json", "--only", "no-such", "--exclude", "other",
                        "--only", "second",
                    ])
                self.assertEqual(filtered, 0)
                saved = json.loads((home / ".agents" / "hygiene" / "sweep-last.json").read_text())
                self.assertEqual(saved["only"], ["no-such", "second"])
                self.assertEqual(saved["exclude"], ["other"])
                err = io.StringIO()
                with mock.patch("sys.stderr", err):
                    bad = hy.main(["sweep", "--older-than", "week"])
                self.assertEqual(bad, 1)
                self.assertIn("bad --older-than", err.getvalue())


if __name__ == "__main__":
    unittest.main()
