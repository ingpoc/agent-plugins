"""Real Git fixture for canonical bare stores, linked status and exact approvals."""
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import hygiene as hy
import release_agent_computer_use as release


class BareLocalOnlyTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="hygiene-bare-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.repo = root / "repos" / "agent-plugins"
        self.repo.mkdir(parents=True)
        self.archive = root / "archive"
        self.archive.mkdir()
        self.linked = root / "linked with spaces"
        self.git(self.repo, "init", "-q", "-b", "main")
        self.git(self.repo, "config", "user.name", "Fixture")
        self.git(self.repo, "config", "user.email", "fixture@example.test")
        (self.repo / "base").write_text("initial\n")
        self.git(self.repo, "add", "base")
        self.git(self.repo, "commit", "-qm", "initial")
        main = self.git(self.repo, "rev-parse", "HEAD")
        self.git(self.repo, "update-ref", "refs/remotes/origin/main", main)
        self.git(self.repo, "worktree", "add", "-qb", "retained", str(self.linked))
        (self.linked / "base").write_text("local\n")
        self.git(self.linked, "commit", "-qam", "local")
        self.head = self.git(self.linked, "rev-parse", "HEAD")
        # Match canonical shared .git with its isolated worktree config.
        self.git(self.repo, "config", "extensions.worktreeConfig", "true")
        self.git(self.repo, "config", "--worktree", "core.bare", "true")
        self.git(self.linked, "config", "--worktree", "core.bare", "false")
        self.assertEqual(self.git(self.repo, "rev-parse", "--is-bare-repository"), "true")
        self.assertEqual(self.git(self.linked, "rev-parse", "--is-bare-repository"), "false")
        self.assertIsNone(hy.git(self.repo, "status", "--porcelain"))
        bundle = self.archive / "retained.bundle"
        self.git(self.linked, "bundle", "create", str(bundle), "--all")
        self.git(self.linked, "bundle", "verify", str(bundle))
        self.entry = {"repo": str(self.repo), "heads": {"retained": self.head},
                      "bundle": str(bundle), "bundle_sha256": hy.sha256_file(bundle),
                      "owner_approved": True, "approved_at": "fixture", "reason": "fixture"}
        self.manifest = {"paths": {"checkout_root": str(self.repo.parent), "archive": str(self.archive)},
                         "scan": {"roots": [str(self.repo.parent)], "depth": 3},
                         "exceptions": {"checkouts": [], "local_only": [self.entry]}}

    @staticmethod
    def git(repo, *args):
        return subprocess.check_output(["git", "-C", str(repo), *args],
                                       text=True, stderr=subprocess.STDOUT).strip()

    def row(self):
        r = hy.Report()
        hy.check_local_only_work(self.manifest, r)
        return next(item for item in r.rows if item["check"] == "local-only-work")

    def test_bare_approved_head_warns_not_stale(self):
        row = self.row()
        self.assertEqual(row["status"], "WARN", row)
        self.assertTrue(any("retained:" in x and "bundle verified" in x for x in row["items"]), row)
        self.assertFalse(any("stale" in x for x in row["items"]), row)

    def test_linked_dirty_rename_and_untracked_are_notes_only(self):
        self.git(self.linked, "mv", "base", "renamed")
        (self.linked / "untracked\nname").write_text("untracked")
        row = self.row()
        self.assertEqual(row["status"], "WARN", row)
        self.assertTrue(any("2 dirty file(s)" in x for x in row["items"]), row)

    def test_unapproved_new_branch_in_bare_store_fails_and_gate_blocks(self):
        self.git(self.linked, "switch", "-qc", "unmerged")
        (self.linked / "more").write_text("new")
        self.git(self.linked, "add", "more")
        self.git(self.linked, "commit", "-qm", "new")
        row = self.row()
        self.assertEqual(row["status"], "FAIL", row)
        self.assertTrue(any(":unmerged:" in x for x in row["failure_items"]), row)
        found = release.hygiene_failures([row], root=self.linked)
        self.assertEqual(len(found), 1, found)
        self.assertIn(":unmerged:", found[0])

    def test_truly_remote_preserved_old_approval_is_note_not_failure(self):
        self.git(self.linked, "update-ref", "refs/remotes/origin/retained", self.head)
        row = self.row()
        self.assertEqual(row["status"], "WARN", row)
        stale = next(x for x in row["items"] if x.endswith("approved local-only record is stale"))
        other = "/another/repo:branch: exact branch/head is not approved"
        mixed = {"check": "local-only-work", "status": "FAIL", "items": [stale, other],
                 "failure_items": [other]}
        self.assertEqual(release.hygiene_failures([mixed], root=self.linked), [])
        del mixed["failure_items"]  # old installed report compatibility
        mixed["items"].extend([f"{self.repo}: 1 dirty file(s) remain in place",
                               f"{self.repo}: 2 dirty file(s) remain in place; bundle covers committed refs only"])
        self.assertEqual(release.hygiene_failures([mixed], root=self.linked), [])

    def test_unknown_refs_dont_claim_old_approval_stale(self):
        orig = hy.git
        def failed(repo, *args, **kwargs):
            if args and args[0] == "for-each-ref":
                return None
            return orig(repo, *args, **kwargs)
        with mock.patch.object(hy, "git", side_effect=failed):
            row = self.row()
        self.assertEqual(row["status"], "UNKNOWN", row)
        self.assertFalse(any("stale" in x for x in row["items"]), row)


if __name__ == "__main__":
    unittest.main()
