"""Record against a repository that has no commits yet."""
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PLUGIN = Path(__file__).resolve().parents[1]
BCL = PLUGIN / "bin/bcl"
MANAGE = PLUGIN / "skills/batched-change-list/scripts/manage_findings.py"
EXAMPLE = PLUGIN / "skills/batched-change-list/examples/findings.json"
SCRIPTS = PLUGIN / "skills/batched-change-list/scripts"
sys.path.insert(0, str(SCRIPTS))
import viewer_test_guard  # noqa: E402


def tearDownModule():
    viewer_test_guard.assert_no_viewers(viewer_test_guard.TEMP_ROOTS)


class RecordNoHeadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self.home = self.root / "home"
        self.home.mkdir()
        self.addCleanup(self._stop_viewers)
        self.env = {key: value for key, value in os.environ.items()
                    if key not in ("CURSOR_CONVERSATION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID",
                                   "CLAUDE_SESSION_ID", "GROK_SESSION_ID", "GROK_AGENT",
                                   "CODEX_INTERNAL_ORIGINATOR_OVERRIDE")}
        self.env.update({"BCL_STATE_DIR": str(self.state), "BCL_SYNC_NETWORK": "0",
                         "BCL_MAX_LOAD": "100000"})
        self.git("init", "-q")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "user.name", "Test")
        self.git("remote", "add", "github", "https://github.com/example/project.git")
        tracker = json.loads(EXAMPLE.read_text())
        tracker["tracking"] = {"pull_request": {"label": "PR #123",
                                                "url": "https://github.com/example/project/pull/123"}}
        for row in tracker["findings"]:
            if row["id"] == "ISSUE-02":
                row["status"] = "untested"
                row.pop("verification", None)
                row.pop("verification_refs", None)
        (self.home / "docs/triage").mkdir(parents=True)
        self.data = self.home / "docs/triage/pr-123-findings.json"
        self.data.write_text(json.dumps(tracker))
        self.page = self.data.with_suffix(".html")
        adopted = self.bcl("adopt", self.data)
        self.assertEqual(adopted.returncode, 0, adopted.stderr)
        self.live = Path(adopted.stdout.strip())
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def _stop_viewers(self):
        owned = viewer_test_guard.viewer_pids_under([self.root])
        viewer_test_guard.stop_viewers(self.root, owned)

    def git(self, *args, check=True):
        return subprocess.run(["git", "-C", str(self.home), *args],
                              capture_output=True, text=True, check=check)

    def bcl(self, stage, *args):
        data = args[0] if args and isinstance(args[0], Path) else self.data
        extra = args[1:] if args and isinstance(args[0], Path) else args
        return subprocess.run([sys.executable, str(BCL), "--data", str(data), stage, *map(str, extra)],
                              env=self.env, capture_output=True, text=True)

    def finding(self, path, identifier):
        document = json.loads(Path(path).read_text())
        return next(row for row in document["findings"] if row["id"] == identifier)

    def install_hook(self, name, body):
        hook = self.home / ".git/hooks" / name
        hook.write_text(body)
        hook.chmod(0o755)
        return hook

    def test_record_creates_the_root_snapshot_commit(self):
        recorded = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "no commits yet")
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        payload = json.loads(recorded.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(self.git("rev-parse", "--verify", "HEAD").returncode, 0)
        self.assertEqual(self.finding(self.live, "ISSUE-01")["status"], "blocked")
        self.assertEqual(self.finding(self.data, "ISSUE-01")["status"], "blocked")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())
        self.assertFalse(self.live.with_suffix(".unsnapshotted").exists())
        committed = self.git("show", "HEAD:docs/triage/pr-123-findings.json").stdout
        self.assertEqual(json.loads(committed)["findings"][0]["status"], "blocked")
        self.assertNotIn("record_generation", json.loads(committed)["findings"][0])
        self.assertNotIn("record_generation", self.finding(self.live, "ISSUE-01"))

    def test_failed_record_restores_snapshot_and_index_so_retry_works(self):
        before_snapshot = self.data.read_bytes()
        before_html = self.page.read_bytes() if self.page.is_file() else None
        self.install_hook("pre-commit", "#!/bin/sh\necho rejecting pre-commit >&2\nexit 1\n")
        failed = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "hook rejects")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertEqual(self.finding(self.live, "ISSUE-01")["status"], "untested")
        self.assertEqual(self.data.read_bytes(), before_snapshot)
        self.assertEqual(self.finding(self.data, "ISSUE-01")["status"], "untested")
        if before_html is None:
            self.assertFalse(self.page.exists())
        else:
            self.assertEqual(self.page.read_bytes(), before_html)
        self.assertEqual(self.git("diff", "--cached", "--name-only").stdout.strip(), "")
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)
        (self.home / ".git/hooks/pre-commit").unlink()
        retry = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "hook removed")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(self.finding(self.live, "ISSUE-01")["status"], "blocked")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def load_bcl(self):
        for name in ("live_state", "manage_findings", "tracker_lock", "render",
                     "workflow_definition", "check_introspect", "job_usage",
                     "events", "verify_driver", "verify_shots", "review_brief"):
            sys.modules.pop(name, None)
        loader = importlib.machinery.SourceFileLoader("bcl_record_nohead", str(BCL))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module

    def test_failed_record_keeps_a_batch_written_after_the_first_unlock(self):
        previous_env = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        self.addCleanup(lambda: [
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
            for key, value in previous_env.items()
        ])
        bcl = self.load_bcl()
        real_batch = bcl._manage_batch
        injected = {"done": False}

        def wrapped(live_path, report, base, operations, extra=()):
            result = real_batch(live_path, report, base, operations, extra)
            if (result.returncode == 0 and not injected["done"] and operations
                    and operations[0].get("id") == "ISSUE-01"):
                injected["done"] = True
                second = subprocess.run(
                    [sys.executable, str(MANAGE), "batch", str(live_path), "-",
                     "--render", str(self.page)],
                    input=json.dumps([{"action": "record-outcome", "id": "ISSUE-02",
                                       "outcome": "blocked", "note": "gap ISSUE-02"}]),
                    env=self.env, capture_output=True, text=True,
                )
                self.assertEqual(second.returncode, 0, second.stderr)
            return result

        self.install_hook("pre-commit", "#!/bin/sh\necho rejecting pre-commit >&2\nexit 1\n")
        bcl._manage_batch = wrapped
        argv = [str(BCL), "--data", str(self.data), "record", "ISSUE-01",
                "--outcome", "blocked", "--note", "gap race"]
        previous_argv = sys.argv
        sys.argv = argv
        try:
            try:
                code = bcl.main()
            except SystemExit as error:
                code = error.code if isinstance(error.code, int) else 1
        finally:
            sys.argv = previous_argv
            bcl._manage_batch = real_batch
        self.assertTrue(injected["done"])
        self.assertNotEqual(code, 0)
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked")
        self.assertEqual(self.finding(self.live, "ISSUE-02")["verification"], "gap ISSUE-02")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())
        (self.home / ".git/hooks/pre-commit").unlink()
        retry = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "retry after gap")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_failed_record_keeps_a_concurrent_tracker_write(self):
        self.install_hook(
            "pre-commit",
            "#!/bin/sh\n"
            f"{sys.executable} {MANAGE} batch {self.live} - --render {self.page} <<'JSON'\n"
            '[{"action":"record-outcome","id":"ISSUE-02","outcome":"blocked","note":"concurrent ISSUE-02"}]\n'
            "JSON\n"
            "exit 1\n",
        )
        failed = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "ISSUE-01")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked")
        self.assertEqual(self.finding(self.live, "ISSUE-02")["verification"], "concurrent ISSUE-02")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())
        (self.home / ".git/hooks/pre-commit").unlink()
        retry = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "retry after concurrent")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_unrelated_commit_during_failed_record_still_rolls_back(self):
        self.install_hook(
            "pre-commit",
            "#!/bin/sh\n"
            "echo side > side.txt\n"
            "git add side.txt\n"
            "git commit -q -m 'unrelated during record' --no-verify --only -- side.txt\n"
            "exit 1\n",
        )
        failed = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "hook commits elsewhere")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertEqual(self.finding(self.live, "ISSUE-01")["status"], "untested")
        self.assertEqual(self.finding(self.data, "ISSUE-01")["status"], "untested")
        self.assertTrue((self.home / "side.txt").is_file())
        self.assertEqual(self.git("log", "-1", "--pretty=%s").stdout.strip(), "unrelated during record")

    def test_landed_snapshot_commit_is_not_rolled_back(self):
        self.install_hook(
            "post-commit",
            "#!/bin/sh\n"
            f"{sys.executable} {MANAGE} batch {self.live} - --render {self.page} <<'JSON'\n"
            '[{"action":"record-outcome","id":"ISSUE-02","outcome":"blocked","note":"after commit ISSUE-02"}]\n'
            "JSON\n",
        )
        recorded = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "ISSUE-01")
        self.assertNotEqual(recorded.returncode, 0, recorded.stdout)
        self.assertEqual(self.git("rev-parse", "--verify", "HEAD").returncode, 0)
        committed = json.loads(self.git("show", "HEAD:docs/triage/pr-123-findings.json").stdout)
        self.assertEqual(next(row["status"] for row in committed["findings"] if row["id"] == "ISSUE-01"),
                         "blocked")
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked")
        self.assertEqual(self.finding(self.live, "ISSUE-01")["status"], "blocked")

    def _record_with_issue02_at(self, boundary):
        previous_env = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        self.addCleanup(lambda: [
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
            for key, value in previous_env.items()
        ])
        bcl = self.load_bcl()
        injected = {"done": False}

        def inject(live_path):
            if injected["done"]:
                return
            injected["done"] = True
            second = subprocess.run(
                [sys.executable, str(MANAGE), "batch", str(live_path), "-",
                 "--render", str(self.page)],
                input=json.dumps([{"action": "record-outcome", "id": "ISSUE-02",
                                   "outcome": "blocked", "note": f"{boundary} ISSUE-02"}]),
                env=self.env, capture_output=True, text=True,
            )
            self.assertEqual(second.returncode, 0, second.stderr)

        real_batch = bcl._manage_batch
        real_rollback = bcl._rollback_record

        def wrapped_batch(live_path, report, base, operations, extra=()):
            if boundary == "before" and operations and operations[0].get("id") == "ISSUE-01":
                inject(live_path)
            worker = None
            if boundary == "during" and operations and operations[0].get("id") == "ISSUE-01":
                import threading
                worker = threading.Thread(target=inject, args=(live_path,))
                worker.start()
            result = real_batch(live_path, report, base, operations, extra)
            if worker is not None:
                worker.join(timeout=30)
            if boundary == "after" and result.returncode == 0 and operations and operations[0].get("id") == "ISSUE-01":
                inject(live_path)
            return result

        def wrapped_rollback(*args, **kwargs):
            if boundary == "before-rollback":
                inject(args[1])
            return real_rollback(*args, **kwargs)

        self.install_hook("pre-commit", "#!/bin/sh\necho rejecting pre-commit >&2\nexit 1\n")
        bcl._manage_batch = wrapped_batch
        bcl._rollback_record = wrapped_rollback
        argv = [str(BCL), "--data", str(self.data), "record", "ISSUE-01",
                "--outcome", "blocked", "--note", f"{boundary} race"]
        previous_argv = sys.argv
        sys.argv = argv
        try:
            try:
                code = bcl.main()
            except SystemExit as error:
                code = error.code if isinstance(error.code, int) else 1
        finally:
            sys.argv = previous_argv
            bcl._manage_batch = real_batch
            bcl._rollback_record = real_rollback
        self.assertTrue(injected["done"], boundary)
        self.assertNotEqual(code, 0)
        self.assertEqual(self.finding(self.live, "ISSUE-01")["status"], "untested", boundary)
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked", boundary)
        self.assertEqual(self.finding(self.live, "ISSUE-02")["verification"], f"{boundary} ISSUE-02")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_failed_record_keeps_issue02_at_every_lock_boundary(self):
        for index, boundary in enumerate(("before", "during", "after", "before-rollback")):
            with self.subTest(boundary=boundary):
                if index:
                    self.doCleanups()
                    self.setUp()
                self._record_with_issue02_at(boundary)

    def test_failed_record_undoes_outcome_after_concurrent_issue01_edit(self):
        self.install_hook(
            "pre-commit",
            "#!/bin/sh\n"
            f"{sys.executable} {MANAGE} batch {self.live} - --render {self.page} <<'JSON'\n"
            '[{"action":"update","id":"ISSUE-01","patch":{"summary":"hook concurrent summary"}}]\n'
            "JSON\n"
            "exit 1\n",
        )
        failed = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "ISSUE-01")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        row = self.finding(self.live, "ISSUE-01")
        self.assertEqual(row["status"], "untested")
        self.assertEqual(row.get("summary"), "hook concurrent summary")
        self.assertNotEqual(row.get("verification"), "ISSUE-01")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())
        self.assertNotEqual(self.git("rev-parse", "--verify", "HEAD", check=False).returncode, 0)

    def _inject_before_rollback(self, operations):
        previous_env = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        self.addCleanup(lambda: [
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
            for key, value in previous_env.items()
        ])
        bcl = self.load_bcl()
        real_rollback = bcl._rollback_record

        def wrapped(*args, **kwargs):
            second = subprocess.run(
                [sys.executable, str(MANAGE), "batch", str(self.live), "-",
                 "--render", str(self.page)],
                input=json.dumps(operations),
                env=self.env, capture_output=True, text=True,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            return real_rollback(*args, **kwargs)

        self.install_hook("pre-commit", "#!/bin/sh\necho rejecting pre-commit >&2\nexit 1\n")
        bcl._rollback_record = wrapped
        argv = [str(BCL), "--data", str(self.data), "record", "ISSUE-01",
                "--outcome", "blocked", "--note", "first outcome"]
        previous_argv = sys.argv
        sys.argv = argv
        try:
            try:
                code = bcl.main()
            except SystemExit as error:
                code = error.code if isinstance(error.code, int) else 1
        finally:
            sys.argv = previous_argv
            bcl._rollback_record = real_rollback
        self.assertNotEqual(code, 0)
        return self.finding(self.live, "ISSUE-01")

    def test_failed_record_keeps_a_later_identical_outcome(self):
        row = self._inject_before_rollback(
            [{"action": "record-outcome", "id": "ISSUE-01",
              "outcome": "blocked", "note": "first outcome"}])
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(row.get("verification"), "first outcome")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_failed_record_undoes_status_after_concurrent_verification_edit(self):
        row = self._inject_before_rollback(
            [{"action": "update", "id": "ISSUE-01",
              "patch": {"verification": "concurrent verification edit"}}])
        self.assertEqual(row["status"], "untested")
        self.assertEqual(row.get("verification"), "concurrent verification edit")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_failed_record_undoes_status_after_cli_verification_update(self):
        patch = self.root / "verification-patch.json"
        patch.write_text(json.dumps({"verification": "cli hook verification"}))
        self.install_hook(
            "pre-commit",
            "#!/bin/sh\n"
            f"{sys.executable} {MANAGE} update {self.live} ISSUE-01 {patch}\n"
            "exit 1\n",
        )
        failed = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "ISSUE-01")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        row = self.finding(self.live, "ISSUE-01")
        self.assertEqual(row["status"], "untested")
        self.assertEqual(row.get("verification"), "cli hook verification")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_failed_record_keeps_cli_needs_edit(self):
        before = self.finding(self.live, "ISSUE-01").get("needs")
        patch = self.root / "needs-patch.json"
        patch.write_text(json.dumps({"needs": "cli hook needs"}))
        self.install_hook(
            "pre-commit",
            "#!/bin/sh\n"
            f"{sys.executable} {MANAGE} update {self.live} ISSUE-01 {patch}\n"
            "exit 1\n",
        )
        failed = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "ISSUE-01")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        row = self.finding(self.live, "ISSUE-01")
        self.assertEqual(row["status"], "untested")
        self.assertEqual(row.get("needs"), "cli hook needs")
        self.assertNotEqual(row.get("needs"), before)
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_failed_record_keeps_later_identical_outcome_when_sidecar_is_missing(self):
        previous_env = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        self.addCleanup(lambda: [
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
            for key, value in previous_env.items()
        ])
        bcl = self.load_bcl()
        real_rollback = bcl._rollback_record

        def wrapped(*args, **kwargs):
            second = subprocess.run(
                [sys.executable, str(MANAGE), "batch", str(self.live), "-",
                 "--render", str(self.page)],
                input=json.dumps([{"action": "record-outcome", "id": "ISSUE-01",
                                   "outcome": "blocked", "note": "first outcome"}]),
                env=self.env, capture_output=True, text=True,
            )
            self.assertEqual(second.returncode, 0, second.stderr)
            Path(str(self.live) + ".record-undo").unlink()
            return real_rollback(*args, **kwargs)

        self.install_hook("pre-commit", "#!/bin/sh\necho rejecting pre-commit >&2\nexit 1\n")
        bcl._rollback_record = wrapped
        argv = [str(BCL), "--data", str(self.data), "record", "ISSUE-01",
                "--outcome", "blocked", "--note", "first outcome"]
        previous_argv = sys.argv
        sys.argv = argv
        try:
            try:
                code = bcl.main()
            except SystemExit as error:
                code = error.code if isinstance(error.code, int) else 1
        finally:
            sys.argv = previous_argv
            bcl._rollback_record = real_rollback
        self.assertNotEqual(code, 0)
        row = self.finding(self.live, "ISSUE-01")
        self.assertEqual(row["status"], "blocked")
        self.assertEqual(row.get("verification"), "first outcome")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_failed_record_undoes_status_when_sidecar_is_missing_after_issue02(self):
        self.install_hook(
            "pre-commit",
            "#!/bin/sh\n"
            f"{sys.executable} {MANAGE} batch {self.live} - --render {self.page} <<'JSON'\n"
            '[{"action":"record-outcome","id":"ISSUE-02","outcome":"blocked","note":"missing sidecar ISSUE-02"}]\n'
            "JSON\n"
            f"rm -f {self.live}.record-undo\n"
            "exit 1\n",
        )
        failed = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "ISSUE-01")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        self.assertEqual(self.finding(self.live, "ISSUE-01")["status"], "untested")
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked")
        self.assertEqual(self.finding(self.live, "ISSUE-02").get("verification"), "missing sidecar ISSUE-02")
        self.assertNotIn("record_generation", self.finding(self.live, "ISSUE-01"))
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())

    def test_failed_record_restores_when_sidecar_is_missing_and_live_is_unchanged(self):
        self.install_hook(
            "pre-commit",
            "#!/bin/sh\n"
            f"rm -f {self.live}.record-undo\n"
            "exit 1\n",
        )
        failed = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "ISSUE-01")
        self.assertNotEqual(failed.returncode, 0, failed.stdout)
        row = self.finding(self.live, "ISSUE-01")
        self.assertEqual(row["status"], "untested")
        self.assertNotEqual(row.get("verification"), "ISSUE-01")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())
        self.assertFalse(Path(str(self.live) + ".record-undo").exists())

    def test_successful_record_keeps_marker_when_issue02_lands_during_snapshot_compare(self):
        previous_env = {key: os.environ.get(key) for key in self.env}
        os.environ.update(self.env)
        self.addCleanup(lambda: [
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)
            for key, value in previous_env.items()
        ])
        bcl = self.load_bcl()
        armed = {"drop": False}
        injected = {"done": False, "code": None, "stderr": ""}
        worker = {"thread": None}
        real_drop = bcl.manage_findings._drop_record_generations
        real_read = Path.read_bytes

        def inject():
            second = subprocess.run(
                [sys.executable, str(MANAGE), "batch", str(self.live), "-",
                 "--render", str(self.page)],
                input=json.dumps([{"action": "record-outcome", "id": "ISSUE-02",
                                   "outcome": "blocked", "note": "success window ISSUE-02"}]),
                env=self.env, capture_output=True, text=True,
            )
            injected["code"] = second.returncode
            injected["stderr"] = second.stderr

        def wrapped_drop(path):
            stripped = real_drop(path)
            armed["drop"] = True
            return stripped

        def delayed_read(path_self):
            if (armed["drop"] and not injected["done"]
                    and Path(path_self).resolve() == self.data.resolve()):
                import threading
                injected["done"] = True
                thread = threading.Thread(target=inject)
                worker["thread"] = thread
                thread.start()
                thread.join(timeout=1)
            return real_read(path_self)

        bcl.manage_findings._drop_record_generations = wrapped_drop
        Path.read_bytes = delayed_read
        argv = [str(BCL), "--data", str(self.data), "record", "ISSUE-01",
                "--outcome", "blocked", "--note", "success window"]
        previous_argv = sys.argv
        sys.argv = argv
        code = 0
        try:
            try:
                bcl.main()
            except SystemExit as error:
                code = error.code if isinstance(error.code, int) else 1
        finally:
            sys.argv = previous_argv
            Path.read_bytes = real_read
            bcl.manage_findings._drop_record_generations = real_drop
        if worker["thread"] is not None:
            worker["thread"].join(timeout=30)
        if not injected["done"]:
            inject()
            injected["done"] = True
        self.assertEqual(code, 0)
        self.assertTrue(injected["done"])
        self.assertEqual(injected["code"], 0, injected["stderr"])
        self.assertEqual(self.finding(self.live, "ISSUE-01")["status"], "blocked")
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked")
        self.assertEqual(self.finding(self.live, "ISSUE-02")["verification"], "success window ISSUE-02")
        if self.live.read_bytes() != self.data.read_bytes():
            self.assertTrue(self.live.with_suffix(".unsnapshotted").exists())

    def test_pending_snapshot_strips_record_generation_from_live_and_repo(self):
        recorded = self.bcl("record", "ISSUE-01", "--outcome", "blocked", "--note", "first")
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        batch = subprocess.run(
            [sys.executable, str(MANAGE), "batch", str(self.live), "-",
             "--render", str(self.page)],
            input=json.dumps([{"action": "record-outcome", "id": "ISSUE-02",
                               "outcome": "blocked", "note": "after record"}]),
            env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(batch.returncode, 0, batch.stderr)
        self.assertIn("record_generation", self.finding(self.live, "ISSUE-02"))
        snapshot = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.live), "snapshot"],
            env=self.env, capture_output=True, text=True,
        )
        self.assertEqual(snapshot.returncode, 0, snapshot.stderr)
        self.assertNotIn("record_generation", self.finding(self.live, "ISSUE-02"))
        self.assertNotIn("record_generation", self.finding(self.data, "ISSUE-02"))
        self.assertEqual(self.finding(self.live, "ISSUE-02")["status"], "blocked")
        self.assertEqual(self.live.read_bytes(), self.data.read_bytes())
        self.assertFalse(self.live.with_suffix(".unsnapshotted").exists())
        status = self.bcl("status", "--open")
        self.assertEqual(status.returncode, 0, status.stderr)

    def test_changelog_keeps_prior_history(self):
        text = (PLUGIN / "CHANGELOG.md").read_text()
        self.assertTrue(text.startswith("## 0.2.4\n"))
        for heading in ("## 0.2.3", "## 0.2.2", "## 0.1.26", "## 0.1.0"):
            self.assertIn(heading, text)
        self.assertGreater(text.count("\n"), 500)


if __name__ == "__main__":
    unittest.main()
