import copy
import importlib.util
import contextlib
import io
from importlib.machinery import SourceFileLoader
import errno, json, os, re, shlex, shutil, socket, subprocess, sys, tempfile, threading, time, unittest, urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

def plugin_root(skill_dir, installed_root=None):
    candidate = skill_dir.parents[1]
    manifest = candidate / "plugin.json"
    if (candidate / "bin/bcl").is_file() and manifest.is_file() and json.loads(manifest.read_text()).get("name") == "batched-change-list":
        return candidate
    return Path(installed_root or Path.home() / ".agents/plugins/batched-change-list")

SKILL_DIR = Path(__file__).resolve().parents[1]
PLUGIN = plugin_root(SKILL_DIR)
BCL = PLUGIN / "bin/bcl"
if not BCL.is_file():
    raise unittest.SkipTest("plugin bin is not shipped beside the skill and is not installed")
EXAMPLE = PLUGIN / "skills/batched-change-list/examples/findings.json"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import live_state
import tracker_lock
import viewer_test_guard
import check_introspect
loader = SourceFileLoader("bcl_entrypoint", str(BCL))
spec = importlib.util.spec_from_loader("bcl_entrypoint", loader)
bcl_entrypoint = importlib.util.module_from_spec(spec)
try:
    loader.exec_module(bcl_entrypoint)
finally:
    sys.path.remove(str(bcl_entrypoint.SCRIPTS))

def tearDownModule():
    viewer_test_guard.assert_no_viewers(viewer_test_guard.TEMP_ROOTS)

class BclTests(unittest.TestCase):
    def _prepare_review_plan(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        document = json.loads(self.data.read_text())
        document["findings"][0]["status"] = "in_progress"
        document["tracking"].update(stages_reached=["collect", "plan_fix", "review"],
            workflow={"stage": "review", "updated_at": bcl_entrypoint._utc_now()}, cycle=1,
            plan={"cycle": 1, "round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "review",
                "phase": "review", "codex": {"implementer_session": "writer", "reviewer_session": "reviewer",
                    "fix_status": "passed"}}]})
        prepared = json.dumps(document).encode()
        live.write_bytes(prepared)
        self.data.write_bytes(prepared)
        return live, prepared

    def test_report_step_after_double_dash_records_the_lane_trail_and_event(self):
        live, _ = self._prepare_review_plan()
        document = json.loads(live.read_text())
        plan = document["tracking"]["plan"]
        plan["groups"][0]["codex"]["job"] = {"id": "job-trail", "phase": "review", "cycle": 1, "round": 1, "started_at": bcl_entrypoint._utc_now(),
                                             "plan_sha256": bcl_entrypoint.manage_findings.plan_candidate_sha256(plan)}
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        # The suite itself may run inside a bcl job (presuite); the step must name this fixture job.
        self.env = {**self.env, "BCL_JOB_ID": "job-trail"}
        step = self.call_job_without_viewer(live, "report-step", "--", "root_cause", "argv split dropped the step")
        self.assertEqual(step.returncode, 0, step.stdout + step.stderr)
        trail = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["trail"]
        self.assertEqual([(row["step"], row["result"], row["job_id"]) for row in trail],
                         [("root_cause", "argv split dropped the step", "job-trail")])
        rows = [json.loads(line) for line in bcl_entrypoint.bcl_events.events_path(live.resolve(), self.state).read_text().splitlines()]
        self.assertIn(("root_cause_identified", "A", ["ISSUE-01"]),
                      [(row["event"], row.get("group_id"), row.get("finding_ids")) for row in rows])

    def test_job_stamp_is_create_only_and_bound_to_open_codex_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            sessions = Path(tmp) / "sessions"
            sessions.mkdir()
            first = sessions / "first.jsonl"
            second = sessions / "second.jsonl"
            first.write_text("{}\n"); second.write_text("{}\n")
            with patch.object(bcl_entrypoint, "_process_rows", return_value=[(41, 1, 41, "codex")]), \
                 patch.object(bcl_entrypoint.subprocess, "check_output", return_value=f"p41\nn{first}\n"):
                self.assertEqual(bcl_entrypoint._session_files(41, sessions), [first.resolve()])
            self.assertTrue(bcl_entrypoint._stamp_session(first, "job-a"))
            self.assertFalse(bcl_entrypoint._stamp_session(first, "job-b"))
            self.assertTrue(bcl_entrypoint._stamp_session(first, "job-a"))
            self.assertEqual(Path(str(first) + ".bcl-job").read_text().strip(), "job-a")
            self.assertFalse(Path(str(second) + ".bcl-job").exists())

    def _prepare_plan_review_history(self, history, *, unblock_history=None):
        live, _ = self._prepare_review_plan()
        document = json.loads(live.read_text())
        group = document["tracking"]["plan"]["groups"][0]
        group["plan_review_history"] = history
        if unblock_history is not None:
            group["unblock_history"] = unblock_history
        unrelated = copy.deepcopy(document["findings"][0])
        unrelated.update(id="ISSUE-UNRELATED", created_at="2026-11-25T00:00:00Z", title="Unrelated follow-up")
        document["findings"].append(unrelated)
        prepared = json.dumps(document)
        live.write_text(prepared)
        self.data.write_text(prepared)
        return live

    def _start_plan_review(self, live):
        result = self.root / "plan-review-result.md"
        return self.call_job_without_viewer(live, "--ids", "ISSUE-01", "--phase", "plan_review", "--result", result, "job", "--",
                                            sys.executable, "-c",
                                            f"from pathlib import Path; Path({str(result)!r}).write_text('VERDICT: PASS\\n## Must-fix\\nnone\\n## ROOT CAUSE\\nnone\\n## FAILING TEST\\nnone\\n')")

    def test_third_plan_review_after_two_changes_is_refused(self):
        history = [
            {"job_id": "review-1", "status": "changes_requested", "after_failure": "a", "at": "2026-11-20T00:00:00Z"},
            {"job_id": "review-2", "status": "changes_requested", "after_failure": "b", "at": "2026-11-24T00:00:00Z"},
        ]
        live = self._prepare_plan_review_history(history)
        document = json.loads(live.read_text())
        document["tracking"]["plan"]["groups"][0]["phase"] = "plan_review"
        document["tracking"]["plan"]["groups"].append({
            "id": "B", "finding_ids": ["ISSUE-UNRELATED"], "status": "pending", "phase": "pending"
        })
        live.write_text(json.dumps(document))
        self.data.write_text(json.dumps(document))
        result = self._start_plan_review(live)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("lane A: 2 plan reviews in a row asked for changes; park the lane, or an owner unblock resets the count", result.stderr)

    def test_owner_unblock_resets_plan_review_cap(self):
        history = [
            {"job_id": "review-1", "status": "changes_requested", "after_failure": "a", "at": "2026-11-20T00:00:00Z"},
            {"job_id": "review-2", "status": "changes_requested", "after_failure": "b", "at": "2026-11-24T00:00:00Z"},
        ]
        live = self._prepare_plan_review_history(history)
        document = json.loads(live.read_text())
        document["tracking"]["plan"]["groups"][0]["phase"] = "plan_review"
        document["tracking"]["plan"]["groups"].append({
            "id": "B", "finding_ids": ["ISSUE-UNRELATED"], "status": "pending", "phase": "pending"
        })
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        refused = self._start_plan_review(live)
        self.assertIn("2 plan reviews in a row asked for changes", refused.stderr)
        unblocked = self.call_without_viewer("unblock", live, "--ids", "ISSUE-01", "--reason", "owner approved retry")
        self.assertEqual(unblocked.returncode, 0, unblocked.stderr)
        result = self._start_plan_review(live)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["codex"]["job"].get("id"))

    def test_owner_unblock_resets_parked_plan_review_cap(self):
        history = [
            {"job_id": "review-1", "status": "changes_requested", "at": "2026-11-20T00:00:00Z"},
            {"job_id": "review-2", "status": "changes_requested", "at": "2026-11-24T00:00:00Z"},
        ]
        live = self._prepare_plan_review_history(history)
        document = json.loads(live.read_text())
        document["tracking"]["plan"]["groups"][0].update(status="parked", phase="plan_review")
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        unblocked = self.call_without_viewer("unblock", live, "--ids", "ISSUE-01", "--reason", "owner approved retry")
        self.assertEqual(unblocked.returncode, 0, unblocked.stderr)
        result = self._start_plan_review(live)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_tool_fault_plan_review_does_not_count(self):
        history = [
            {"job_id": "review-1", "status": "changes_requested", "after_failure": "a", "at": "2026-11-20T00:00:00Z"},
            {"job_id": "review-2", "status": "changes_requested", "after_failure": "b", "at": "2026-11-22T00:00:00Z"},
            {"job_id": "review-3", "status": "incomplete", "tool_fault": True, "after_failure": "c", "at": "2026-11-24T00:00:00Z"},
        ]
        live = self._prepare_plan_review_history(history)
        result = self._start_plan_review(live)
        self.assertNotIn("plan reviews in a row asked for changes", result.stderr)
        self.assertTrue(json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["codex"]["job"].get("id"))

    def test_last_verdict_block_never_falls_back_to_earlier_pass(self):
        text = "log\nVERDICT: PASS\n## Must-fix\nnone\nVERDICT: CHANGES\n## Notes\ncut off"
        self.assertEqual(bcl_entrypoint._last_verdict_block(text), "VERDICT: CHANGES\n## Notes\ncut off\n")

    def test_job_does_not_close_pipe_while_escaped_descendant_retains_it(self):
        self._prepare_review_plan()
        result = self.root / "retained-pipe.txt"
        script = ("import os,time; pid=os.fork(); "
                  "(os.setsid(), time.sleep(8), os._exit(0)) if pid == 0 else os._exit(0)")
        started = time.monotonic()
        job = self.call_job_without_viewer(self.data, "--ids", "ISSUE-01", "--result", result,
            "--phase", "review", "job", "--", sys.executable, "-c", script)
        self.assertLess(time.monotonic() - started, 6, job.stderr)
        self.assertEqual(job.returncode, 1, job.stdout + job.stderr)

    def test_review_verdict_order_across_streams_and_malformed_result_fallback(self):
        live, prepared = self._prepare_review_plan()
        result = self.root / "stream-order-result.txt"
        cases = [
            ("earlier stderr CHANGES then later stdout PASS", "changes", "pass", "passed", 0),
            ("earlier stdout PASS then later stderr CHANGES", "pass", "changes", "changes_requested", 1),
        ]
        for label, earlier, later, expected, code in cases:
            with self.subTest(label=label):
                live.write_bytes(prepared); self.data.write_bytes(prepared)
                result.unlink(missing_ok=True)
                first_stream = "sys.stderr" if earlier == "changes" else "sys.stdout"
                last_stream = "sys.stderr" if later == "changes" else "sys.stdout"
                replies = {"changes": "VERDICT: CHANGES\n## Must-fix\n- issue\n",
                           "pass": "VERDICT: PASS\n## Must-fix\nnone\n"}
                earlier_reply, later_reply = replies[earlier], replies[later]
                script = ("import sys,time; "
                    f"print({earlier_reply!r}, end='', file={first_stream}, flush=True); time.sleep(.2); "
                    f"print({later_reply!r}, end='', file={last_stream}, flush=True)")
                job = self.call_job_without_viewer(self.data, "--ids", "ISSUE-01", "--result", result,
                    "--phase", "review", "job", "--", sys.executable, "-c", script)
                group = json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]
                self.assertEqual(job.returncode, code, f"{job.stdout}{job.stderr}\n{group['codex']}")
                self.assertEqual(group["codex"]["review_status"], expected)

        live.write_bytes(prepared); self.data.write_bytes(prepared)
        result.unlink(missing_ok=True)
        malformed = "VERDICT: PASS\n## Must-fix\n- not allowed for PASS\n"
        valid = "VERDICT: PASS\n## Must-fix\nnone\n"
        script = ("from pathlib import Path; import sys; "
                  f"Path({str(result)!r}).write_text({malformed!r}); "
                  f"print({valid!r}, end='', flush=True)")
        job = self.call_job_without_viewer(self.data, "--ids", "ISSUE-01", "--result", result,
            "--phase", "review", "job", "--", sys.executable, "-c", script)
        self.assertEqual(job.returncode, 0, job.stdout + job.stderr)
        self.assertEqual(json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]["codex"]["review_status"], "passed")

    def test_bcl179_fresh_worktree_name_replaces_one_round_marker(self):
        for old, expected in (("bcl120-r2-do1", "bcl120-r3-do1"),
                              ("bcl120-r2", "bcl120-r3"),
                              ("bcl120-r2-r2", "bcl120-r3-r2"),
                              ("bcl120", "bcl120-r3")):
            with self.subTest(old=old):
                self.assertEqual(bcl_entrypoint._fresh_worktree_name(old, 3), expected)

    def test_plugin_root_stays_inside_plugin_or_installed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory); plugin = root / "plugins/batched-change-list"
            skill = plugin / "skills/batched-change-list"; skill.mkdir(parents=True)
            (plugin / "bin").mkdir(); (plugin / "bin/bcl").write_text("")
            (plugin / "plugin.json").write_text('{"name":"batched-change-list"}')
            self.assertEqual(plugin_root(skill), plugin)
            installed = root / "installed/batched-change-list"
            self.assertEqual(plugin_root(root / "outside/skills/batched-change-list", installed), installed)

    def test_verify_failure_reason_has_checked_expected_and_observed(self):
        reason = bcl_entrypoint._verification_failure_reason('python3 check.py', 'Verification command exited 7')
        self.assertIn('Checked: verification command', reason)
        self.assertIn('Expected: command exits 0', reason)
        self.assertIn('Observed: Verification command exited 7', reason)
        self.assertNotIn('check.py', reason)

    def test_status_labels_dead_unfinished_lane_job_as_interrupted(self):
        registry = json.loads((self.state / "registry.json").read_text())
        live = Path(registry["example/project/123"]["live"])
        for status, phase in (("running", "fix"), ("review", "review"), ("review", "presuite")):
            with self.subTest(status=status, phase=phase):
                data = json.loads(live.read_text())
                data.setdefault("tracking", {})["plan"] = {"round":1,"groups":[{
                    "id":"A","finding_ids":["ISSUE-01"],"status":status,"phase":"review" if phase != "fix" else "fix",
                    "codex":{"job":{"pid":987654321,"phase":phase,"started_at":"2026-11-18T08:00:00Z"}}}]}
                live.write_text(json.dumps(data))
                self.data.write_text(json.dumps(data))
                result = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--full", "status"],
                                        env=self.env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                lane = json.loads(result.stdout)["plan"][0]
                self.assertEqual(lane["message"], f"Interrupted · resume at {phase} · A")

    def test_status_labels_paused_round_and_keeps_stored_status(self):
        registry = json.loads((self.state / "registry.json").read_text())
        live = Path(registry["example/project/123"]["live"])
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(child.wait); self.addCleanup(child.terminate)
        for status, phase, job in (("running", "fix", {"pid": child.pid, "phase": "fix", "started_at": "2026-11-18T08:00:00Z"}),
                                   ("review", "review", None)):
            with self.subTest(status=status):
                data = json.loads(live.read_text())
                tracking = data.setdefault("tracking", {})
                tracking.setdefault("workflow", {"stage": "plan_fix", "updated_at": "2026-11-18T08:00:00Z"})
                tracking["workflow"]["paused"] = {"reason": "maintenance", "at": "2026-11-18T08:00:00Z"}
                group = {"id": "A", "finding_ids": ["ISSUE-01"], "status": status, "phase": phase}
                if job:
                    group["codex"] = {"job": job}
                tracking["plan"] = {"round": 1, "groups": [group]}
                live.write_text(json.dumps(data))
                self.data.write_text(json.dumps(data))
                result = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--full", "status"],
                                        env=self.env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                lane = json.loads(result.stdout)["plan"][0]
                self.assertEqual(lane["message"], "Paused · maintenance · A")
                self.assertEqual(lane["status"], status)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name); self.state = self.root / "state"
        self.addCleanup(self.cleanup_viewers)
        self.bin = self.root / "bin"; self.bin.mkdir()
        self.command_log = self.root / "commands.jsonl"
        fake_cli = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
with open(os.environ['BCL_COMMAND_LOG'], 'a') as log: log.write(json.dumps(args) + '\\n')
if args[:2] == ['pr', 'list']:
    if os.environ.get('BCL_FAKE_PR_LIST_FAIL'): sys.exit(1)
    print(os.environ.get('BCL_FAKE_PR_LIST') or json.dumps([{'number': 456}]))
elif args[:2] == ['pr', 'view']:
    print(json.dumps({'mergeCommit': {'oid': 'a' * 40}, 'mergedAt': '2026-11-14T12:00:00Z', 'headRefName': 'feature-123', 'state': 'MERGED'}))
elif args[:2] != ['pr', 'edit']:
    sys.exit(2)
"""
        for name in ("gh", "origin"):
            executable = self.bin / name; executable.write_text(fake_cli); executable.chmod(0o755)
        session_keys = ("CURSOR_CONVERSATION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID",
                        "CLAUDE_SESSION_ID", "GROK_SESSION_ID", "GROK_AGENT", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE")
        self.env = {key: value for key, value in os.environ.items() if key not in session_keys}
        self.env.update({"BCL_STATE_DIR": str(self.state), "BCL_COMMAND_LOG": str(self.command_log),
                         "BCL_MAX_LOAD": "100000", "BCL_SYNC_NETWORK": "0",
                         "PATH": str(self.bin) + os.pathsep + os.environ.get("PATH", "")})
        self.home = self.root / "home"; self.home.mkdir()
        self.git(self.home, "init", "-q"); self.git(self.home, "config", "user.email", "test@example.com"); self.git(self.home, "config", "user.name", "Test")
        self.git(self.home, "remote", "add", "github", "https://github.com/example/project.git")
        tracker = json.loads(EXAMPLE.read_text()); tracker["tracking"] = {"pull_request":{"label":"PR #123","url":"https://github.com/example/project/pull/123"}}
        (self.home / "docs/triage").mkdir(parents=True)
        self.data = self.home / "docs/triage/pr-123-findings.json"; self.data.write_text(json.dumps(tracker))
        self.page = self.data.with_suffix(".html"); self.page.write_text("initial")
        self.git(self.home, "add", "."); self.git(self.home, "commit", "-qm", "initial")
        self.initial_head = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        other_viewer = self.state / "viewers" / "other-list.json"; other_viewer.parent.mkdir(parents=True, exist_ok=True)
        other_viewer.write_text(json.dumps({"port":53366, "data":"/another/list.json"}))
        self.call_without_viewer("adopt", self.data)
        records = json.loads((self.state / "registry.json").read_text())
        record = records["example/project/123"]
        # Give this test process its own stable project port so parallel suites
        # cannot race to claim the global default during viewer startup.
        first = 30000 + os.getpid() % 30000
        self.viewer_port = next((candidate for offset in range(30000)
                                 if (candidate := 30000 + (first - 30000 + offset) % 30000)
                                 not in {53366, 8765, 8780} and live_state._port_is_free(candidate)), None)
        if self.viewer_port is None:
            self.fail("could not allocate an isolated project viewer port")
        record["viewer_port"] = self.viewer_port
        (self.state / "registry.json").write_text(json.dumps(records, indent=2) + "\n")
        key = "example/project/123"
        viewer = self.state / "viewers" / (live_state.safe_component(record["repo"].replace("/", "--")) + ".json")
        viewer.write_text(json.dumps({"port": self.viewer_port, "pid": None, "data": record["live"]}))

    @property
    def second(self):
        path = self.root / "second"
        if not path.exists():
            self.git(self.home, "worktree", "add", "-qb", "other", str(path), self.initial_head)
        return path

    def cleanup_viewers(self):
        owned = viewer_test_guard.viewer_pids_under([self.root])
        viewer_test_guard.stop_viewers(self.root, owned)

    def test_suite_leaves_no_viewer_processes(self):
        proc = subprocess.Popen([sys.executable, str(live_state.SCRIPTS / "serve.py"), str(self.page), "--port", str(self.viewer_port)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not live_state._viewer_process(proc.pid, self.page):
                time.sleep(.05)
            self.assertTrue(live_state._viewer_process(proc.pid, self.page))
        finally:
            self.cleanup_viewers()
            proc.wait(timeout=5)
        self.assertFalse(live_state._pid_is_running(proc.pid), "orphan process still running")

    def _live_record(self):
        record = next(iter(json.loads((self.state / "registry.json").read_text()).values()))
        return record, Path(record["live"])

    def _run_snapshot(self, live, timeout=5, extra=()):
        return subprocess.run(
            [sys.executable, str(BCL), "--data", str(live), *map(str, extra), "snapshot"],
            env=self.env, capture_output=True, text=True, timeout=timeout,
        )

    def _pending_edit(self, live, text="pending-snapshot-edit-BCL-142"):
        document = json.loads(live.read_text())
        document["findings"][0]["description"] = text
        live.write_text(json.dumps(document))
        marker = live.with_suffix(".unsnapshotted")
        marker.write_text(__import__("hashlib").sha256(live.read_bytes()).hexdigest() + "\n")
        return marker, text

    def test_snapshot_pending_save(self):
        record, live = self._live_record()
        baseline = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        marker, edit = self._pending_edit(live)
        unrelated = self.home / "unrelated-bcl-142.txt"
        unrelated.write_text("staged but unrelated\n")
        self.git(self.home, "add", "--", str(unrelated))
        result = self.call_without_viewer("snapshot", live)
        self.assertEqual(result.returncode, 0, result.stderr)
        after = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        self.assertNotEqual(after, baseline)
        self.assertEqual(self.git(self.home, "rev-list", "--count", f"{baseline}..HEAD").stdout.strip(), "1")
        committed = self.git(self.home, "show", f"HEAD:{record['snapshot']}").stdout
        self.assertEqual(committed.encode(), live.read_bytes())
        html = self.git(self.home, "show", f"HEAD:{record['html']}").stdout
        self.assertIn(edit, html)
        staged = self.git(self.home, "diff", "--cached", "--name-only").stdout
        self.assertIn(unrelated.name, staged)
        self.assertFalse(marker.exists())
        again = self.call_without_viewer("snapshot", live)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("nothing to save", again.stdout)
        self.assertEqual(self.git(self.home, "rev-parse", "HEAD").stdout.strip(), after)
        marker.write_text("pending\n")
        already = self.call_without_viewer("snapshot", live)
        self.assertEqual(already.returncode, 0, already.stderr)
        self.assertIn("already saved", already.stdout)
        self.assertEqual(self.git(self.home, "rev-parse", "HEAD").stdout.strip(), after)
        self.assertFalse(marker.exists())

    def test_snapshot_rejects_draft(self):
        record, live = self._live_record()
        marker, _ = self._pending_edit(live)
        before = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        draft = self.root / "snapshot-draft.json"
        draft.write_text("{}\n")
        result = self.call_without_viewer("snapshot", live, "--draft", str(draft))
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
        self.assertEqual(self.git(self.home, "rev-parse", "HEAD").stdout.strip(), before)
        self.assertTrue(marker.exists())

    def test_snapshot_guard_contention(self):
        record, live = self._live_record()
        marker, _ = self._pending_edit(live)
        before = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        before_json = (self.home / record["snapshot"]).read_bytes() if (self.home / record["snapshot"]).exists() else b""
        before_html = (self.home / record["html"]).read_bytes() if (self.home / record["html"]).exists() else b""
        locks = (
            ("home", live_state.snapshot_lock_path(record["home"])),
            ("tracker", tracker_lock.tracker_lock_path(live)),
        )
        for name, path in locks:
            with self.subTest(lock=name):
                with tracker_lock.exclusive_lock(path):
                    result = self._run_snapshot(live, timeout=5)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("busy", result.stderr)
                    self.assertTrue(marker.exists())
                    self.assertEqual(self.git(self.home, "rev-parse", "HEAD").stdout.strip(), before)
                    current_json = (self.home / record["snapshot"]).read_bytes() if (self.home / record["snapshot"]).exists() else b""
                    current_html = (self.home / record["html"]).read_bytes() if (self.home / record["html"]).exists() else b""
                    self.assertEqual(current_json, before_json)
                    self.assertEqual(current_html, before_html)

    def test_snapshot_guard_ordinary_first(self):
        record, live = self._live_record()
        # Commit a same-stage baseline so the ordinary snapshot will skip Git.
        with patch("render.render", return_value="baseline-page"):
            live_state.snapshot(record, live)
        baseline = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        marker, edit = self._pending_edit(live, "ordinary-first-pending-BCL-142")
        entered = threading.Event()
        release = threading.Event()
        errors = []

        def render_wait(document, base):
            entered.set()
            if not release.wait(5):
                raise RuntimeError("test timed out waiting to release ordinary render")
            return json.dumps(document)

        def ordinary():
            try:
                with patch("render.render", side_effect=render_wait):
                    live_state.snapshot(record, live)
            except Exception as error:
                errors.append(str(error))

        thread = threading.Thread(target=ordinary)
        thread.start()
        self.assertTrue(entered.wait(5))
        result = self._run_snapshot(live, timeout=5)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("busy", result.stderr)
        release.set()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(self.git(self.home, "rev-parse", "HEAD").stdout.strip(), baseline)
        self.assertIn(edit, (self.home / record["html"]).read_text())
        self.assertTrue(marker.exists())
        saved = self.call_without_viewer("snapshot", live)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        after = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        parent = self.git(self.home, "rev-parse", "HEAD^").stdout.strip()
        self.assertEqual(parent, baseline)
        self.assertEqual(self.git(self.home, "rev-list", "--count", f"{baseline}..HEAD").stdout.strip(), "1")
        committed_json = self.git(self.home, "show", f"{after}:{record['snapshot']}").stdout
        self.assertIn(edit, committed_json)
        committed_html = self.git(self.home, "show", f"{after}:{record['html']}").stdout
        self.assertIn(edit, committed_html)
        self.assertFalse(marker.exists())

    def test_snapshot_guard_start_job(self):
        record, live = self._live_record()
        document = json.loads(live.read_text())
        issue_id = document["findings"][0]["id"]
        plan = {"cycle": 1, "round": 1, "groups": [{"id": "LANE-A", "finding_ids": [issue_id], "status": "planned"}]}
        document.setdefault("tracking", {}).update(cycle=1, round=1, plan=plan)
        job = {"id": "start-before-pid", "plan_sha256": bcl_entrypoint.manage_findings.plan_candidate_sha256(plan),
               "finding_ids": [issue_id]}
        bcl_entrypoint.manage_findings.job_transition(document, {
            "action": "start-job", "phase": "fix", "ids": [issue_id],
            "cycle": 1, "round": 1, "timestamp": "2026-11-22T00:00:00Z", "job": job,
        })
        receipt = document["tracking"]["plan"]["groups"][0]["codex"]["job"]
        self.assertEqual(receipt.get("finding_ids"), [issue_id])
        self.assertNotIn("exit_code", receipt)
        self.assertNotIn("finished_at", receipt)
        self.assertNotIn("pid", receipt)
        live.write_text(json.dumps(document))
        marker = live.with_suffix(".unsnapshotted")
        marker.write_text("pending\n")
        before = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        result = self.call_without_viewer("snapshot", live)
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertIn("active codex.job", result.stderr)
        self.assertTrue(marker.exists())
        self.assertEqual(self.git(self.home, "rev-parse", "HEAD").stdout.strip(), before)
        bcl_entrypoint.manage_findings.job_transition(document, {
            "action": "finish-job", "phase": "fix", "ids": [issue_id],
            "cycle": 1, "round": 1, "timestamp": "2026-11-22T00:00:01Z",
            "job_id": job["id"], "exit_code": 0,
            "plan_sha256": job["plan_sha256"],
        })
        live.write_text(json.dumps(document))
        marker.write_text("pending\n")
        saved = self.call_without_viewer("snapshot", live)
        self.assertEqual(saved.returncode, 0, saved.stderr)
        self.assertFalse(marker.exists())
        self.assertNotEqual(self.git(self.home, "rev-parse", "HEAD").stdout.strip(), before)

    @staticmethod
    def merge_ready(document):
        template = document["findings"][0]
        document["findings"] = []
        for index in range(16):
            finding = json.loads(json.dumps(template))
            finding.update(id=f"ISSUE-{index + 1:02}", status="verified_fixed", verification="Verified", verification_refs=["receipt"])
            document["findings"].append(finding)
        document["tracking"].update(stages_reached=["report_rollover"], rollover_threshold=15)
        return document

    def test_install_local_refreshes_only_the_requested_temp_destinations(self):
        checkout = self.root / "checkout"
        shutil.copytree(PLUGIN, checkout)
        (checkout / "skills/batched-change-list/scripts/__pycache__").mkdir(exist_ok=True)
        (checkout / "skills/batched-change-list/scripts/__pycache__/stale.pyc").write_bytes(b"cache")
        (checkout / "bin/stale.pyc").write_bytes(b"bytecode")
        (checkout / ".DS_Store").write_bytes(b"finder")
        self.git(checkout, "init", "-q")
        self.git(checkout, "config", "user.email", "test@example.com")
        self.git(checkout, "config", "user.name", "Test")
        self.git(checkout, "add", ".")
        self.git(checkout, "commit", "-qm", "fixture")
        home = self.root / "install-home"
        old_plugin = home / ".agents/plugins/batched-change-list"
        leftover_skill = home / ".agents/skills/batched-change-list"
        for old in (old_plugin, leftover_skill):
            old.mkdir(parents=True)
            (old / "old-copy").write_text("remove")
        version = json.loads((checkout / "plugin.json").read_text())["version"]
        revision = self.git(checkout, "rev-parse", "HEAD").stdout.strip()
        with patch.object(bcl_entrypoint, "HERE", checkout), patch.object(Path, "home", return_value=home), \
             patch.object(sys, "argv", [str(BCL), "install-local"]), contextlib.redirect_stdout(io.StringIO()) as receipt:
            bcl_entrypoint.main()
        plugin_sha, plugin_count = bcl_entrypoint._install_tree_digest(checkout)
        plugin_destinations = [
            home / ".agents/plugins/batched-change-list",
            *(home / f".{client}/plugins/cache/ingpoc-agent-plugins/batched-change-list/{ref}"
              for client in ("cursor", "codex") for ref in (version, revision)),
        ]
        skill_destination = home / ".agents/skills/batched-change-list"
        out = receipt.getvalue()
        self.assertIn(revision, out)
        self.assertIn("skip ~/.agents/skills/batched-change-list", out)
        self.assertIn("plugins/batched-change-list/AGENTS.md", out)
        self.assertEqual(out.count(plugin_sha), len(plugin_destinations))
        self.assertEqual(out.count(f"({plugin_count} files"), len(plugin_destinations))
        for destination in plugin_destinations:
            self.assertTrue((destination / "plugin.json").is_file())
            self.assertFalse((destination / "old-copy").exists())
            self.assertFalse(any(path.name == ".DS_Store" or path.suffix == ".pyc" or "__pycache__" in path.parts
                                 for path in destination.rglob("*")))
            self.assertEqual(bcl_entrypoint._install_tree_digest(destination), (plugin_sha, plugin_count))
        # Standalone skill copy is no longer installed; leftover dirs stay untouched.
        self.assertTrue((skill_destination / "old-copy").is_file())
        self.assertFalse((skill_destination / "SKILL.md").exists())
        self.assertFalse((skill_destination / "scripts").exists())

    def test_install_local_does_not_create_standalone_skill_dir(self):
        checkout = self.root / "checkout"
        shutil.copytree(PLUGIN, checkout)
        self.git(checkout, "init", "-q")
        self.git(checkout, "config", "user.email", "test@example.com")
        self.git(checkout, "config", "user.name", "Test")
        self.git(checkout, "add", ".")
        self.git(checkout, "commit", "-qm", "fixture")
        home = self.root / "install-home-empty"
        home.mkdir()
        with patch.object(bcl_entrypoint, "HERE", checkout), patch.object(Path, "home", return_value=home), \
             patch.object(sys, "argv", [str(BCL), "install-local"]), contextlib.redirect_stdout(io.StringIO()) as receipt:
            bcl_entrypoint.main()
        skill_destination = home / ".agents/skills/batched-change-list"
        self.assertFalse(skill_destination.exists(), receipt.getvalue())
        self.assertTrue((home / ".agents/plugins/batched-change-list/plugin.json").is_file())

    def test_repo_id_uses_cursor_origin_over_github_mirror(self):
        self.git(self.home, "remote", "add", "origin", "https://origin.cursor.com/gurusharan/agent-plugins")
        self.assertEqual(live_state.repo_id(self.home), "example/project")
        self.assertEqual(live_state.repo_id(self.home, "origin"), "gurusharan/agent-plugins")
        self.assertEqual(bcl_entrypoint._provider("https://github.com/ingpoc/agent-plugins/pull/110"), "gh")
        self.assertEqual(bcl_entrypoint._provider("https://cursor.com/codebase/gurusharan/agent-plugins/pull/110"), "origin")

    def test_plan_reports_viewer_pid_permission_error_without_traceback(self):
        self.assertEqual(self.call("start").returncode, 0)
        stderr = io.StringIO()
        plan = self.root / "plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": []}))
        with patch.object(live_state, "STATE", self.state), patch.object(sys, "argv", [str(BCL), "--data", str(self.data), "--plan", str(plan), "plan"]), \
             patch.object(live_state.os, "kill", side_effect=PermissionError("operation not permitted")), \
             contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as exit_result:
            bcl_entrypoint.main()
        self.assertEqual(exit_result.exception.code, 1, stderr.getvalue())
        self.assertEqual(len(stderr.getvalue().splitlines()), 1, stderr.getvalue())
        self.assertRegex(stderr.getvalue(), r"\Abcl: viewer PID probe failed: (?:\[Errno 1\] )?[Oo]peration not permitted\n\Z")

    def test_plan_reports_non_probe_oserror_without_pid_probe_label(self):
        stderr = io.StringIO()
        parser = bcl_entrypoint.argparse.ArgumentParser()
        with patch.object(live_state, "ensure_viewer", side_effect=OSError("metadata write failed")), \
             contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as exit_result:
            bcl_entrypoint._ensure_viewer(parser, "repo/123", {}, Path("tracker.json"), "0.1.17", "plan")
        self.assertEqual(exit_result.exception.code, 2)
        self.assertIn("metadata write failed", stderr.getvalue())
        self.assertNotIn("viewer PID probe failed", stderr.getvalue())

    def git(self, cwd, *args): return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)
    def call(self, stage, *args, cwd=None):
        data, extra = (args[0], args[1:]) if args and isinstance(args[0], Path) else (self.data, args)
        if stage == "plan" and "--plan" in extra:
            plan_path = Path(extra[extra.index("--plan") + 1])
            plan = json.loads(plan_path.read_text())
            for group in plan.get("groups", []):
                codex = group.setdefault("codex", {})
                codex.setdefault("implementer_session", "fixture-implementer")
                codex.setdefault("reviewer_session", "fixture-reviewer")
                codex.setdefault("review_status", "pending")
            plan_path.write_text(json.dumps(plan))
        return subprocess.run([sys.executable, str(BCL), "--data", str(data), *map(str, extra), stage], cwd=cwd, env=self.env, capture_output=True, text=True)

    def prepare_review(self, ids=None):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        document = json.loads(live.read_text())
        tracking = document.setdefault("tracking", {})
        plan = tracking.get("plan", {})
        for group in plan.get("groups", []):
            if ids and not set(ids).intersection(group.get("finding_ids", [])): continue
            codex = group.setdefault("codex", {})
            codex.update(implementer_session="fixture-implementer", reviewer_session="fixture-reviewer",
                         fix_status="passed", review_status="passed", job={"phase":"fix", "exit_code":0,
                         "finished_phase_status":"passed"})
            group.update(status="review", phase="review", presuite={"status":"passed"})
        reached = tracking.setdefault("stages_reached", [])
        for stage in ("plan_fix", "review"):
            if stage not in reached: reached.append(stage)
        tracking["workflow"] = {"stage":"review", "updated_at":"2026-11-18T00:00:00Z"}
        payload = json.dumps(document)
        live.write_text(payload)
        self.data.write_text(payload)

    def install_after_review(self, *args):
        ids = [args[i + 1] for i, value in enumerate(args[:-1]) if value == "--ids"]
        self.prepare_review(ids or None)
        return self.call("install", *args)

    def _active_verification(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        manager = PLUGIN / "skills/batched-change-list/scripts/manage_findings.py"
        run = {"id":"verify-once", "build":"1.0", "revision":"abc", "installed_at":"2026-11-18T00:00:00Z", "install_evidence":"fixture receipt"}
        result = subprocess.run([sys.executable, str(manager), "batch", str(live), "-", "--render", str(self.page)],
            input=json.dumps([{"action":"start-verification", "run":run}]), text=True, capture_output=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.data.write_bytes(live.read_bytes())
        return live

    def _lane_ready(self, *install_args):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        check = self.root / "lane.py"; check.write_text("pass\n")
        command = f'"{sys.executable}" "{check}"'
        plan = self.root / "verify-plan.json"
        plan.write_text(json.dumps({"round":1,"groups":[{"id":"A","finding_ids":["ISSUE-01"],"status":"pending","verify":{"command":command}}]}))
        self.assertEqual(self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        self.prepare_review(["ISSUE-01"])
        self.assertEqual(self.call_without_viewer("install", "--ids", "ISSUE-01", *install_args).returncode, 0)
        live = self._active_verification()
        return live, command

    def test_shared_check_is_recorded_once_for_active_install(self):
        live = self._active_verification()
        marker = self.root / "shared-ran"
        command_file = self.root / "shared.py"; command_file.write_text(f"from pathlib import Path; Path({str(marker)!r}).touch()\n")
        command = f'"{sys.executable}" "{command_file}"'
        result = self.call("verify", "--shared", "--then", command)
        self.assertEqual(result.returncode, 0, result.stderr)
        check = json.loads(live.read_text())["tracking"]["verification_run"]["shared_check"]
        self.assertEqual(check, {"command":command,"state":"passed","exit_code":0,"finished_at":check["finished_at"]})
        self.assertTrue(marker.exists())
        self.assertEqual(result.stdout.count("Shared checks passed once for this install"), 1)
        self.assertIn("Shared checks passed once for this install", self.page.read_text())

    def test_second_shared_check_on_same_run_is_refused(self):
        self._active_verification()
        command = f'"{sys.executable}" -c "pass"'
        self.assertEqual(self.call("verify", "--shared", "--then", command).returncode, 0)
        second = self.call("verify", "--shared", "--then", command)
        self.assertNotEqual(second.returncode, 0)
        self.assertIn("already recorded", second.stderr)

    def test_lane_verify_is_refused_after_failed_shared_check(self):
        live, command = self._lane_ready()
        fail = self.root / "shared-fail.py"; fail.write_text("raise SystemExit(7)\n")
        shared_command = f'"{sys.executable}" "{fail}"'
        self.assertNotEqual(self.call("verify", "--shared", "--then", shared_command).returncode, 0)
        lane = self.call("verify", "--ids", "ISSUE-01", "--then", command)
        self.assertNotEqual(lane.returncode, 0)
        self.assertIn("requires the shared check to pass first", lane.stderr)
        self.assertEqual(json.loads(live.read_text())["tracking"]["verification_run"]["shared_check"]["state"], "failed")

    def test_failed_shared_check_reruns_with_reason_and_keeps_the_attempt(self):
        live, command = self._lane_ready()
        flag = self.root / "shared-ok"
        check = self.root / "shared-flaky.py"
        check.write_text(f"from pathlib import Path\nraise SystemExit(0 if Path({str(flag)!r}).exists() else 7)\n")
        shared_command = f'"{sys.executable}" "{check}"'
        self.assertNotEqual(self.call("verify", "--shared", "--then", shared_command).returncode, 0)
        bare = self.call("verify", "--shared", "--then", shared_command)
        self.assertNotEqual(bare.returncode, 0)
        self.assertIn("--reason", bare.stderr)
        flag.touch()
        rerun = self.call("verify", "--shared", "--reason", "script lacked execute permission", "--then", shared_command)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        run = json.loads(live.read_text())["tracking"]["verification_run"]
        self.assertEqual(run["shared_check"]["state"], "passed")
        self.assertEqual(run["shared_check"]["rerun_reason"], "script lacked execute permission")
        self.assertEqual([a["state"] for a in run["shared_check_attempts"]], ["failed"])
        again = self.call("verify", "--shared", "--reason", "again", "--then", shared_command)
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("already recorded", again.stderr)
        self.assertEqual(self.call("verify", "--ids", "ISSUE-01", "--then", command).returncode, 0)

    def test_shared_check_refuses_a_script_without_execute_permission(self):
        live = self._active_verification()
        script = self.root / "shared.sh"; script.write_text("#!/bin/sh\nexit 0\n"); script.chmod(0o644)
        refused = self.call("verify", "--shared", "--then", str(script))
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("not executable", refused.stderr)
        self.assertIsNone(json.loads(live.read_text())["tracking"]["verification_run"].get("shared_check"))
        missing = self.call("verify", "--shared", "--then", str(self.root / "missing.sh"))
        self.assertIn("not executable", missing.stderr)
        script.chmod(0o755)
        self.assertEqual(self.call("verify", "--shared", "--then", str(script)).returncode, 0)

    def test_install_refuses_a_lane_verify_script_without_execute_permission(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        script = self.root / "lane.sh"; script.write_text("#!/bin/sh\nexit 0\n"); script.chmod(0o644)
        plan = self.root / "verify-plan.json"
        plan.write_text(json.dumps({"round":1,"groups":[{"id":"A","finding_ids":["ISSUE-01"],"status":"pending","verify":{"command":str(script)}}]}))
        self.assertEqual(self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        self.prepare_review(["ISSUE-01"])
        refused = self.call_without_viewer("install", "--ids", "ISSUE-01")
        self.assertNotEqual(refused.returncode, 0)
        script.chmod(0o755)
        self.assertEqual(self.call_without_viewer("install", "--ids", "ISSUE-01").returncode, 0)

    def test_lane_verify_without_shared_check_is_unchanged(self):
        _, command = self._lane_ready()
        lane = self.call("verify", "--ids", "ISSUE-01", "--then", command)
        self.assertEqual(lane.returncode, 0, lane.stderr)

    def test_verify_uses_driver_and_cleanup_failure_keeps_pass(self):
        live, command = self._lane_ready()
        original_run_check = bcl_entrypoint.verify_driver.run_check
        original_exclusive_lock = tracker_lock.exclusive_lock
        calls = []

        def recording_run_check(words, **kwargs):
            calls.append(tuple(words))
            return original_run_check(words, **kwargs)

        verify_lock = tracker_lock.verify_lock_path(live)

        class FailingExit:
            def __init__(self, context):
                self.context = context

            def __enter__(self):
                return self.context.__enter__()

            def __exit__(self, *exc):
                self.context.__exit__(*exc)
                raise RuntimeError("injected cleanup failure")

        def lock_with_failing_verify_cleanup(path, *, blocking=True):
            context = original_exclusive_lock(path, blocking=blocking)
            return FailingExit(context) if Path(path) == verify_lock else context

        shared_check = self.root / "shared-check.py"
        shared_check.write_text("pass\n")
        shared_command = f'"{sys.executable}" "{shared_check}"'

        with patch.object(bcl_entrypoint.verify_driver, "run_check", recording_run_check), \
             patch.object(tracker_lock, "exclusive_lock", lock_with_failing_verify_cleanup):
            shared_result = self.call_without_viewer("verify", "--shared", "--then", shared_command)
            result = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command)

        self.assertEqual(shared_result.returncode, 0, shared_result.stderr)
        self.assertIn("Verification cleanup failed", shared_result.stderr)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(tuple(shlex.split(shared_command)), calls)
        self.assertIn(tuple(shlex.split(command)), calls)
        self.assertIn("Verification cleanup failed", result.stderr)
        written = json.loads(live.read_text())
        self.assertEqual(written["tracking"]["verification_run"]["shared_check"]["state"], "passed")
        group = written["tracking"]["plan"]["groups"][0]
        self.assertEqual(group["status"], "verified")

    def test_open_status_does_not_start_viewer_or_write_tracker(self):
        _, live = self._live_record()
        original = live.read_bytes()
        viewers = sorted((self.state / "viewers").glob("*.json"))
        result = self.call("status", live, "--open")
        self.assertEqual(sorted((self.state / "viewers").glob("*.json")), viewers)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertIn("ISSUE-01", [row["id"] for row in payload["open"]])
        self.assertEqual(payload["costs"], {})
        self.assertEqual(live.read_bytes(), original)

    def test_verify_install_requires_a_new_receipt_before_running_the_check(self):
        live, command = self._lane_ready()
        install = f'"{sys.executable}" -c pass'
        with patch.object(bcl_entrypoint.subprocess, "run", return_value=SimpleNamespace(returncode=0)) as child:
            failed = self.call_without_viewer("verify", live, "--ids", "ISSUE-01", "--install", install, "--then", command)
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("did not record a new active verification run", failed.stderr)
            self.assertEqual(child.call_count, 1)
            self.assertIn("install", child.call_args.args[0])

        def run(argv):
            if "install" in argv:
                doc = json.loads(live.read_text())
                doc["tracking"]["verification_run"] = {"id": "new-install", "status": "active"}
                live.write_text(json.dumps(doc))
            return SimpleNamespace(returncode=0)

        with patch.object(bcl_entrypoint.subprocess, "run", side_effect=run) as child:
            passed = self.call_without_viewer("verify", live, "--ids", "ISSUE-01", "--install", install, "--then", command)
            self.assertEqual(passed.returncode, 0, passed.stderr)
            self.assertEqual([call.args[0][4] for call in child.call_args_list], ["install", "verify"])
            self.assertEqual(child.call_args.args[0][-1], command)

    def test_closeout_dry_run_and_repeat_do_not_call_mutators(self):
        registry = json.loads((self.state / "registry.json").read_text())
        record = registry["example/project/123"]
        live = Path(record["live"])
        sha = "a" * 40
        stamp = "2026-11-29T00:00:00Z"
        doc = json.loads(live.read_text())
        doc["tracking"]["pull_request"] = {"label": "PR #123", "url": "https://github.com/example/project/pull/123"}
        live.write_text(json.dumps(doc))
        successor = self.root / "124.json"
        successor.write_text(json.dumps({"tracking": {
            "rollover": {"source_pr": 123, "source_merge": {"commit_sha": sha}},
            "pull_request": {"label": "PR #124", "url": "https://github.com/example/project/pull/124"}}}))
        worktree = self.root / "successor"
        next_record = {"id": "124", "repo": record["repo"], "home": str(worktree), "live": str(successor),
                       "rollover_pending": True}
        registry["example/project/124"] = next_record
        args = SimpleNamespace(new_pr=124, worktree=str(worktree), dry_run=True)
        remote = {"state": "merged", "commit_sha": sha, "merged_at": stamp, "branch": "source"}
        with patch.object(live_state, "registry", return_value=registry), \
             patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote), \
             patch.object(bcl_entrypoint, "_resume_call") as call:
            self.assertEqual(bcl_entrypoint._closeout(args, record, live)["steps"], ["start"])
            call.assert_not_called()
            args.dry_run = False
            self.assertEqual(bcl_entrypoint._closeout(args, record, live)["steps"], ["start"])
            self.assertEqual(call.call_args.args[1][-2:], [str(successor), "start"])
            next_record.pop("rollover_pending")
            call.reset_mock()
            self.assertEqual(bcl_entrypoint._closeout(args, record, live)["steps"], [])
            call.assert_not_called()

    def test_closeout_requires_all_gates_before_composing_the_existing_commands(self):
        record = json.loads((self.state / "registry.json").read_text())["example/project/123"]
        live = Path(record["live"])
        doc = json.loads(live.read_text())
        doc["tracking"]["pull_request"] = {"label": "PR #123", "url": "https://github.com/example/project/pull/123"}
        live.write_text(json.dumps(doc))
        sha = live_state.git(self.home, "rev-parse", "HEAD")
        worktree = self.second
        args = SimpleNamespace(new_pr=124, worktree=str(worktree), dry_run=True)
        remote = {"state": "merged", "commit_sha": sha, "merged_at": "2026-11-29T00:00:00Z", "branch": "source"}
        successor = str(self.root / "successor.json")

        def remote_state(url, home, *, receipt=False):
            return remote if receipt else {"state": "open", "head": sha}

        with patch.object(live_state, "registry", return_value={}), \
             patch.object(bcl_entrypoint, "_merge_check_remote", side_effect=remote_state), \
             patch.object(bcl_entrypoint, "_local_install_revision", return_value=sha), \
             patch.object(bcl_entrypoint, "_resume_call", return_value=json.dumps({"successor_tracker": successor})) as call:
            with self.assertRaisesRegex(ValueError, "report gate:"):
                bcl_entrypoint._closeout(args, record, live)
            call.assert_not_called()
            fixture = doc["findings"][0]
            doc["findings"] = [{**fixture, "id": f"ISSUE-{n}", "status": "verified_fixed",
                                "verification": "Checked the installed build", "verification_refs": ["receipt"]}
                               for n in range(16)]
            live.write_text(json.dumps(doc))
            steps = ["report", "merged", "install-local", "release-check", "rollover", "start"]
            self.assertEqual(bcl_entrypoint._closeout(args, record, live)["steps"], steps)
            call.assert_not_called()
            args.dry_run = False
            self.assertEqual(bcl_entrypoint._closeout(args, record, live)["steps"], steps)
            self.assertEqual(call.call_count, len(steps))
            self.assertEqual(call.call_args.args[1][-2:], [successor, "start"])

    def test_verify_start_runs_driver_self_test(self):
        import inspect
        self.assertIn("verify_driver.self_test()", inspect.getsource(bcl_entrypoint._main))

    def test_verify_records_fixed_result_from_a_verifying_lane(self):
        live, command = self._lane_ready()
        check = Path(command.split('"')[3])
        check.write_text(
            "import json\n"
            "from pathlib import Path\n"
            f"live = Path({str(live)!r})\n"
            "document = json.loads(live.read_text())\n"
            "assert document['tracking']['plan']['groups'][0]['status'] == 'verifying'\n")
        result = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command)
        self.assertEqual(result.returncode, 0, result.stderr)
        saved = json.loads(live.read_text())
        group = saved["tracking"]["plan"]["groups"][0]
        self.assertEqual(group["status"], "verified")
        self.assertEqual(group["phase"], "verify")
        finding = next(item for item in saved["findings"] if item["id"] == "ISSUE-01")
        self.assertEqual(finding["status"], "verified_fixed")

    def test_install_and_verify_record_the_model_shown_for_the_lane(self):
        live, command = self._lane_ready("--model", "release script")
        group = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        self.assertEqual((group["stage_model"]["stage"], group["stage_model"]["model"]), ("install", "release script"))
        check = Path(command.split('"')[3])
        seen = self.root / "seen-model.json"
        check.write_text(
            "import json\n"
            "from pathlib import Path\n"
            f"group = json.loads(Path({str(live)!r}).read_text())['tracking']['plan']['groups'][0]\n"
            f"Path({str(seen)!r}).write_text(json.dumps(group.get('stage_model')))\n")
        result = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--model", "Grok Bot subagent (typed verify)", "--then", command)
        self.assertEqual(result.returncode, 0, result.stderr)
        stage_model = json.loads(seen.read_text())
        self.assertEqual((stage_model["stage"], stage_model["model"]), ("verify", "Grok Bot subagent (typed verify)"))

    def test_verify_without_model_records_a_scripted_check(self):
        live, command = self._lane_ready("--model", "release script")
        result = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("stage_model", json.loads(live.read_text())["tracking"]["plan"]["groups"][0])

    def test_failed_lane_check_reruns_once_per_round_with_a_reason(self):
        live, command = self._lane_ready()
        check = Path(command.split('"')[3])
        check.write_text("raise SystemExit(7)\n")
        self.assertEqual(self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command).returncode, 7)
        refused = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("--reason", refused.stderr)
        check.write_text("pass\n")
        rerun = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--reason", "verifier needed a git repo", "--then", command)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        group = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        self.assertEqual(len(group["verify_reruns"]), 1)
        self.assertEqual(group["verify_reruns"][0]["reason"], "verifier needed a git repo")
        self.assertIn("exited 7", group["verify_reruns"][0]["previous_failure"])
        self.assertNotIn("failure", group["verify"])
        check.write_text("raise SystemExit(7)\n")
        again = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--reason", "second try at the same check", "--then", command)
        self.assertNotEqual(again.returncode, 0)
        self.assertEqual(json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["status"], "verified")
        self.assertEqual(len(json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["verify_reruns"]), 1)

    def test_refused_rerun_spends_nothing(self):
        live, command = self._lane_ready()
        check = Path(command.split('"')[3])
        check.write_text("raise SystemExit(7)\n")
        self.assertEqual(self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command).returncode, 7)
        wrong = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--reason", "verifier needed a git repo", "--then", command + " extra")
        self.assertNotEqual(wrong.returncode, 0)
        self.assertIn("exact stored command", wrong.stderr)
        group = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        self.assertEqual(group["status"], "failed", "a refused rerun leaves the lane failed")
        self.assertNotIn("verify_reruns", group, "a refused rerun does not spend the once-per-round slot")
        check.write_text("pass\n")
        rerun = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--reason", "verifier needed a git repo", "--then", command)
        self.assertEqual(rerun.returncode, 0, rerun.stderr)
        self.assertEqual(len(json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["verify_reruns"]), 1)

    def test_reason_is_refused_for_a_lane_that_did_not_fail(self):
        _, command = self._lane_ready()
        result = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--reason", "no failure to rerun here", "--then", command)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("none of these lanes failed", result.stderr)

    def test_fix_order_is_set_by_one_command_and_shown_in_order(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        refused = self.call_without_viewer("fix-order", "--ids", "ISSUE-02", "--ids", "ISSUE-01")
        self.assertNotEqual(refused.returncode, 0)
        result = self.call_without_viewer("fix-order", "--ids", "ISSUE-02", "--ids", "ISSUE-01",
                                          "--reason", "owner wants the second issue first", "--by", "Guru")
        self.assertEqual(result.returncode, 0, result.stderr)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        order = json.loads(live.read_text())["tracking"]["fix_order"]
        self.assertEqual((order["ids"], order["by"], order["reason"]), (["ISSUE-02", "ISSUE-01"], "Guru", "owner wants the second issue first"))
        self.assertTrue(order["at"])
        page = self.page.read_text()
        self.assertIn("Fix order: ISSUE-02 → ISSUE-01", page)
        data = page.split('id="findings-data"', 1)[1]
        self.assertLess(data.index('"ISSUE-02"'), data.index('"ISSUE-01"'))
        unknown = self.call_without_viewer("fix-order", "--ids", "NOPE-1", "--reason", "an unknown issue id here")
        self.assertNotEqual(unknown.returncode, 0)

    def test_refresh_worktrees_replays_lane_commits_on_the_list_head_or_names_conflicts(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        lane = self.root / "lane-a"
        self.git(self.home, "worktree", "add", "-qb", "lane-a", str(lane))
        (lane / "lane.txt").write_text("lane work\n"); (lane / "shared.txt").write_text("lane\n")
        self.git(lane, "add", "."); self.git(lane, "commit", "-qm", "lane fix")
        (self.home / "list.txt").write_text("list work\n")
        self.git(self.home, "add", "list.txt"); self.git(self.home, "commit", "-qm", "list moved on")
        plan = self.root / "round-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned", "worktree": "lane-a"}]}))
        self.assertEqual(self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        result = self.call_without_viewer("refresh-worktrees", "--repo", str(self.home))
        self.assertEqual(result.returncode, 0, result.stderr)
        fresh = self.root / "lane-a-r1"
        self.assertEqual(((fresh / "lane.txt").read_text(), (fresh / "list.txt").read_text()), ("lane work\n", "list work\n"))
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        self.assertEqual(json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["worktree"], "lane-a-r1")
        self.git(self.root / "lane-a-r1", "checkout", "-q", "--detach")
        self.git(self.home, "worktree", "remove", "--force", str(fresh)); self.git(self.home, "branch", "-D", "bcl/lane-a-r1")
        (self.home / "shared.txt").write_text("list\n")
        self.git(self.home, "add", "shared.txt"); self.git(self.home, "commit", "-qm", "list conflicts")
        doc = json.loads(live.read_text()); doc["tracking"]["plan"]["groups"][0]["worktree"] = "lane-a"
        live.write_text(json.dumps(doc)); self.data.write_text(json.dumps(doc))
        conflict = self.call_without_viewer("refresh-worktrees", "--repo", str(self.home))
        self.assertNotEqual(conflict.returncode, 0)
        self.assertIn("shared.txt", conflict.stderr + conflict.stdout)
        self.assertFalse(fresh.exists())

    def test_bcl175_refresh_worktrees_dry_run_and_no_record(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        lane = self.root / "lane-a"
        self.git(self.home, "worktree", "add", "-qb", "lane-a", str(lane))
        (lane / "lane.txt").write_text("lane work\n")
        self.git(lane, "add", "."); self.git(lane, "commit", "-qm", "lane fix")
        (self.home / "list.txt").write_text("list work\n")
        self.git(self.home, "add", "list.txt"); self.git(self.home, "commit", "-qm", "list moved")
        plan = self.root / "round-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned", "worktree": "lane-a"}]}))
        self.assertEqual(self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        before = live.read_bytes()
        dry = self.call_without_viewer("refresh-worktrees", "--repo", str(self.home), "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertIn("commits to replay", dry.stdout)
        self.assertIn("base ", dry.stdout)
        fresh = self.root / "lane-a-r1"
        self.assertFalse(fresh.exists())
        self.assertEqual(live.read_bytes(), before)
        made = self.call_without_viewer("refresh-worktrees", "--repo", str(self.home), "--no-record")
        self.assertEqual(made.returncode, 0, made.stderr)
        self.assertTrue(fresh.is_dir())
        self.assertEqual(live.read_bytes(), before)
        result_file = self.root / "job-result.txt"
        old_cwd = Path.cwd()
        try:
            os.chdir(fresh)
            job = self.call_job_without_viewer(live, "job", "--ids", "ISSUE-01", "--phase", "fix", "--", "true")
        finally:
            os.chdir(old_cwd)
        self.assertEqual(job.returncode, 3, job.stderr)
        group = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        self.assertEqual(group["worktree"], "lane-a-r1")
        self.assertIn("no commit", (group.get("codex") or {}).get("job", {}).get("first_error_line", ""))

    def test_correct_round_moves_the_counter_forward_and_keeps_history(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        plan = self.root / "round-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned"}]}))
        self.assertEqual(self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        self.assertNotEqual(self.call_without_viewer("correct-round", "--round", "3").returncode, 0)
        result = self.call_without_viewer("correct-round", "--round", "3", "--reason", "two rounds ran without rollover")
        self.assertEqual(result.returncode, 0, result.stderr)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        tracking = json.loads(live.read_text())["tracking"]
        self.assertEqual((tracking["round"], tracking["plan"]["round"]), (3, 3))
        self.assertEqual(tracking["round_corrections"][0]["from"], 1)
        self.assertEqual(tracking["round_corrections"][0]["reason"], "two rounds ran without rollover")
        self.assertIn("Round 3", self.page.read_text())
        backwards = self.call_without_viewer("correct-round", "--round", "2", "--reason", "trying to go back down")
        self.assertNotEqual(backwards.returncode, 0)
        self.assertIn("above the current round 3", backwards.stderr)

    def test_verify_records_failure_after_its_lane_enters_verifying(self):
        live, command = self._lane_ready()
        check = Path(command.split('"')[3])
        check.write_text(
            "import json\n"
            "from pathlib import Path\n"
            f"document = json.loads(Path({str(live)!r}).read_text())\n"
            "assert document['tracking']['plan']['groups'][0]['status'] == 'verifying'\n"
            "raise SystemExit(7)\n")
        result = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command)
        self.assertEqual(result.returncode, 7, result.stderr)
        group = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        self.assertEqual(group["status"], "failed")
        self.assertEqual(group["phase"], "verify")
        self.assertIn("exited 7", group["verify"]["failure"])

    def call_without_viewer(self, stage, *args):
        output, error = io.StringIO(), io.StringIO()
        data, extra = (args[0], args[1:]) if args and isinstance(args[0], Path) else (self.data, args)
        argv = [str(BCL), "--data", str(data), *map(str, extra), stage]
        with patch.object(sys, "argv", argv), patch.object(bcl_entrypoint, "_ensure_viewer"), \
                patch.object(live_state, "STATE", self.state), patch.dict(os.environ, self.env), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            try:
                bcl_entrypoint.main()
                code = 0
            except SystemExit as result:
                code = result.code if isinstance(result.code, int) else 1
        return SimpleNamespace(returncode=code, stdout=output.getvalue(), stderr=error.getvalue())

    def call_job_without_viewer(self, live, *args):
        output, error = io.StringIO(), io.StringIO()
        argv = [str(BCL), "--data", str(live), *map(str, args)]
        with patch.object(sys, "argv", argv), patch.object(bcl_entrypoint, "_ensure_viewer"), \
                patch.object(live_state, "STATE", self.state), patch.dict(os.environ, self.env), \
                contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
            try:
                bcl_entrypoint.main()
                code = 0
            except SystemExit as result:
                code = result.code if isinstance(result.code, int) else 1
        return SimpleNamespace(returncode=code, stdout=output.getvalue(), stderr=error.getvalue())

    def viewer_state_path(self, live=None):
        if live is None:
            live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        expected = Path(live).resolve()
        records = json.loads((self.state / "registry.json").read_text())
        record = next((row for row in records.values() if Path(row["live"]).resolve() == expected), None)
        if record:
            path = self.state / "viewers" / (live_state.safe_component(record["repo"].replace("/", "--")) + ".json")
            if path.exists():
                return path
        for path in (self.state / "viewers").glob("*.json"):
            if path.name.endswith(".viewer.json"):
                continue
            try:
                state = json.loads(path.read_text())
                if state.get("pid") and Path(state.get("data", "")).resolve() == expected:
                    return path
            except (OSError, ValueError):
                continue
        self.fail(f"no viewer state recorded for {expected}")

    def test_adopt_resolves_same_live_file_from_second_worktree(self):
        live = self.call("status", cwd=self.second)
        self.assertEqual(live.returncode, 0, live.stderr)
        state = json.loads(live.stdout)
        second = subprocess.run([sys.executable, str(BCL), "--data", str(self.second / "docs/triage/pr-123-findings.json"),
                                 "status"], env=self.env, capture_output=True, text=True)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(state["live"], json.loads(second.stdout)["live"])

    def test_adopt_accepts_tracker_as_positional_argument(self):
        result = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "adopt"], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("adoption destination already exists", result.stderr)
        self.assertNotIn("unrecognized arguments", result.stderr)

    def test_two_concurrent_jobs_both_finish(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        tracker = json.loads(self.data.read_text())
        tracker["findings"][1]["status"] = "untested"
        tracker["findings"][1].pop("verification", None)
        tracker["findings"][1].pop("verification_refs", None)
        self.data.write_text(json.dumps(tracker))
        live.write_text(self.data.read_text())
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        plan = self.root / "concurrent-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [
            {"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned"},
            {"id": "B", "finding_ids": ["ISSUE-02"], "status": "planned"}]}))
        prepared = self.call("plan", "--plan", str(plan), "--ids", "ISSUE-01", "--ids", "ISSUE-02")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        commands = [[sys.executable, str(BCL), "--data", str(self.data), "--ids", issue,
                     "--phase", "fix", "job", "--", sys.executable, "-c",
                     f"import time; time.sleep(0.35); raise SystemExit({code})"]
                    for issue, code in (("ISSUE-01", 0), ("ISSUE-02", 7))]
        processes = [subprocess.Popen(command, env=self.env, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, text=True) for command in commands]
        results = [process.communicate(timeout=30) for process in processes]
        self.assertEqual([process.returncode for process in processes], [0, 7], results)
        groups = {group["id"]: group for group in json.loads(live.read_text())["tracking"]["plan"]["groups"]}
        self.assertEqual([groups[key]["codex"]["job"]["exit_code"] for key in ("A", "B")], [0, 7])
        self.assertEqual([groups[key]["status"] for key in ("A", "B")], ["review", "failed"])

    def test_in_repo_waits_while_snapshot_is_copying(self):
        source = self.root / "snap-wait.json"
        live = self.root / "live-wait.json"
        source.write_text("old")
        live.write_text("new")
        marker = live.with_suffix(".unsnapshotted")
        marker.write_text("pending\n")

        def land():
            time.sleep(0.25)
            source.write_bytes(live.read_bytes())
            marker.unlink()

        threading.Thread(target=land).start()
        started = time.monotonic()
        self.assertTrue(bcl_entrypoint._in_repo_matches_live(source, live, timeout=2))
        self.assertGreaterEqual(time.monotonic() - started, 0.2)

    def test_in_repo_split_without_marker_returns_immediately(self):
        source = self.root / "snap-split.json"
        live = self.root / "live-split.json"
        source.write_text("old")
        live.write_text("new")
        started = time.monotonic()
        self.assertFalse(bcl_entrypoint._in_repo_matches_live(source, live, timeout=5))
        self.assertLess(time.monotonic() - started, 0.4)

    def test_job_write_retry_does_not_rebatch_after_snapshot_failure(self):
        batches = []

        def fake_batch(live, report, base, operations, extra=()):
            batches.append(operations)
            return subprocess.CompletedProcess(["batch"], 0, stdout="", stderr="")

        def boom(*_args, **_kwargs):
            raise RuntimeError("live tracker changed during snapshot; retry")

        with patch.object(bcl_entrypoint, "_manage_batch", side_effect=fake_batch), \
             patch.object(bcl_entrypoint.live_state, "snapshot", side_effect=boom):
            with self.assertRaisesRegex(RuntimeError, "job tracker write applied; snapshot failed"):
                bcl_entrypoint._job_write_retry({"home": str(self.home)}, self.data, self.page, self.root, [{"action": "noop"}])
        self.assertEqual(len(batches), 1)

    def test_passed_fix_job_is_not_shown_planned(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        plan = self.root / "passed-fix-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{
            "id": "A", "finding_ids": ["ISSUE-01"], "status": "planned"}]}))
        prepared = self.call("plan", "--plan", str(plan), "--ids", "ISSUE-01")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        result = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01",
            "--phase", "fix", "job", "--", sys.executable, "-c", "pass"],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        group = json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]
        self.assertEqual((group["status"], group["phase"]), ("review", "review"))
        self.assertIn('class="lc rev"', self.page.read_text())

    def test_fix_then_review_then_presuite_succeeds(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        plan = self.root / "review-order-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"],
            "status": "planned", "codex": {"implementer_session": "writer"}}]}))
        prepared = self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01")
        self.assertEqual(prepared.returncode, 0, prepared.stderr)
        review_result = self.root / "review-result.txt"
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        def job(phase):
            command = [sys.executable, "-c", f"from pathlib import Path; Path({str(review_result)!r}).write_text('VERDICT: PASS\\n## Must-fix\\nnone\\n')"] if phase == "review" else [sys.executable, "-c", "pass"]
            args = ["--ids", "ISSUE-01", *( ["--result", str(review_result)] if phase == "review" else []),
                    "--phase", phase, "job", "--", *command]
            return self.call_job_without_viewer(live, *args)
        self.assertEqual(job("fix").returncode, 0)
        review_job = job("review")
        self.assertEqual(review_job.returncode, 0, review_job.stderr)
        self.assertEqual(job("presuite").returncode, 0)
        group = json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]
        self.assertEqual(group["codex"]["fix_status"], "passed")
        self.assertEqual(group["codex"]["review_status"], "passed")
        self.assertNotIn("reviewer_session", group["codex"])

    def _review_job_verdict(self, cases):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        document = json.loads(self.data.read_text())
        document["findings"][0]["status"] = "in_progress"
        document["tracking"].update(stages_reached=["collect", "plan_fix", "review"],
            workflow={"stage": "review", "updated_at": bcl_entrypoint._utc_now()}, cycle=1,
            plan={"cycle": 1, "round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "review",
                "phase": "review", "codex": {"implementer_session": "writer", "reviewer_session": "reviewer",
                    "fix_status": "passed"}}]})
        prepared = json.dumps(document).encode()
        live.write_bytes(prepared)
        self.data.write_bytes(prepared)
        result = self.root / "review.txt"
        for verdict, writes in cases:
            with self.subTest(verdict=verdict, writes=writes):
                live.write_bytes(prepared)
                self.data.write_bytes(prepared)
                result.unlink(missing_ok=True)
                if not writes:
                    result.write_text("VERDICT: PASS\nReview note\nstale note\n## Must-fix\nnone\n")
                    writer = "pass"
                elif isinstance(verdict, bytes):
                    writer = f"from pathlib import Path; Path({str(result)!r}).write_bytes(bytes.fromhex({verdict.hex()!r}))"
                else:
                    contents = (verdict + "\n" if verdict else "") + "Review note\nreview note\n## Must-fix\n" + ("- named issue\n" if verdict == "VERDICT: CHANGES" else "none\n")
                    writer = f"from pathlib import Path; Path({str(result)!r}).write_text({contents!r})"
                job = self.call_job_without_viewer(self.data, "--ids", "ISSUE-01", "--result", result,
                    "--phase", "review", "job", "--", sys.executable, "-c", writer)
                last_verdict = next((line for line in reversed((verdict or "").splitlines())
                                     if line in {"VERDICT: PASS", "VERDICT: CHANGES"}), None)
                self.assertEqual(job.returncode, 0 if writes and last_verdict == "VERDICT: PASS" else 1, job.stderr)
                group = json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]
                expected_status = "passed" if writes and last_verdict == "VERDICT: PASS" else "changes_requested" if last_verdict == "VERDICT: CHANGES" else "failed"
                self.assertEqual(group["codex"].get("review_status"), expected_status, job.stdout + job.stderr)
                if writes and not isinstance(verdict, bytes):
                    self.assertIn("review note", result.read_text())

    def test_review_job_model_is_recorded_for_the_lane_model_column(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        plan = self.root / "review-model-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned",
            "codex": {"model": "gpt-6-luna", "implementer_session": "writer", "reviewer_session": "reviewer"}}]}))
        self.assertEqual(self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        def run(phase, *extra):
            return subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01", *extra,
                "--phase", phase, "job", "--", sys.executable, "-c", "pass"], env=self.env, capture_output=True, text=True)
        self.assertEqual(run("fix", "--model", "gpt-6-luna max").returncode, 0)
        codex = json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]["codex"]
        self.assertEqual((codex["job"]["model"], codex.get("reviewer_model")), ("gpt-6-luna max", None))
        result = self.root / "review-model.txt"
        job = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01", "--result", str(result),
            "--model", "Grok Bot subagent (own review)", "--phase", "review", "job", "--", sys.executable, "-c",
            f"from pathlib import Path; Path({str(result)!r}).write_text('VERDICT: PASS\\n## Must-fix\\nnone\\n')"], env=self.env, capture_output=True, text=True)
        self.assertEqual(job.returncode, 0, job.stderr)
        codex = json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]["codex"]
        self.assertEqual(codex["job"]["model"], "Grok Bot subagent (own review)")
        self.assertEqual(codex["reviewer_model"], "Grok Bot subagent (own review)")
        self.assertEqual(codex["model"], "gpt-6-luna")
        self.assertEqual(codex["review_status"], "passed")

    def test_review_job_verdicts(self):
        self._review_job_verdict([
            ("VERDICT: CHANGES", True),
            ("VERDICT: PASS", True),
            (None, True),
            ("VERDICT: CHANGES\nVERDICT: PASS", True),
            ("VERDICT: MAYBE\nVERDICT: PASS", True),
            (b"\xff", True),
            ("VERDICT: PASS", False),
        ])

    def _walk_start_plan_fix_and_review(self, review_script):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        plan = self.root / "walk-verdict-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"],
            "status": "planned", "codex": {"implementer_session": "writer", "reviewer_session": "reviewer"}}]}))
        planned = self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01")
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        fix = self.call_job_without_viewer(live, "--ids", "ISSUE-01", "--phase", "fix", "job", "--",
                                           sys.executable, "-c", "pass")
        result = self.root / "walk-review.txt"
        result.unlink(missing_ok=True)
        review = self.call_job_without_viewer(live, "--ids", "ISSUE-01", "--result", str(result),
                                              "--phase", "review", "job", "--", sys.executable, "-c", review_script)
        group = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        return planned, fix, review, group

    def test_one_review_verdict_case_walks_start_plan_fix_and_review(self):
        result = self.root / "walk-review.txt"
        script = (
            "from pathlib import Path; "
            f"Path({str(result)!r}).write_text('VERDICT: PASS\\n## Must-fix\\nnone\\n')"
        )
        planned, fix, review, group = self._walk_start_plan_fix_and_review(script)
        self.assertEqual(planned.returncode, 0, planned.stderr)
        self.assertEqual(fix.returncode, 0, fix.stderr)
        self.assertEqual(review.returncode, 0, review.stderr)
        self.assertEqual(group["codex"].get("review_status"), "passed")

    def test_failing_review_step_fails_the_walked_verdict_case(self):
        planned, fix, review, group = self._walk_start_plan_fix_and_review("raise SystemExit(9)")
        self.assertEqual(planned.returncode, 0, planned.stderr)
        self.assertEqual(fix.returncode, 0, fix.stderr)
        self.assertNotEqual(review.returncode, 0)
        self.assertNotEqual(group["codex"].get("review_status"), "passed")

    def test_last_incomplete_changes_is_incomplete_but_complete_changes_survives_nonzero_exit(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        document = json.loads(self.data.read_text())
        document["findings"][0]["status"] = "in_progress"
        document["tracking"].update(stages_reached=["collect", "plan_fix", "review"],
            workflow={"stage": "review", "updated_at": bcl_entrypoint._utc_now()}, cycle=1,
            plan={"cycle": 1, "round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "review",
                "phase": "review", "codex": {"implementer_session": "writer", "reviewer_session": "reviewer", "fix_status": "passed"}}]})
        prepared = json.dumps(document).encode()
        result = self.root / "review-result.txt"
        cases = [
            ("import sys; print('VERDICT: PASS\\n## Must-fix\\nnone\\n'); print('VERDICT: CHANGES\\n## Notes\\ntruncated')", 0,
             "failed", "incomplete"),
            (f"from pathlib import Path; Path({str(result)!r}).write_text('VERDICT: CHANGES\\n\\n## Must-fix\\n- issue\\n'); raise SystemExit(1)", 1,
             "changes_requested", "changes_requested"),
        ]
        for script, exit_code, review_status, finished_status in cases:
            with self.subTest(review_status=review_status):
                live.write_bytes(prepared); self.data.write_bytes(prepared)
                result.unlink(missing_ok=True)
                job = self.call_job_without_viewer(self.data, "--ids", "ISSUE-01", "--result", result,
                    "--phase", "review", "job", "--", sys.executable, "-c", script)
                self.assertEqual(job.returncode, 1, job.stderr)
                group = json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]
                self.assertEqual(group["codex"]["review_status"], review_status)
                self.assertEqual(group["codex"]["job"]["finished_phase_status"], finished_status)

    def test_release_check_on_an_unadopted_tracker_is_not_clear(self):
        stray = self.root / "stray" / "list.json"; stray.parent.mkdir()
        self.git(stray.parent, "init", "-q")
        stray.write_text(EXAMPLE.read_text())
        result = self.call("release-check", stray)
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('"adopted": false', result.stdout)

    def release_check_for_groups(self, groups, *args):
        record = json.loads((self.state / "registry.json").read_text())["example/project/123"]
        live = Path(record["live"])
        tracker = json.loads(live.read_text())
        tracker["tracking"]["plan"] = {"groups": groups}
        serialized = json.dumps(tracker)
        live.write_text(serialized)
        self.data.write_text(serialized)
        return self.call("release-check", *args)

    def test_release_check_includes_named_reviewed_lane(self):
        for review_status in ("passed",):
            with self.subTest(review_status=review_status):
                group = {"id": "A", "finding_ids": ["ISSUE-01", "ISSUE-02"], "status": "running", "phase": "review",
                         "codex": {"fix_status": "passed", "review_status": review_status}}
                result = self.release_check_for_groups([group], "--ids", "ISSUE-01", "--ids", "ISSUE-02")

                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                payload = json.loads(result.stdout)
                self.assertEqual(payload["lanes"], [])
                self.assertEqual(payload["included"], [{"id": "A", "finding_ids": ["ISSUE-01", "ISSUE-02"]}])

    def test_release_check_blocks_named_lane_with_running_or_failed_presuite(self):
        cases = (
            {"status": "running"},
            {"status": "failed", "job": {"exit_code": 1}},
        )
        for presuite in cases:
            with self.subTest(presuite=presuite):
                group = {"id": "A", "finding_ids": ["ISSUE-01"], "status": "running", "phase": "review",
                         "codex": {"fix_status": "passed", "review_status": "passed", "job": {"exit_code": 0}},
                         "presuite": presuite}
                result = self.release_check_for_groups([group], "--ids", "ISSUE-01")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["lanes"][0]["id"], "A")

    def test_release_check_without_ids_preserves_payload_keys(self):
        group = {"id": "A", "finding_ids": ["ISSUE-01"], "status": "running", "phase": "review",
                 "codex": {"fix_status": "passed", "review_status": "passed"}}
        result = self.release_check_for_groups([group])
        self.assertEqual(set(json.loads(result.stdout)), {"clear", "lanes", "tool_fault_candidates"})

    def test_release_check_keeps_unnamed_reviewed_lane_in_flight(self):
        group = {"id": "A", "finding_ids": ["ISSUE-01"], "status": "running", "phase": "review",
                 "codex": {"fix_status": "passed", "review_status": "passed"}}
        result = self.release_check_for_groups([group])

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["lanes"][0]["id"], "A")

    def test_release_check_requires_every_lane_finding_to_be_named(self):
        group = {"id": "A", "finding_ids": ["ISSUE-01", "ISSUE-02"], "status": "running", "phase": "review",
                 "codex": {"fix_status": "passed", "review_status": "passed"}}
        result = self.release_check_for_groups([group], "--ids", "ISSUE-01")

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertEqual(json.loads(result.stdout)["lanes"][0]["finding_ids"], ["ISSUE-01", "ISSUE-02"])

    def test_release_check_keeps_named_lane_in_flight_until_fix_and_review_pass(self):
        cases = (("running", {"fix_status": "passed", "review_status": "changes_requested"}),
                 ("running", {"fix_status": "running", "review_status": "running"}),
                 ("blocked", {"fix_status": "passed", "review_status": "passed"}),
                 ("failed", {"fix_status": "passed", "review_status": "passed"}))
        for status, codex in cases:
            with self.subTest(status=status, codex=codex):
                group = {"id": "A", "finding_ids": ["ISSUE-01"], "status": status, "phase": "review",
                         "codex": codex}
                result = self.release_check_for_groups([group], "--ids", "ISSUE-01")
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertEqual(json.loads(result.stdout)["lanes"][0]["id"], "A")

    def test_release_check_keeps_other_unfinished_lane_in_flight(self):
        ready = {"id": "A", "finding_ids": ["ISSUE-01"], "status": "running", "phase": "review",
                 "codex": {"fix_status": "passed", "review_status": "passed"}}
        unfinished = {"id": "B", "finding_ids": ["ISSUE-02"], "status": "running", "phase": "fix",
                      "codex": {"fix_status": "running", "review_status": "pending"}}
        result = self.release_check_for_groups([ready, unfinished], "--ids", "ISSUE-01")

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual([lane["id"] for lane in payload["lanes"]], ["B"])
        self.assertEqual([lane["id"] for lane in payload["included"]], ["A"])

    def test_workflow_cycle_uses_live_tracker_and_snapshots_each_stage(self):
        result = self.call_without_viewer("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        marker = self.root / 'proof-ran'
        proof = self.root / 'proof.py'; proof.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('yes')\n")
        command = f'"{sys.executable}" "{proof}"'
        plan = {"round":1,"groups":[{"id":"A","finding_ids":["ISSUE-01"],"reason":"Same root cause","depends_on":[],"codex":{"model":"gpt-6-luna","effort":"medium","status":"running","started_at":"2026-11-14T09:00:00Z","duration_s":120,"implementer_session":"fixture-implementer","reviewer_session":"fixture-reviewer","review_status":"pending"},"verify":{"command":command,"method":"Unit tests and a live page check","status":"pending"},"status":"running"}]}
        planfile = self.root / "plan.json"; planfile.write_text(json.dumps(plan))
        sectionfile = self.root / "sections.json"
        self.assertNotEqual(self.call("introspect", "--result", "no issues").returncode, 0)
        for stage, extra in (("plan", ["--plan", str(planfile), "--ids", "ISSUE-01"]),):
            result = self.call_without_viewer(stage, *extra); self.assertEqual(result.returncode, 0, result.stderr)
            if stage == "plan": self.assertIn('class="plan"', self.page.read_text())
        job = [sys.executable, str(proof)]
        result = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01",
                                 "--phase", "fix", "job", "--", *job], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        verdict_file = self.root / "workflow-review-result.txt"
        review_command = [sys.executable, "-c", f"from pathlib import Path; Path({str(verdict_file)!r}).write_text('VERDICT: PASS\\n## Must-fix\\nnone\\n')"]
        result = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01",
                                 "--result", str(verdict_file), "--phase", "review", "job", "--", *review_command], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        result = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01", "--phase", "presuite", "job", "--", *job], env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        installed = self.call_without_viewer("install", "--ids", "ISSUE-01")
        self.assertEqual(installed.returncode, 0, installed.stderr)
        self.assertEqual(self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command).returncode, 0)
        result = self.call_without_viewer("introspect", "--draft", sectionfile)
        self.assertEqual(result.returncode, 0, result.stderr)
        data = json.loads(self.data.read_text())
        self.assertNotIn("introspect", data["tracking"]["stages_reached"])
        draft = json.loads(sectionfile.read_text())
        self.assertEqual(draft["steps"], check_introspect.performed_round_steps(data["tracking"]))
        self.assertIn(f"Test command: A: {command}", draft["steps"])
        self.assertEqual(list(draft["sections"]), ["delete", "simplify", "optimize", "automate"])
        self.assertEqual(draft["none"], [])
        result = self.call_without_viewer("introspect", "--sections", sectionfile)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("introspect", json.loads(self.data.read_text())["tracking"]["stages_reached"])
        draft["none"] = draft["steps"]
        sectionfile.write_text(json.dumps(draft))
        result = self.call_without_viewer("introspect", "--sections", sectionfile)
        self.assertEqual(result.returncode, 0, result.stderr)
        status = self.call("status")
        self.assertEqual(marker.read_text(), 'yes')
        self.assertEqual(status.returncode, 0, status.stderr)
        data = json.loads(self.data.read_text())
        self.assertEqual(data["tracking"]["stages_reached"], ["collect", "plan_fix", "review", "install", "verify"])
        self.assertEqual(data["tracking"]["plan"]["groups"][0]["id"], "A")
        self.assertNotEqual(data["tracking"]["plan"].get("status"), "closed")
        self.assertEqual(json.loads(status.stdout)["plan"][0]["status"], "verified")
        closed = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01",
                                 "--phase", "fix", "job", "--", *job], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(closed.returncode, 0, "A verified lane cannot start another fix from its current plan")
        self.assertIn("record the next round's plan", closed.stderr)

    def test_introspect_draft_rejects_input_tracker_and_live_hard_link(self):
        input_before = self.data.read_bytes()
        result = self.call_without_viewer("introspect", "--draft", self.data)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("input and live trackers", result.stderr)
        self.assertEqual(self.data.read_bytes(), input_before)

        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        hard_link = self.root / "live-hard-link.json"
        os.link(live, hard_link)
        live_before = live.read_bytes()
        result = self.call_without_viewer("introspect", "--draft", hard_link)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("input and live trackers", result.stderr)
        self.assertTrue(live.samefile(hard_link))
        self.assertEqual(live.read_bytes(), live_before)

    def test_verify_rejects_mismatched_command_and_replanning_a_settled_round(self):
        self.assertEqual(self.call('start').returncode, 0)
        check = self.root / 'check.sh'; check.write_text('#!/bin/sh\nexit 0\n'); check.chmod(0o755)
        other = self.root / 'other.sh'; other.write_text('#!/bin/sh\nexit 0\n'); other.chmod(0o755)
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending','verify':{'command':str(check)}}]}
        path = self.root / 'plan.json'; path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        self.assertEqual(self.install_after_review('--ids','ISSUE-01').returncode, 0)
        result = self.call('verify','--ids','ISSUE-01','--then',str(other))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('exact stored command', result.stderr)
        fail = self.root / 'fail.py'; fail.write_text('raise SystemExit(7)\n')
        command = f'"{sys.executable}" "{fail}"'
        plan['groups'][0]['verify']['command'] = command
        # BCL-145: resubmitting the lane restates its stored review result instead of claiming pending
        plan['groups'][0]['codex'] = {'review_status': 'passed'}
        path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        result = self.call('verify','--ids','ISSUE-01','--then',command)
        self.assertNotEqual(result.returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        written = json.loads(live.read_text())
        group = written['tracking']['plan']['groups'][0]
        self.assertEqual(group['status'], 'failed')
        self.assertEqual(group['phase'], 'verify')
        self.assertIn('exited 7', group['verify']['failure'])
        self.assertEqual(next(item for item in written['findings'] if item['id'] == 'ISSUE-01')['status'], 'in_progress')
        self.assertIn('exited 7', self.page.read_text())

        before = live.read_bytes()
        plan['groups'][0]['verify']['command'] = command + ' ; true'
        path.write_text(json.dumps(plan))
        replanned = self.call('plan', '--plan', str(path), '--ids', 'ISSUE-01')
        self.assertNotEqual(replanned.returncode, 0)
        self.assertIn('set-plan plan.round must be 2; got 1', replanned.stderr)
        self.assertEqual(live.read_bytes(), before)

    def test_failed_lane_verify_keeps_findings_in_progress(self):
        fail = self.root / 'fail.py'; fail.write_text('raise SystemExit(7)\n')
        command = f'"{sys.executable}" "{fail}"'
        live = self._start_verification(command)
        result = self.call('verify','--ids','ISSUE-01','--then',command)
        self.assertNotEqual(result.returncode, 0)
        written = json.loads(live.read_text())
        check = written['tracking']['verification_run']['checks']['ISSUE-01']
        self.assertEqual(check['state'], 'inconclusive', result.stderr)
        self.assertEqual(check['observation'], 'Visible before check')
        self.assertIn('exited 7', check['evidence'])
        self.assertIn(command, check['details'])
        self.assertNotIn(sys.executable, check['evidence'])
        self.assertEqual(next(item for item in written['findings'] if item['id'] == 'ISSUE-01')['status'], 'in_progress')
        group = written['tracking']['plan']['groups'][0]
        self.assertEqual(group['status'], 'failed')
        self.assertIn('exited 7', group['verify']['failure'])

    def _start_verification(self, command):
        self.assertEqual(self.call('start').returncode, 0)
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending','verify':{'command':command}}]}
        path = self.root / 'plan.json'; path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        self.assertEqual(self.install_after_review('--ids','ISSUE-01').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        operations = [
            {'action':'start-verification','run':{'id':'run1','build':'1.0','revision':'abc','installed_at':'2020-01-01T00:00:00Z','install_evidence':'receipt'}},
            {'action':'start-check','run_id':'run1','id':'ISSUE-01','observation':'Visible before check','observed_at':'2020-01-02T00:00:00Z'},
        ]
        manager = PLUGIN / 'skills/batched-change-list/scripts/manage_findings.py'
        result = subprocess.run([sys.executable,str(manager),'batch',str(live),'-','--render',str(self.page)],
                                input=json.dumps(operations),text=True,capture_output=True,env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.data.write_bytes(live.read_bytes())
        return live

    def test_failed_lane_verify_spawn_error_is_recorded_in_details(self):
        missing = self.root / 'missing executable'
        command = f'"{missing}"'
        self.assertEqual(self.call('start').returncode, 0)
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending','verify':{'command':command}}]}
        path = self.root / 'plan.json'; path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        before = self.data.read_bytes()
        result = self.call('install','--ids','ISSUE-01')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('verify command is not executable', result.stderr)
        self.assertEqual(self.data.read_bytes(), before)

    def test_plain_command_rejects_shell_operators_and_wrappers(self):
        for command in ("check.py; true", "sh -c 'exit 0'", "echo pass"):
            with self.subTest(command=command), self.assertRaisesRegex(ValueError, "command must name one executable"):
                bcl_entrypoint._plain_command(command)

    def test_plan_requires_a_restore_lane_for_a_regression_against_main(self):
        self.assertEqual(self.call("start").returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        document = json.loads(live.read_text())
        document["findings"][0]["details"] = {"regression_against_main": "yes"}
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        plan = self.root / "restore-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned"}]}))
        refused = self.call_without_viewer("plan", "--plan", plan, "--ids", "ISSUE-01")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("must restore main's behaviour first", refused.stderr)
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned", "restores_main": True}]}))
        accepted = self.call_without_viewer("plan", "--plan", plan, "--ids", "ISSUE-01")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_plan_refuses_more_than_four_lanes(self):
        import manage_findings
        groups = [{"id": f"G{n}", "finding_ids": [f"X-{n}"], "status": "planned"} for n in range(5)]
        with self.assertRaisesRegex(ValueError, "at most 4 lanes"):
            manage_findings.validate_plan_groups({"groups": groups})
        groups[4]["status"] = "deferred"
        manage_findings.validate_plan_groups({"groups": groups})

    def test_job_and_verify_check_the_machine_load(self):
        live, command = self._lane_ready()
        with patch.dict(self.env, {"BCL_MAX_LOAD": "-1"}):
            verify = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command)
            job = self.call_job_without_viewer(live, "--ids", "ISSUE-01", "--phase", "fix", "job", "--", sys.executable, "-c", "pass")
        for result in (verify, job):
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("machine load", result.stderr)
        self.assertEqual(json.loads(live.read_text())["tracking"]["verification_run"]["checks"]["ISSUE-01"]["state"], "pending")

    def test_verify_machine_load_force_reason_does_not_look_like_failed_lane_rerun(self):
        # Measured e2e waste: --force --reason for BCL_MAX_LOAD was rejected as a failed-lane rerun.
        live, command = self._lane_ready()
        with patch.dict(self.env, {"BCL_MAX_LOAD": "-1"}):
            result = self.call_without_viewer(
                "verify", "--ids", "ISSUE-01", "--then", command,
                "--force", "--reason", "measured e2e under load")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("reruns a failed lane", result.stderr)
        overrides = json.loads(live.read_text())["tracking"].get("machine_load_overrides") or []
        self.assertTrue(overrides)

    def test_stopped_run_keeps_verified_issues_counted(self):
        live, command = self._lane_ready()
        document = json.loads(live.read_text())
        run_id = document["tracking"]["verification_run"]["id"]
        import check_gate_count
        before = check_gate_count.verified_gate_count(document)[0]
        document["findings"][1]["status"] = "verified_fixed"; document["findings"][1]["verification_refs"] = ["ref"]
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        counted = check_gate_count.verified_gate_count(json.loads(live.read_text()))[0]
        refused = self.call_without_viewer("stop-verify")
        self.assertNotEqual(refused.returncode, 0)
        stopped = self.call_without_viewer("stop-verify", "--reason", "owner asked to roll over")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        after = json.loads(live.read_text())
        run = after["tracking"]["verification_run"]
        self.assertEqual((run["id"], run["status"], run["stopped"]["reason"]), (run_id, "complete", "owner asked to roll over"))
        self.assertTrue(all(c["state"] == "inconclusive" and c["stopped"] for c in run["checks"].values()))
        import manage_findings
        self.assertTrue(all(manage_findings.has_observation_for_run(c, run) for c in run["checks"].values()))  # audit keeps them
        self.assertEqual(check_gate_count.verified_gate_count(after)[0], counted)
        self.assertGreaterEqual(counted, before)

    def test_bcl203_stop_verify_releases_installing_lanes(self):
        live, command = self._lane_ready()
        document = json.loads(live.read_text())
        group = document["tracking"]["plan"]["groups"][0]
        group.update(status="installing", phase="install")
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        stopped = self.call_without_viewer("stop-verify", "--reason", "recover install markers")
        self.assertEqual(stopped.returncode, 0, stopped.stderr[-300:])
        after = json.loads(live.read_text())
        lane = after["tracking"]["plan"]["groups"][0]
        self.assertNotEqual(lane.get("status"), "installing")
        self.assertEqual(after["tracking"]["verification_run"]["status"], "complete")
        self.assertTrue(after["tracking"]["verification_run"].get("stopped"))

    def test_stop_verify_leaves_finished_verdicts_alone(self):
        live, command = self._lane_ready()
        document = json.loads(live.read_text())
        run = document["tracking"]["verification_run"]
        run["checks"]["ISSUE-01"] = {"state": "fixed", "observation": "o", "observed_at": run["installed_at"], "evidence": "kept", "started_at": run["installed_at"], "updated_at": run["installed_at"], "finished_at": run["installed_at"]}
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        stop = self.call_without_viewer("stop-verify", "--reason", "rollover"); self.assertEqual(stop.returncode, 0, stop.stderr[-300:])
        kept = json.loads(live.read_text())["tracking"]["verification_run"]["checks"]["ISSUE-01"]
        self.assertEqual((kept["state"], kept["evidence"]), ("fixed", "kept"))
        self.assertNotIn("stopped", kept)

    def test_quota_exit_with_null_token_info_finishes_the_job(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        plan = self.root / "quota-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [
            {"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned"}]}))
        planned = self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01")
        self.assertEqual(planned.returncode, 0, planned.stderr)
        _, live = self._live_record()
        codex_home = self.root / "fixture-codex"
        sessions = codex_home / "sessions"
        sessions.mkdir(parents=True)
        child = (
            "import json, os, sys\n"
            "from pathlib import Path\n"
            "p = Path(os.environ['CODEX_HOME']) / 'sessions/quota.jsonl'\n"
            "p.write_text(json.dumps({'payload': {'type': 'token_count', 'info': None}, "
            "'job_id': os.environ['BCL_JOB_ID']}) + '\\n')\n"
            "print('usage limit reached', file=sys.stderr)\n"
            "raise SystemExit(7)\n"
        )
        with patch.dict(self.env, {"CODEX_HOME": str(codex_home)}), \
             patch.object(bcl_entrypoint, "_load_harness_usage_rows", return_value=[]):
            result = self.call_job_without_viewer(live, "--ids", "ISSUE-01", "--phase", "fix", "job", "--",
                                                  sys.executable, "-c", child)
        self.assertEqual(result.returncode, 7, result.stderr)
        group = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        job = group["codex"]["job"]
        self.assertEqual(job["exit_code"], 7)
        self.assertIsNone(job.get("tokens"))
        self.assertTrue(group["failure_history"][-1]["tool_fault"])

    def test_failed_fix_job_retries_without_plan_review(self):
        self.assertEqual(self.call_without_viewer('start').returncode, 0)
        plan = self.root / 'retry-plan.json'
        plan.write_text(json.dumps({'round': 1, 'groups': [{'id': 'A', 'finding_ids': ['ISSUE-01'], 'status': 'planned'}]}))
        planned = self.call_without_viewer('plan', '--plan', str(plan), '--ids', 'ISSUE-01')
        self.assertEqual(planned.returncode, 0, planned.stderr)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        failed = self.call_job_without_viewer(live, '--ids', 'ISSUE-01', '--phase', 'fix', 'job', '--',
                                               sys.executable, '-c', 'raise SystemExit(7)')
        self.assertEqual(failed.returncode, 7, failed.stderr)
        group = json.loads(live.read_text())['tracking']['plan']['groups'][0]
        self.assertTrue(group['failure_history'][-1]['tool_fault'])
        retried = self.call_job_without_viewer(live, '--ids', 'ISSUE-01', '--phase', 'fix', 'job', '--',
                                                sys.executable, '-c', 'pass')
        self.assertEqual(retried.returncode, 0, retried.stderr)

    def test_broken_verifier_is_inconclusive_not_an_issue_failure(self):
        live, command = self._lane_ready()
        check = Path(command.split('"')[3])
        check.write_text("raise SystemExit(7)\n")
        failed = self.call_without_viewer("verify", "--ids", "ISSUE-01", "--then", command)
        self.assertEqual(failed.returncode, 7, failed.stderr)
        tracking = json.loads(live.read_text())["tracking"]
        self.assertEqual(tracking["plan"]["groups"][0]["status"], "failed")
        self.assertEqual(tracking["plan"]["groups"][0]["failure_history"], [])

    def test_fix_job_still_requires_plan_review_without_introspect(self):
        self.assertEqual(self.call('start').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        document = json.loads(live.read_text())
        document['findings'][0]['status'] = 'in_progress'
        tracking = document['tracking']
        tracking['plan'] = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'failed','phase':'verify',
            'failure_history': {'ISSUE-01': [{'attempt_id':'failed-job-1','source':'fix','cycle':1,'round':1}]}}]}
        tracking['workflow'] = {'stage':'verify'}
        tracking.pop('introspect', None); tracking.pop('introspect_history', None)
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        marker = self.root / 'command-ran'
        command = f"from pathlib import Path; Path({str(marker)!r}).write_text('ran')"
        evidence = self.root / 'observed.jsonl'; evidence.write_text('{}\n')
        (Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['home']) / 'test_x.py').write_text('def test_x(): pass\n')
        result = self.call_job_without_viewer(live,'--ids','ISSUE-01','--phase','fix','job','--',sys.executable,'-c',command)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires a passed plan_review after failure", result.stderr)
        self.assertFalse(marker.exists())

    def test_fix_job_still_refuses_blocked_lane(self):
        self.assertEqual(self.call('start').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        document = json.loads(live.read_text())
        document['findings'][0]['status'] = 'in_progress'
        document['tracking']['plan'] = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'blocked'}]}
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        result = self.call_job_without_viewer(live,'--ids','ISSUE-01','--phase','fix','job','--',sys.executable,'-c','pass')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('fix job cannot start a blocked, parked, or deferred lane', result.stderr)

    def test_failed_command_does_not_overwrite_newer_plan(self):
        self.assertEqual(self.call_without_viewer('start').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        fail = self.root / 'replan.py'
        fail.write_text(f"import json\nfrom pathlib import Path\np=Path({str(live)!r})\nd=json.loads(p.read_text())\nd['tracking']['plan']['groups'][0]['status']='review'\np.write_text(json.dumps(d))\nraise SystemExit(7)\n")
        command = f'"{sys.executable}" "{fail}"'
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending',
            'verify':{'command':command}, 'codex': {'implementer_session':'fixture-implementer',
            'reviewer_session':'fixture-reviewer', 'review_status':'pending'}}]}
        path = self.root / 'plan.json'
        path.write_text(json.dumps(plan))
        self.assertEqual(self.call_without_viewer('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        self.prepare_review(['ISSUE-01'])
        self.assertEqual(self.call_without_viewer('install','--ids','ISSUE-01').returncode, 0)
        result = self.call_without_viewer('verify','--ids','ISSUE-01','--then',command)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Could not record failed lanes', result.stderr)
        self.assertEqual(json.loads(live.read_text())['tracking']['plan']['groups'][0]['status'], 'review')

    def test_failed_command_is_recorded_when_another_lane_changes(self):
        self.assertEqual(self.call('start').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        fail = self.root / 'other_lane.py'
        fail.write_text(f"import json\nfrom pathlib import Path\np=Path({str(live)!r})\nd=json.loads(p.read_text())\nd['tracking']['plan']['groups'][1]['status']='review'\np.write_text(json.dumps(d))\nraise SystemExit(7)\n")
        command = f'"{sys.executable}" "{fail}"'
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending','verify':{'command':command}},
                                    {'id':'B','finding_ids':['ISSUE-02'],'status':'deferred','phase':'deferred','verify':{'command':'python3 test.py'}}]}
        path = self.root / 'plan.json'; path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        self.assertEqual(self.install_after_review('--ids','ISSUE-01').returncode, 0)
        result = self.call('verify','--ids','ISSUE-01','--then',command)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('Could not record failed lanes', result.stderr)
        written = json.loads(live.read_text())
        self.assertEqual(written['tracking']['plan']['groups'][0]['status'], 'failed')
        self.assertIn('exited 7', written['tracking']['plan']['groups'][0]['verify']['failure'])
        self.assertEqual(written['tracking']['plan']['groups'][1]['status'], 'review')

    def test_failed_wave_records_unchanged_lane_when_other_selected_lane_changes(self):
        self.assertEqual(self.call('start').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        document = json.loads(live.read_text())
        document['findings'][1]['status'] = 'untested'
        live.write_text(json.dumps(document)); self.data.write_bytes(live.read_bytes())
        fail = self.root / 'change_selected.py'
        fail.write_text(f"import json\nfrom pathlib import Path\np=Path({str(live)!r})\nd=json.loads(p.read_text())\nd['tracking']['plan']['groups'][0]['status']='review'\np.write_text(json.dumps(d))\nraise SystemExit(7)\n")
        command = f'"{sys.executable}" "{fail}"'
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending','verify':{'command':command}},
                                    {'id':'B','finding_ids':['ISSUE-02'],'status':'pending','verify':{'command':command}}]}
        path = self.root / 'plan.json'; path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01','--ids','ISSUE-02').returncode, 0)
        self.assertEqual(self.install_after_review('--ids','ISSUE-01','--ids','ISSUE-02').returncode, 0)
        result = self.call('verify','--ids','ISSUE-01','--ids','ISSUE-02','--then',command)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Could not record failed lanes (A)', result.stderr)
        written = json.loads(live.read_text())
        self.assertEqual(written['tracking']['plan']['groups'][0]['status'], 'review')
        self.assertEqual(written['tracking']['plan']['groups'][1]['status'], 'failed')
        self.assertIn('exited 7', written['tracking']['plan']['groups'][1]['verify']['failure'])
        self.assertEqual(next(item for item in written['findings'] if item['id'] == 'ISSUE-02')['status'], 'in_progress')

    def test_verify_rejects_plan_change_during_snapshot(self):
        self.assertEqual(self.call('start').returncode, 0)
        marker = self.root / 'ran'
        proof = self.root / 'proof.py'; proof.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n")
        command = f'"{sys.executable}" "{proof}"'
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending','verify':{'command':command}}]}
        path = self.root / 'plan.json'; path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        self.assertEqual(self.install_after_review('--ids','ISSUE-01').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        manager = PLUGIN / 'skills/batched-change-list/scripts/manage_findings.py'
        operations = self.root / 'change-plan.json'
        operations.write_text(json.dumps([{'action':'update-plan-group','id':'A',
                                           'patch':{'verify_summary':'Changed after activity commit'}}]))
        def change_plan(record, live_path, **_kwargs):
            result = subprocess.run([sys.executable, str(manager), 'batch', str(live_path), str(operations),
                                     '--render', str(self.page)], env=self.env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
        with patch.dict(os.environ, self.env), patch.object(live_state, 'STATE', self.state), \
             patch.object(live_state, 'snapshot', side_effect=change_plan), \
             patch.object(sys, 'argv', [str(BCL),'--data',str(live),'--ids','ISSUE-01','--then',command,'verify']):
            with self.assertRaisesRegex(SystemExit, 'plan changed before verification command started'):
                bcl_entrypoint.main()
        self.assertFalse(marker.exists())
        self.assertEqual(json.loads(live.read_text())['tracking']['plan']['groups'][0]['verify_summary'],
                         'Changed after activity commit')

    def test_concurrent_verify_is_rejected_while_child_updates_tracker(self):
        self.assertEqual(self.call('start').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        changed = self.root / 'child-updated'
        release = self.root / 'release-child'
        operations = self.root / 'child-update.json'
        operations.write_text(json.dumps([{'action':'update','id':'ISSUE-01',
                                           'patch':{'title':'Updated by verifier child'}}]))
        manager = PLUGIN / 'skills/batched-change-list/scripts/manage_findings.py'
        proof = self.root / 'long_verify.py'
        proof.write_text("\n".join((
            'import subprocess, sys, time',
            'from pathlib import Path',
            f"result = subprocess.run([{sys.executable!r}, {str(manager)!r}, 'batch', {str(live)!r}, {str(operations)!r}, '--render', {str(self.page)!r}], capture_output=True, text=True)",
            'if result.returncode: raise SystemExit(result.stderr)',
            f"Path({str(changed)!r}).write_text('yes')",
            f"deadline = time.monotonic() + 60; gate = Path({str(release)!r})",
            'while not gate.exists() and time.monotonic() < deadline: time.sleep(0.02)',
            'if not gate.exists(): raise SystemExit(9)',
        )) + '\n')
        command = f'"{sys.executable}" "{proof}"'
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending',
                                     'verify':{'command':command}}]}
        path = self.root / 'concurrent-plan.json'; path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        self.assertEqual(self.install_after_review('--ids','ISSUE-01').returncode, 0)

        original_argv = sys.argv[:]
        first_result = []
        def first_verify():
            sys.argv = [str(BCL),'--data',str(self.data),'--ids','ISSUE-01','--then',command,'verify']
            try:
                bcl_entrypoint.main()
                first_result.append(None)
            except BaseException as error:
                first_result.append(error)

        with patch.dict(os.environ, self.env), patch.object(live_state, 'STATE', self.state), \
             patch.object(live_state, 'ensure_viewer'):
            thread = threading.Thread(target=first_verify)
            thread.start()
            deadline = time.monotonic() + 30
            while not changed.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(changed.exists(), 'verifier child could not write while launch lock was held')
            sys.argv = [str(BCL),'--data',str(live),'--ids','ISSUE-01','--then',command,'verify']
            with self.assertRaisesRegex(SystemExit, 'verification already in progress for this tracker'):
                bcl_entrypoint.main()
            release.write_text('continue')
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), 'first verification did not finish')
        sys.argv = original_argv
        self.assertEqual(first_result, [None])
        self.assertEqual(json.loads(live.read_text())['findings'][0]['title'], 'Updated by verifier child')

    def test_verify_reserves_plan_until_spawn_against_plan_and_finding_writers(self):
        self.assertEqual(self.call('start').returncode, 0)
        marker = self.root / 'spawned'
        proof = self.root / 'proof.py'
        proof.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('yes')\n")
        command = [sys.executable, str(proof)]
        stored_command = f'"{sys.executable}" "{proof}"'
        plan = {'round':1,'groups':[{'id':'A','finding_ids':['ISSUE-01'],'status':'pending',
                                     'verify':{'command':stored_command}}]}
        path = self.root / 'plan.json'; path.write_text(json.dumps(plan))
        self.assertEqual(self.call('plan','--plan',str(path),'--ids','ISSUE-01').returncode, 0)
        self.assertEqual(self.install_after_review('--ids','ISSUE-01').returncode, 0)
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        manager = PLUGIN / 'skills/batched-change-list/scripts/manage_findings.py'
        operations = [
            [{'action':'update-plan-group','id':'A','patch':{'verify_summary':'Writer waited'}}],
            [{'action':'update','id':'ISSUE-01','patch':{'title':'Finding writer waited'}}],
        ]
        threads, attempts, completed, results = [], [], [threading.Event() for _ in operations], [None for _ in operations]

        def spawn_writer(index):
            ops = self.root / f'writer-{index}.json'; ops.write_text(json.dumps(operations[index]))
            attempt = self.root / f'writer-{index}-blocked'
            attempts.append(attempt)
            wrapper = self.root / f'writer-{index}.py'
            wrapper.write_text("\n".join((
                'import sys',
                f"sys.path.insert(0, {str(manager.parent)!r})",
                'import manage_findings, tracker_lock',
                'from pathlib import Path',
                'real_lock = tracker_lock.exclusive_lock',
                f"target = tracker_lock.plan_lock_path(Path({str(live)!r}))",
                'def observed_lock(path, *args, **kwargs):',
                '    if Path(path) == target:',
                '        try:',
                '            with real_lock(path, blocking=False): pass',
                '        except tracker_lock.LockBusyError:',
                f"            Path({str(attempt)!r}).write_text('blocked')",
                '        else:',
                f"            Path({str(attempt)!r}).write_text('free')",
                '    return real_lock(path, *args, **kwargs)',
                'tracker_lock.exclusive_lock = observed_lock',
                f"raise SystemExit(manage_findings.main(['batch', {str(live)!r}, {str(ops)!r}, '--render', {str(self.page)!r}]))",
            )) + '\n')
            def write():
                results[index] = subprocess.run(
                    [sys.executable, str(wrapper)],
                    env=self.env, capture_output=True, text=True)
                completed[index].set()
            thread = threading.Thread(target=write)
            threads.append(thread)
            thread.start()

        real_popen = subprocess.Popen
        launched = False
        def check_writers_then_spawn(args, *popen_args, **kwargs):
            nonlocal launched
            if args == command and not launched:
                launched = True
                for index in range(len(operations)):
                    spawn_writer(index)
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline and not all(path.exists() for path in attempts):
                    time.sleep(0.02)
                self.assertTrue(all(path.exists() and path.read_text() == 'blocked' for path in attempts),
                                'managed writers did not confirm the verify lock was held')
                self.assertFalse(any(event.wait(0.15) for event in completed),
                                 'managed plan/finding writer crossed the launch reservation')
            return real_popen(args, *popen_args, **kwargs)

        stderr = io.StringIO()
        with patch.dict(os.environ, self.env), patch.object(live_state, 'STATE', self.state), \
             patch.object(bcl_entrypoint.subprocess, 'Popen', check_writers_then_spawn), \
             patch.object(bcl_entrypoint.verify_driver.subprocess, 'Popen', check_writers_then_spawn), \
             patch.object(sys, 'argv', [str(BCL),'--data',str(live),'--ids','ISSUE-01','--then',stored_command,'verify']), \
             contextlib.redirect_stderr(stderr), self.assertRaises(SystemExit) as exit_result:
            bcl_entrypoint.main()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), 'managed writer did not resume after spawn')
        self.assertTrue(launched)
        self.assertTrue(marker.exists())
        self.assertEqual(exit_result.exception.code, 2)
        self.assertIn("verification finish belongs to a stale plan candidate", stderr.getvalue())
        self.assertTrue(all(result and result.returncode == 0 for result in results),
                        [result.stderr if result else 'writer did not finish' for result in results])

    def test_verify_rechecks_prerequisite_evidence_before_spawn(self):
        document = json.loads(self.data.read_text())
        prerequisite = next(item for item in document['findings'] if item['id'] == 'ISSUE-02')
        prerequisite.update(status='verified_fixed', verification='Installed proof', verification_refs=['receipt'])
        live = Path(json.loads((self.state / 'registry.json').read_text())['example/project/123']['live'])
        serialized = json.dumps(document)
        live.write_text(serialized)
        self.data.write_text(serialized)
        def invoke(stage, *extra):
            with patch.dict(os.environ, self.env), patch.object(live_state, 'STATE', self.state), \
                 patch.object(live_state, 'ensure_viewer'), \
                 patch.object(sys, 'argv', [str(BCL),'--data',str(self.data),*map(str,extra),stage]):
                bcl_entrypoint.main()
        invoke('start')
        marker = self.root / 'should-not-run'
        proof = self.root / 'proof.py'
        proof.write_text(f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n")
        command = f'"{sys.executable}" "{proof}"'
        plan = {'round':1,'groups':[
            {'id':'A','finding_ids':['ISSUE-02'],'status':'verified','phase':'verify','verify':{'command':'python3 proof-a.py'}},
            {'id':'B','finding_ids':['ISSUE-01'],'depends_on':['A'],'status':'pending',
             'codex':{'implementer_session':'fixture-implementer','reviewer_session':'fixture-reviewer'},
             'verify':{'command':command}},
        ]}
        path = self.root / 'dependency-plan.json'; path.write_text(json.dumps(plan))
        live_doc = json.loads(live.read_text())
        live_doc['tracking']['plan'] = plan
        next(item for item in live_doc['findings'] if item['id'] == 'ISSUE-02').update(status='verified_fixed')
        live.write_text(json.dumps(live_doc)); self.data.write_text(json.dumps(live_doc))
        self.prepare_review(["ISSUE-01"])
        invoke('install','--ids','ISSUE-01')
        manager = PLUGIN / 'skills/batched-change-list/scripts/manage_findings.py'
        def change_prerequisite_check(record, live_path, **_kwargs):
            def apply(operation):
                ops = self.root / 'check-update.json'; ops.write_text(json.dumps([operation]))
                result = subprocess.run([sys.executable, str(manager), 'batch', str(live_path), str(ops),
                                         '--render', str(self.page)], env=self.env, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
            apply({'action':'start-verification','run':{
                'id':'new-run','build':'2','revision':'def','installed_at':'2026-11-15T00:00:00Z',
                'install_evidence':'new receipt'}})
            apply({'action':'start-check','run_id':'new-run','id':'ISSUE-02',
                   'observation':'Retesting prerequisite','observed_at':'2026-11-15T00:01:00Z'})
            apply({'action':'finish-check','run_id':'new-run','id':'ISSUE-02','outcome':'inconclusive',
                   'evidence':'Checked: prerequisite evidence; Expected: confirmation; Observed: prerequisite could not be confirmed'})
        with patch.dict(os.environ, self.env), patch.object(live_state, 'STATE', self.state), \
             patch.object(live_state, 'ensure_viewer'), \
             patch.object(live_state, 'snapshot', side_effect=change_prerequisite_check), \
             patch.object(sys, 'argv', [str(BCL),'--data',str(live),'--ids','ISSUE-01','--then',command,'verify']):
            with self.assertRaisesRegex(SystemExit, 'plan changed before verification command started'):
                bcl_entrypoint.main()
        current = json.loads(live.read_text())
        self.assertFalse(marker.exists())
        self.assertEqual(current['tracking']['verification_run']['checks']['ISSUE-02']['state'], 'inconclusive')
        self.assertEqual(next(item for item in current['findings'] if item['id'] == 'ISSUE-02')['status'],
                         'verified_fixed')

    def test_stage_guards_remain(self):
        self.assertNotEqual(self.call("install").returncode, 0)
        self.assertNotEqual(self.call("verify").returncode, 0)
        self.assertNotEqual(self.call("report").returncode, 0)

    def test_unblock_without_reason_refuses_without_changing_tracker(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        before_source, before_live = self.data.read_bytes(), live.read_bytes()
        result = self.call_without_viewer("unblock", "--ids", "ISSUE-01")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unblock override requires a one-line nonblank --reason", result.stderr)
        self.assertEqual(self.data.read_bytes(), before_source)
        self.assertEqual(live.read_bytes(), before_live)

    def test_unblock_cli_records_tool_fault(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        document = json.loads(live.read_text())
        document["findings"][0]["status"] = "blocked"
        document["tracking"].update(cycle=1, round=1, plan={"cycle": 1, "round": 1, "groups": [{
            "id": "A", "finding_ids": ["ISSUE-01"], "status": "blocked", "phase": "fix",
            "blocked_reason": "Second failure", "failure_block_reason": "Review incomplete",
            "failure_history": {"ISSUE-01": [
                {"attempt_id": "attempt-1", "source": "review", "reason": "Review incomplete"},
                {"attempt_id": "attempt-2", "source": "plan_review", "reason": "Changes requested"},
            ]},
        }]})
        payload = json.dumps(document)
        live.write_text(payload); self.data.write_text(payload)
        result = self.call_without_viewer("unblock", "--ids", "ISSUE-01", "--reason", "parser fault",
                                          "--tool-fault", "attempt-1")
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = json.loads(live.read_text())
        group = updated["tracking"]["plan"]["groups"][0]
        self.assertEqual((group["status"], group["phase"]), ("running", "fix"))
        self.assertTrue(group["failure_history"][0]["tool_fault"])
        self.assertEqual(group["unblock_history"][-1]["tool_faults"], ["attempt-1"])

    def test_unblock_reopens_lane_parked_after_blocking(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        document = json.loads(live.read_text())
        finding = document["findings"][0]
        finding["status"] = "blocked"
        group = {"id": "A", "finding_ids": [finding["id"]], "status": "parked", "phase": "deferred",
            "blocked_reason": "Two counted lane failures require an owner unblock",
            "failure_block_reason": "Two counted lane failures require an owner unblock", "parked_to": 3,
            "failure_history": {finding["id"]: [
                {"attempt_id": "attempt-1", "source": "review", "reason": "first"},
                {"attempt_id": "attempt-2", "source": "review", "reason": "second"}]}}
        document["tracking"].update(cycle=1, plan={"cycle": 1, "round": 1, "groups": [group]})
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))

        result = self.call_without_viewer("unblock", "--ids", finding["id"], "--reason", "owner approved retry")
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = json.loads(live.read_text())
        reopened = updated["tracking"]["plan"]["groups"][0]
        self.assertEqual((reopened["status"], reopened["phase"]), ("planned", "fix"))
        self.assertEqual(len(reopened["unblock_history"]), 1)
        self.assertTrue(reopened["unblock_history"][0]["owner_override"])
        self.assertEqual(reopened["unblock_history"][0]["covered_attempts"], ["attempt-1", "attempt-2"])
        for field in ("blocked_reason", "failure_block_reason", "parked_to"):
            self.assertNotIn(field, reopened)
        self.assertEqual(updated["findings"][0]["status"], "in_progress")
        plan = self.root / "retry-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": [finding["id"]],
            "status": "planned", "phase": "fix"}]}))
        planned = self.call_without_viewer("plan", "--plan", plan, "--ids", finding["id"])
        self.assertEqual(planned.returncode, 0, planned.stderr)
        # The reopened lane is no longer blocked or parked: its next fix waits only for the plan review.
        refused = self.call_job_without_viewer(live, "--ids", finding["id"], "--phase", "fix", "job", "--",
                                               sys.executable, "-c", "pass")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("requires a passed plan_review", refused.stderr)
        verdict = self.root / "plan-pass.md"
        verdict.write_text("VERDICT: PASS\n## Must-fix\nnone\n## ROOT CAUSE\nowner retry\n## FAILING TEST\ntest_retry\n")
        result_file = self.root / "plan-result.md"
        reviewed = self.call_job_without_viewer(live, "--ids", finding["id"], "--phase", "plan_review", "--result", result_file,
                                                "job", "--", sys.executable, "-c",
                                                f"import shutil; shutil.copy({str(verdict)!r}, {str(result_file)!r})")
        self.assertEqual(reviewed.returncode, 0, reviewed.stderr)
        fixed = self.call_job_without_viewer(live, "--ids", finding["id"], "--phase", "fix", "job", "--",
                                             sys.executable, "-c", "pass")
        self.assertEqual(fixed.returncode, 0, fixed.stderr)
        job = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["codex"]["job"]
        self.assertEqual((job["phase"], job["exit_code"]), ("fix", 0))

    def test_unblock_still_refuses_plain_parked_lane(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        document = json.loads(live.read_text())
        finding = document["findings"][0]
        document["tracking"].update(cycle=1, plan={"cycle": 1, "round": 1, "groups": [
            {"id": "A", "finding_ids": [finding["id"]], "status": "parked", "phase": "deferred"}]})
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        before = live.read_bytes()
        result = self.call_without_viewer("unblock", "--ids", finding["id"], "--reason", "retry")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unblock requires blocked lane", result.stderr)
        self.assertEqual(live.read_bytes(), before)

    def test_review_job_refuses_until_fix_job_finishes(self):
        self.assertEqual(self.call("start").returncode, 0)
        plan = self.root / "plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"],
            "status": "planned", "codex": {"implementer_session": "writer", "reviewer_session": "reviewer"}}]}))
        self.assertEqual(self.call("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        result_file = self.root / "early-review.txt"
        result = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01",
            "--result", str(result_file), "--phase", "review", "job", "--", sys.executable, "-c", "pass"],
            env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("finish fix and enter review", result.stderr)

    def test_review_and_presuite_reject_other_lane_still_fixing(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        data = json.loads(live.read_text())
        data["tracking"]["workflow"] = {"stage": "review", "updated_at": "2026-11-18T00:00:00Z"}
        data["tracking"]["plan"] = {"cycle": 1, "groups": [
            {"id": "A", "finding_ids": ["ISSUE-01"], "status": "review", "phase": "review", "codex": {"fix_status": "passed"}},
            {"id": "B", "finding_ids": ["ISSUE-02"], "status": "running", "phase": "fix", "codex": {}}]}
        live.write_text(json.dumps(data))
        result_file = self.root / "review.txt"
        for phase in ("review", "presuite"):
            result = subprocess.run([sys.executable, str(BCL), "--data", str(live), "--ids", "ISSUE-01", "--ids", "ISSUE-02",
                "--result", str(result_file), "--phase", phase, "job", "--", sys.executable, "-c", "pass"], env=self.env, capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("each lane", result.stderr)

    def test_one_file_lane_still_needs_a_passed_review_and_presuite_before_install(self):
        self.assertEqual(self.call("start").returncode, 0)
        verify_script = self.root / "verify.sh"
        verify_script.write_text(f"#!/bin/sh\n{sys.executable} -c 'pass'\n")
        verify_script.chmod(0o755)
        plan = self.root / "one-file.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"],
            "status": "planned", "codex": {"one_file": True}, "verify": {"command": str(verify_script)}}]}))
        self.assertEqual(self.call("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        unknown = self.call("review", "--ids", "ISSUE-01")
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("unknown stage", (unknown.stderr or "") + (unknown.stdout or ""))
        def job(phase, code):
            extra = ["--result", str(self.root / "one-file-review.txt")] if phase == "review" else []
            command = [sys.executable, "-c",
                       f"from pathlib import Path; Path({str(self.root / 'one-file-review.txt')!r}).write_text('VERDICT: PASS\\n## Must-fix\\nnone\\n')"
                       ] if phase == "review" else [sys.executable, "-c", f"raise SystemExit({code})"]
            return subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01",
                *extra, "--phase", phase, "job", "--", *command], env=self.env, capture_output=True, text=True)
        self.assertEqual(job("fix", 0).returncode, 0)
        self.assertEqual(job("review", 0).returncode, 0)
        self.assertEqual(json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]["codex"]["review_status"], "passed")
        self.assertNotEqual(self.call("install", "--ids", "ISSUE-01").returncode, 0)
        self.assertEqual(job("presuite", 1).returncode, 1)
        self.assertNotEqual(self.call("install", "--ids", "ISSUE-01").returncode, 0)
        self.assertEqual(job("presuite", 0).returncode, 0)
        result = self.call("install", "--ids", "ISSUE-01")
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_install_refuses_before_review(self):
        self.assertEqual(self.call("start").returncode, 0)
        verify_script = self.root / "verify.sh"
        verify_script.write_text("#!/bin/sh\nexit 0\n")
        verify_script.chmod(0o755)
        plan = self.root / "plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"],
            "status": "planned", "codex": {"one_file": True}, "verify": {"command": str(verify_script)}}]}))
        self.assertEqual(self.call("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        result = self.call("install", "--ids", "ISSUE-01")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("install requires review", result.stderr)

    def test_stage_renders_before_then_command(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        tracker = json.loads(live.read_text())
        tracker["findings"][0]["status"] = "in_progress"
        tracker["tracking"]["stages_reached"] = ["plan_fix", "review"]
        verify_script = self.root / "verify.sh"
        verify_script.write_text("#!/bin/sh\nexit 0\n"); verify_script.chmod(0o755)
        tracker["tracking"]["plan"] = {"cycle": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "review", "phase": "review", "codex": {"implementer_session": "fixture-implementer", "reviewer_session": "fixture-reviewer", "review_status": "passed"}, "verify": {"command": str(verify_script)}}]}
        live.write_text(json.dumps(tracker)); self.data.write_text(json.dumps(tracker))
        stub = self.root / "check_stage.py"
        stub.write_text("import json, sys\nfrom pathlib import Path\ndata, page = map(Path, sys.argv[1:])\nhtml = page.read_text()\nassert json.loads(data.read_text())['tracking']['workflow']['stage'] == 'install'\nassert 'Install' in html\nassert 'class=\"workflow-now\"' not in html\n")
        command = f'"{sys.executable}" "{stub}" "{live}" "{self.page}"'
        result = self.install_after_review(live, "--ids", "ISSUE-01", "--then", command)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_install_hooks_idempotent_chain_and_stale_page(self):
        self.git(self.root, "init", "-q"); self.git(self.root, "config", "user.email", "test@example.com"); self.git(self.root, "config", "user.name", "Test")
        hooks = self.root / ".githooks"; hooks.mkdir()
        foreign = hooks / "pre-commit"; foreign.write_text("#!/bin/sh\nexit 0\n"); foreign.chmod(0o755)
        triage = self.root / "docs/triage"; triage.mkdir(parents=True)
        tracker = json.loads(EXAMPLE.read_text()); tracker["tracking"] = {"pull_request":{"label":"PR #123","url":"https://example.test/pull/123"}}
        (triage / "current-findings.json").write_text(json.dumps(tracker))
        report = triage / "pr-123.html"; report.write_text("stale")
        def install(): return subprocess.run([sys.executable, str(BCL), "--repo", str(self.root), "install-hooks"], env=self.env, capture_output=True, text=True)
        self.assertEqual(install().returncode, 0)
        pre = (hooks / "pre-commit").read_text()
        self.assertIn("pre-commit.bcl-original", pre); self.assertIn("bcl-hook", pre)
        self.assertEqual((hooks / "pre-commit.bcl-original").read_text(), "#!/bin/sh\nexit 0\n")
        self.assertEqual(install().returncode, 0); self.assertEqual((hooks / "pre-commit").read_text(), pre)
        self.assertTrue((hooks / "pre-push").exists())
        self.git(self.root, "add", "docs/triage/current-findings.json", "docs/triage/pr-123.html")
        result = subprocess.run([str(hooks / "pre-commit")], env=self.env, capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0, result.stderr); self.assertNotEqual(report.read_text(), "stale", result.stderr)

    def test_hook_rejects_missing_report(self):
        report = self.home / "docs/triage/pr-123.html"
        self.assertFalse(report.exists())
        result = subprocess.run([sys.executable, str(PLUGIN / "bin/bcl-hook"), str(self.home)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing report", result.stderr)

    def test_hook_rejects_staged_tracker_without_staged_report(self):
        tracker = self.home / 'docs/triage/pr-123-findings.json'
        report = self.home / 'docs/triage/pr-123.html'
        render = PLUGIN / 'skills/batched-change-list/scripts/render.py'
        subprocess.run([sys.executable, str(render), str(tracker), str(report)], check=True, capture_output=True)
        tracker.write_text(tracker.read_text() + ' ')
        self.git(self.home, 'add', str(tracker))
        result = subprocess.run([sys.executable, str(PLUGIN / 'bin/bcl-hook'), str(self.home)], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('in the index', result.stderr)

    def test_stale_snapshot_refuses_without_changing_live(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"]); before = live.read_bytes()
        stale = json.loads(self.data.read_text()); stale["title"] += " stale"; self.data.write_text(json.dumps(stale))
        result = self.call("start")
        self.assertNotEqual(result.returncode, 0); self.assertIn(str(live), result.stderr)
        self.assertEqual(live.read_bytes(), before)

    def test_stage_snapshots_and_commits_only_home_worktree(self):
        other_head = self.git(self.second, "rev-parse", "HEAD").stdout.strip()
        result = self.call("start", cwd=self.second); self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git(self.home, "log", "-1", "--format=%s").stdout.strip(), "Change list: snapshot live tracker")
        self.assertEqual(self.git(self.second, "rev-parse", "HEAD").stdout.strip(), other_head)
        self.assertEqual(self.git(self.second, "branch", "--show-current").stdout.strip(), "other")

    def test_rollover_preserves_old_list_and_defers_new_viewer_until_collect(self):
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        old_live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(old_live.read_text())
        doc["findings"][0]["status"] = "in_progress"
        doc["findings"][1]["status"] = "failing"
        doc["findings"].append({**doc["findings"][1], "id":"BLOCKED-01", "status":"blocked"})
        stamp = "2026-11-24T12:00:00Z"
        doc["tracking"].update(round=1, cycle=1, merged={"commit_sha": "a" * 40, "merged_at": stamp},
                               introspect={"result": "Reviewed", "at": stamp, "steps": [], "none": [],
                                           "round": 1, "cycle": 1, "sections": {
                                               name: {"none": "Reviewed"} for name in
                                               ("delete", "simplify", "optimize", "automate")}})
        contents = (json.dumps(doc, indent=2) + "\n").encode()
        self.data.write_bytes(contents); old_live.write_bytes(contents)
        before = old_live.read_bytes()
        old_source = self.data.read_bytes(); old_page = self.page.read_bytes()
        result = self.call("rollover", "--new-pr", "124", "--worktree", "feature-124", "--force", "--reason", "test override")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(old_live.read_bytes(), before)
        self.assertEqual(self.data.read_bytes(), old_source)
        self.assertEqual(self.page.read_bytes(), old_page)
        registry = json.loads((self.state / "registry.json").read_text())
        new_record = registry["example/project/124"]
        self.assertTrue(new_record["rollover_pending"])
        new_live = Path(new_record["live"])
        tracking = json.loads(new_live.read_text())["tracking"]
        self.assertEqual(tracking["rollover"]["source_introspect"], {
            "pr": 123, "merge_commit": "a" * 40, "round": 1, "cycle": 1, "at": stamp})
        self.assertNotIn("post_merge_introspect", tracking)
        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value={"state": "merged"}):
            preflight = self.call_without_viewer("merge-check", old_live)
        self.assertEqual(preflight.returncode, 0, preflight.stderr)
        self.assertEqual(json.loads(preflight.stdout)["next_action"], "use_successor")
        self.assertEqual(json.loads(preflight.stdout)["successor_pr"], "PR #124")
        carried = {item["id"]: item["status"] for item in json.loads(new_live.read_text())["findings"]}
        self.assertEqual(carried["ISSUE-01"], "untested")
        self.assertEqual(carried["ISSUE-02"], "failing")
        self.assertEqual(carried["BLOCKED-01"], "blocked")
        self.assertNotIn("now", json.loads(new_live.read_text())["tracking"]["workflow"])
        viewers = [json.loads(path.read_text()) for path in (self.state / "viewers").glob("*.json") if not path.name.endswith(".viewer.json")]
        self.assertFalse(any(Path(viewer.get("data", "/missing")).resolve() == new_live.resolve() for viewer in viewers))
        old_viewer = json.loads(self.viewer_state_path(old_live).read_text())
        project_viewer_path = self.viewer_state_path(old_live)
        started = self.call("start", new_live, "--ids", "ISSUE-01")
        self.assertEqual(started.returncode, 0, started.stderr)
        new_viewer = json.loads(self.viewer_state_path(new_live).read_text())
        self.assertEqual(self.viewer_state_path(new_live), project_viewer_path)
        self.assertEqual(Path(new_viewer["data"]).resolve(), new_live.resolve())
        self.assertNotEqual(new_viewer["instance"], old_viewer["instance"])
        new_html = (Path(registry["example/project/124"]["home"]) / registry["example/project/124"]["html"]).read_text()
        self.assertNotIn("Working on it", new_html)
        self.assertNotIn('class="workflow-now"', new_html)
        self.assertTrue("ISSUE-01" in new_html)
        self.assertEqual(self.page.read_bytes(), old_page)

    def test_real_list_rolls_verified_lanes_with_one_blocked_finding(self):
        marker = Path("docs/triage/pr-87-findings.json")
        root = PLUGIN
        while not (root / marker).is_file():
            if root.parent == root:
                self.fail(f"{marker} is not above the plugin")
            root = root.parent
        source_path = root / marker
        source = json.loads(source_path.read_text())
        self.assertEqual(len(source["findings"]), 91)
        verified = [item for item in source["findings"] if item.get("status") == "verified_fixed"][:15]
        blocked = next(item for item in source["findings"] if item.get("status") == "blocked")
        keep = ("id", "title", "source", "status", "observed", "recommendation", "summary",
                "impact", "done_when", "details", "verification", "verification_refs")

        def slim(item, status):
            kept = {key: item[key] for key in keep if key in item}
            kept["status"] = status
            kept["evidence"] = []
            if status == "verified_fixed":
                kept["verification"] = kept.get("verification") or "Verified on the real list"
                kept["verification_refs"] = kept.get("verification_refs") or ["pr-87"]
            return kept

        findings = [slim(item, "verified_fixed") for item in verified] + [slim(blocked, "blocked")]
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(live.read_text())
        doc["findings"] = findings
        tracking = doc.setdefault("tracking", {})
        tracking["stages_reached"] = ["report_rollover"]
        tracking["rollover_threshold"] = 15
        tracking.pop("verification_run", None)
        tracking["plan"] = {"round": 1, "groups": [
            {"id": "verified-lanes", "finding_ids": [item["id"] for item in findings[:-1]],
             "status": "verified", "phase": "verify"},
            {"id": "blocked-lane", "finding_ids": [blocked["id"]], "status": "blocked",
             "phase": "fix", "blocked_reason": "carried"},
        ]}
        raw = json.dumps(doc)
        live.write_text(raw)
        self.data.write_text(raw)
        release = self.call_without_viewer("release-check")
        self.assertEqual(release.returncode, 0, release.stdout + release.stderr)
        self.assertTrue(json.loads(release.stdout)["clear"])
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        result = self.call("rollover", "--new-pr", "124", "--worktree", "feature-124")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        new_live = Path(json.loads((self.state / "registry.json").read_text())["example/project/124"]["live"])
        saved = json.loads(new_live.read_text())
        carried = {item["id"]: item["status"] for item in saved["findings"]}
        self.assertEqual(carried, {blocked["id"]: "blocked"})
        self.assertEqual(saved["tracking"]["rollover"]["carried_blocked_ids"], [blocked["id"]])
        self.assertNotIn(verified[0]["id"], carried)

    def test_status_delta_reports_one_change_on_the_live_list(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(live.read_text())
        doc["tracking"]["plan"] = {"round": 1, "groups": [
            {"id": "A", "finding_ids": [doc["findings"][0]["id"]], "status": "review", "phase": "review"}]}
        raw = json.dumps(doc)
        live.write_text(raw)
        self.data.write_text(raw)
        brief = json.loads(self.call_without_viewer("status").stdout)
        full = json.loads(self.call_without_viewer("status", "--full").stdout)
        self.assertNotIn("message", brief["plan"][0])
        self.assertIn("message", full["plan"][0])
        self.assertLess(len(json.dumps(brief)), len(json.dumps(full)))
        first = json.loads(self.call_without_viewer("status", "--delta").stdout)
        self.assertFalse(first["delta"])
        self.assertNotIn(doc["findings"][0]["id"], json.dumps(first))
        before = doc["findings"][0]["status"]
        doc["findings"][0]["status"] = "failing"
        raw = json.dumps(doc)
        live.write_text(raw)
        self.data.write_text(raw)
        second = json.loads(self.call_without_viewer("status", "--delta").stdout)
        self.assertEqual(second["changed"], [
            {"id": doc["findings"][0]["id"], "kind": "finding", "change": "status", "from": before, "to": "failing"}])

    def _real_shaped_findings(self, count, *, closed=2):
        findings = []
        for index in range(count):
            identifier = f"ISSUE-{index + 1:02d}"
            status = "verified_fixed" if index < closed else ("blocked" if index == closed else "untested")
            row = {
                "id": identifier,
                "title": f"The selected item {index + 1} does not open",
                "source": "Agent reported",
                "status": status,
                "summary": f"Selecting item {index + 1} does not open its details.",
                "impact": "Readers cannot review the selected item's information.",
                "done_when": f"Selecting item {index + 1} opens its details in the installed view.",
                "observed": "The previous pass left the details closed.",
                "recommendation": "Restore the selection action and verify it on the installed build.",
                "details": {"Expected": "Selecting the item opens its details.",
                            "Verification steps": "Select the item and check its details open."},
                "evidence": [],
            }
            if status == "verified_fixed":
                row["verification"] = "The installed build displayed the corrected item."
                row["verification_refs"] = ["Example live capture, build 1.2.3"]
            findings.append(row)
        return findings

    def _write_live_tracker(self, document):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        payload = json.dumps(document)
        live.write_text(payload)
        self.data.write_text(payload)
        return live

    def test_status_summary_is_compact_agent_view_for_a_multi_item_batch(self):
        document = json.loads(self.data.read_text())
        document["findings"] = self._real_shaped_findings(24)
        document.setdefault("tracking", {})["workflow"] = {"stage": "collect", "updated_at": "2026-12-28T00:00:00Z"}
        self._write_live_tracker(document)
        viewer = self.state / "viewers" / "example--project.json"
        before = viewer.read_text() if viewer.exists() else None
        result = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.data), "status", "--summary"],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        encoded = result.stdout.encode("utf-8")
        self.assertLessEqual(len(encoded), 2048, result.stdout)
        self.assertNotIn("<html", result.stdout.lower())
        self.assertEqual(payload["open"], 22)
        self.assertEqual(payload["blocked"], ["ISSUE-03"])
        ids = [row[0] for row in payload["findings"]]
        self.assertIn("ISSUE-03", ids)
        self.assertIn("ISSUE-24", ids)
        self.assertEqual(payload["findings"][0], ["ISSUE-03", "blocked"])
        html = self.page.read_text(encoding="utf-8")
        self.assertIn("<html", html.lower())
        self.assertGreater(self.page.stat().st_size, 2048)
        after = viewer.read_text() if viewer.exists() else None
        self.assertEqual(before, after)

    def test_status_summary_stays_under_2kb_when_the_list_is_long(self):
        document = json.loads(self.data.read_text())
        document["findings"] = self._real_shaped_findings(90, closed=0)
        self._write_live_tracker(document)
        result = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.data), "status", "--summary"],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertLessEqual(len(result.stdout.encode("utf-8")), 2048, result.stdout)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["open"], 90)
        self.assertTrue(payload["findings"])
        self.assertIn("ISSUE-01", [row[0] for row in payload["findings"]])

    def test_adopted_status_summary_reads_the_registry_without_git(self):
        env = {**self.env, "PATH": str(self.bin)}
        result = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.data), "status", "--summary"],
            env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["findings"][0][0], "ISSUE-01")
        self.assertLessEqual(len(result.stdout.encode("utf-8")), 2048)

    def test_pause_snapshot_keeps_live_tracker_and_html_in_sync(self):
        document = json.loads(self.data.read_text())
        document["findings"] = self._real_shaped_findings(8, closed=1)
        self._write_live_tracker(document)
        started = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.data), "start"],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(started.returncode, 0, started.stderr)
        paused = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.data), "pause", "--reason", "hold the multi-item batch"],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(paused.returncode, 0, paused.stderr)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        self.assertEqual(self.data.read_bytes(), live.read_bytes())
        saved = json.loads(self.data.read_text())
        self.assertEqual(saved["tracking"]["workflow"]["paused"]["reason"], "hold the multi-item batch")
        html = self.page.read_text(encoding="utf-8")
        rendered = re.search(r'<script[^>]*id="findings-data"[^>]*>(.*?)</script>', html, re.S)
        self.assertIsNotNone(rendered)
        self.assertEqual({row["id"]: row["status"] for row in json.loads(rendered[1])},
                         {row["id"]: row["status"] for row in saved["findings"]})
        summary = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.data), "status", "--summary"],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(summary.returncode, 0, summary.stderr)
        self.assertLessEqual(len(summary.stdout.encode("utf-8")), 2048)
        self.assertEqual(json.loads(summary.stdout)["open"], 7)

    def test_rollover_sets_new_home_from_worktree(self):
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        result = self.call("rollover", "--new-pr", "124", "--worktree", "feature-124", "--force", "--reason", "test override")
        self.assertEqual(result.returncode, 0, result.stderr)
        record = json.loads((self.state / "registry.json").read_text())["example/project/124"]
        self.assertEqual(Path(record["home"]).resolve(), (self.home.parent / "feature-124").resolve())

    def test_rollover_writes_when_state_is_the_default_live_root(self):
        # Reproduce the official command: BCL_STATE_DIR is the real default root, so
        # the manage_findings child used to be refused by the live-state guard.
        default_home = self.root / "default-home"
        state = default_home / ".agents/state/batched-change-list"
        env = {**self.env, "HOME": str(default_home), "BCL_STATE_DIR": str(state)}
        adopt = subprocess.run([sys.executable, str(BCL), "--data", str(self.data), "--render", str(self.page), "adopt"],
                               env=env, capture_output=True, text=True, cwd=self.home)
        self.assertEqual(adopt.returncode, 0, adopt.stderr)
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        result = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.data), "rollover",
             "--new-pr", "124", "--worktree", "feature-124", "--force", "--reason", "test override"],
            env=env, capture_output=True, text=True, cwd=self.home)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("Created new live list", result.stdout)
        registry = json.loads((state / "registry.json").read_text())
        self.assertIn("example/project/124", registry)
        self.assertTrue(Path(registry["example/project/124"]["live"]).is_file())

    def test_rollover_clears_old_plan_lanes(self):
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(live.read_text()); doc["tracking"]["plan"] = {"round": 3, "cycle": 1, "groups": [{"id": "old-lane"}]}
        live.write_text(json.dumps(doc)); self.data.write_text(json.dumps(doc))
        result = self.call("rollover", "--new-pr", "124", "--worktree", "feature-124", "--force", "--reason", "test override")
        self.assertEqual(result.returncode, 0, result.stderr)
        new_live = Path(json.loads((self.state / "registry.json").read_text())["example/project/124"]["live"])
        self.assertNotIn("plan", json.loads(new_live.read_text())["tracking"])

    def test_rollover_carries_a_gated_lane_and_the_successor_enforces_it(self):
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(live.read_text())
        doc["tracking"]["plan"] = {"round": 2, "cycle": 1, "groups": [{"id": "G", "finding_ids": ["ISSUE-01"], "status": "running",
            "failure_history": [{"attempt_id": "f1", "source": "review", "reason": "changes", "at": "2026-11-21T00:00:00Z"}]}]}
        live.write_text(json.dumps(doc)); self.data.write_text(json.dumps(doc))
        result = self.call("rollover", "--new-pr", "124", "--worktree", "feature-124", "--force", "--reason", "test override")
        self.assertEqual(result.returncode, 0, result.stderr)
        new_live = Path(json.loads((self.state / "registry.json").read_text())["example/project/124"]["live"])
        tracking = json.loads(new_live.read_text())["tracking"]
        self.assertEqual([gate["id"] for gate in tracking["carried_gates"]], ["G"])
        self.assertEqual(tracking["carried_gates"][0]["failure_history"][0]["attempt_id"], "f1")
        import manage_findings
        with self.assertRaisesRegex(ValueError, "gated lane G"):
            manage_findings.carry_plan_runtime_state([{"id": "FRESH", "finding_ids": ["ISSUE-01"], "status": "planned"}],
                                                     {"groups": tracking["carried_gates"]}, False)
        lane = [{"id": "G", "finding_ids": ["ISSUE-01"], "status": "planned"}]
        manage_findings.carry_plan_runtime_state(lane, {"groups": tracking["carried_gates"]}, False)
        self.assertEqual(lane[0]["failure_history"][0]["attempt_id"], "f1")

    def test_merged_records_terminal_state_and_retargets_stacked_prs(self):
        sha = "a" * 40; merged_at = "2026-11-14T12:00:00Z"
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(self.data.read_text())
        doc = self.merge_ready(doc)
        doc["tracking"]["workflow"] = {"stage": "report_rollover", "updated_at": "2026-11-14T11:00:00Z"}
        contents = json.dumps(doc)
        self.data.write_text(contents)
        live.write_text(contents)
        result = self.call("merged")
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"]).read_text())
        self.assertEqual(doc["tracking"]["workflow"]["stage"], "merged")
        self.assertEqual(doc["tracking"]["merged"]["commit_sha"], sha)
        self.assertEqual(doc["tracking"]["merged"]["merged_at"], merged_at)
        self.assertEqual(doc["tracking"]["merged"]["stacked_prs"]["status"], "complete")
        self.assertEqual(doc["tracking"]["merged"]["stacked_prs"]["retargeted_prs"], [456])
        page = self.data.with_suffix(".html").read_text()
        self.assertIn("Merged / Done", page)
        self.assertNotIn('data-stage="report_rollover" class="wf-step current"', page)
        calls = [json.loads(line) for line in self.command_log.read_text().splitlines()]
        self.assertTrue(any(row[:3] == ["pr", "edit", "456"] and "--base" in row and "main" in row for row in calls))
        self.assertTrue(any(row[:3] == ["pr", "view", "https://github.com/example/project/pull/123"] for row in calls))
        self.assertTrue(any(row[:3] == ["pr", "list", "--repo"] and "--limit" in row and "1000" in row for row in calls))

    def _live_without_pr(self, stage="report_rollover"):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = self.merge_ready(json.loads(self.data.read_text()))
        doc["tracking"].pop("pull_request", None)
        doc["tracking"]["workflow"] = {"stage": stage, "updated_at": "2026-11-14T11:00:00Z"}
        contents = json.dumps(doc); self.data.write_text(contents); live.write_text(contents)
        return live

    def test_link_pr_records_the_pull_request_of_a_list_started_before_it(self):
        live = self._live_without_pr()
        url = "https://github.com/example/project/pull/123"
        bad = self.call_without_viewer("link-pr", live, "--pr-url", "https://example.com/not-a-pr")
        self.assertNotEqual(bad.returncode, 0)
        self.assertNotIn("pull_request", json.loads(live.read_text())["tracking"])
        linked = self.call_without_viewer("link-pr", live, "--pr-url", url)
        self.assertEqual(linked.returncode, 0, linked.stderr)
        self.assertEqual(json.loads(live.read_text())["tracking"]["pull_request"]["url"], url)
        self.assertEqual(json.loads(live.read_text())["tracking"]["pull_request"]["label"], "PR #123")
        again = self.call_without_viewer("link-pr", live, "--pr-url", url)
        self.assertEqual(again.returncode, 0, again.stderr)
        other = self.call_without_viewer("link-pr", live, "--pr-url", "https://github.com/example/project/pull/999")
        self.assertNotEqual(other.returncode, 0)
        self.assertIn("already links", other.stderr)
        self.assertEqual(json.loads(live.read_text())["tracking"]["pull_request"]["url"], url)

    def test_merged_pr_url_links_and_records_the_merge_of_a_list_without_a_pr(self):
        live = self._live_without_pr()
        refused = self.call("merged", live)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("bcl link-pr --pr-url URL", refused.stderr)
        result = self.call("merged", live, "--pr-url", "https://github.com/example/project/pull/123",
                           "--merge-commit", "b" * 40, "--merged-at", "2026-11-14T12:00:00Z", "--base-branch", "feature-123")
        self.assertEqual(result.returncode, 0, result.stderr)
        tracking = json.loads(live.read_text())["tracking"]
        self.assertEqual(tracking["workflow"]["stage"], "merged")
        self.assertEqual(tracking["merged"]["commit_sha"], "b" * 40)
        self.assertEqual(tracking["pull_request"]["url"], "https://github.com/example/project/pull/123")

    def test_repair_merged_clears_leftover_running_state_without_retarget_or_viewer(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = self.merge_ready(json.loads(self.data.read_text()))
        doc["tracking"]["workflow"] = {"stage": "report_rollover", "updated_at": "2026-11-14T11:00:00Z"}
        contents = json.dumps(doc); self.data.write_text(contents); live.write_text(contents)
        not_merged = self.call("repair-merged", live)
        self.assertNotEqual(not_merged.returncode, 0)
        self.assertIn("only repairs a list already recorded as merged", not_merged.stderr)
        self.assertEqual(self.call("merged", live).returncode, 0)
        doc = json.loads(live.read_text())
        groups = doc["tracking"].setdefault("plan", {"cycle": 1, "round": 1, "groups": []}).setdefault("groups", [])
        groups += [{"id": f"L{n}", "finding_ids": [], "status": "verified", "phase": "verify",
                    "install": {"status": "running", "started_at": "2026-11-14T10:00:00Z"}} for n in (1, 2)]
        doc["tracking"]["verification_run"] = {"id": "run-left", "run_id": "run-left", "status": "active", "round": 1, "cycle": 1,
                                               "build": "fixture build", "revision": "a" * 40, "installed_at": "2026-11-14T10:00:00Z",
                                               "install_evidence": "fixture install", "started_at": "2026-11-14T10:00:00Z", "checks": {}}
        merged_before = copy.deepcopy(doc["tracking"]["merged"])
        live.write_text(json.dumps(doc))
        self.command_log.write_text("")
        dry = self.call("repair-merged", live, "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        self.assertEqual(json.loads(dry.stdout), {"install_running_cleared": 2, "verification_run_closed": "run-left", "dry_run": True})
        self.assertEqual(json.loads(live.read_text())["tracking"]["verification_run"]["status"], "active")
        repaired = self.call("repair-merged", live)
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertEqual(json.loads(repaired.stdout), {"install_running_cleared": 2, "verification_run_closed": "run-left", "dry_run": False})
        tracking = json.loads(live.read_text())["tracking"]
        self.assertEqual([g["install"]["status"] for g in tracking["plan"]["groups"] if "install" in g], ["complete", "complete"])
        self.assertNotEqual(tracking["verification_run"]["status"], "active")
        self.assertEqual((tracking["workflow"]["stage"], tracking["merged"]), ("merged", merged_before))
        self.assertEqual(json.loads(self.call("repair-merged", live).stdout)["install_running_cleared"], 0)
        self.assertEqual(self.command_log.read_text(), "")
        self.assertFalse(viewer_test_guard.viewer_pids_under([self.root]))

    def test_merged_force_records_reason_when_gate_is_short(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(self.data.read_text())
        doc["tracking"]["workflow"] = {"stage": "report_rollover", "updated_at": "2026-11-14T11:00:00Z"}
        doc["tracking"]["stages_reached"] = ["report_rollover"]
        contents = json.dumps(doc)
        self.data.write_text(contents); live.write_text(contents)
        refused = self.call("merged")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("pass --force with --reason", refused.stderr)
        no_reason = self.call("merged", "--force")
        self.assertNotEqual(no_reason.returncode, 0)
        self.assertIn("merged override requires a one-line nonblank --reason", no_reason.stderr)
        multiline = self.call("merged", "--force", "--reason", "two\nlines")
        self.assertNotEqual(multiline.returncode, 0)
        self.assertEqual(json.loads(live.read_text())["tracking"]["workflow"]["stage"], "report_rollover")
        result = self.call("merged", "--force", "--reason", "gate zeroed by a stopped run")
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(live.read_text())
        self.assertEqual(doc["tracking"]["workflow"]["stage"], "merged")
        override = doc["tracking"]["rollover"]["forced_gate_overrides"][-1]
        self.assertEqual((override["action"], override["reason"]), ("merged", "gate zeroed by a stopped run"))
        self.assertEqual((override["threshold"], override["verified_fixed"] < 16), (16, True))

    def test_report_force_passes_through_to_the_gate(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(self.data.read_text())
        doc["tracking"]["workflow"] = {"stage": "gate", "updated_at": "2026-11-14T11:00:00Z"}
        doc["tracking"]["stages_reached"] = ["introspect"]
        contents = json.dumps(doc)
        self.data.write_text(contents); live.write_text(contents)
        refused = self.call("report")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("pass --force", refused.stderr + refused.stdout)
        result = self.call("report", "--force", "--reason", "test override")
        self.assertEqual(result.returncode, 0, result.stderr)
        doc = json.loads(live.read_text())
        self.assertEqual(doc["tracking"]["workflow"]["stage"], "report_rollover")
        self.assertEqual(doc["tracking"]["rollover"]["forced_gate_overrides"][-1]["action"], "set-stage")

    def test_merged_stops_its_viewer_by_recorded_pid(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = self.merge_ready(json.loads(live.read_text()))
        doc["tracking"]["workflow"] = {"stage": "report_rollover", "updated_at": "2026-11-14T11:00:00Z"}
        live.write_text(json.dumps(doc)); self.data.write_text(json.dumps(doc))
        key, record = "example/project/123", json.loads((self.state / "registry.json").read_text())["example/project/123"]
        record["home"] = str(self.second)
        records = json.loads((self.state / "registry.json").read_text()); records[key] = record
        (self.state / "registry.json").write_text(json.dumps(records))
        path = self.viewer_state_path(live)
        path.write_text(json.dumps({"pid": 87654, "instance": "instance-87654", "data": str(live.resolve()),
                                    "report": str(self.page.resolve())}))
        with patch.object(live_state, "_pid_is_running", return_value=True), \
             patch.object(live_state, "_viewer_process", return_value=True) as verify_process, \
             patch.object(live_state, "_wait_for_pid", return_value=True), \
             patch.object(live_state.os, "kill") as signal_process:
            result = self.call_without_viewer("merged")
        self.assertEqual(result.returncode, 0, result.stderr)
        signal_process.assert_called_once_with(87654, 15)
        verify_process.assert_called_once_with(87654, str(self.page.resolve()))
        self.assertFalse(path.exists())
        self.assertTrue((self.state / "viewers" / "other-list.json").exists())

    def test_merged_leaves_other_list_viewers_running(self):
        other = self.state / "viewers" / "other-list.json"
        before = other.read_bytes()
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = self.merge_ready(json.loads(live.read_text()))
        doc["tracking"]["workflow"] = {"stage": "report_rollover", "updated_at": "2026-11-14T11:00:00Z"}
        live.write_text(json.dumps(doc)); self.data.write_text(json.dumps(doc))
        result = self.call_without_viewer("merged")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(other.read_bytes(), before)

    def test_stop_viewer_ignores_pid_serving_another_list(self):
        key, record = "example/project/123", json.loads((self.state / "registry.json").read_text())["example/project/123"]
        path = self.viewer_state_path(record["live"])
        path.write_text(json.dumps({"pid": 87655, "instance": "instance-87655", "data": record["live"],
                                    "report": str(self.page.resolve())}))
        with patch.object(live_state, "_pid_is_running", return_value=True), \
             patch.object(live_state, "_viewer_process", return_value=False), \
             patch.object(live_state.os, "kill") as signal_process:
            result = self.call_without_viewer("stop-viewer")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot verify viewer PID", result.stderr)
        signal_process.assert_not_called()
        self.assertTrue(path.exists())

    def test_viewer_process_matches_real_arguments_with_spaces(self):
        with tempfile.TemporaryDirectory() as directory:
            reports = Path(directory) / "reports with spaces"
            reports.mkdir()
            report = reports / "list page.html"
            other = reports / "other page.html"
            report.write_text("<html></html>")
            other.write_text("<html></html>")
            proc = subprocess.Popen([sys.executable, str(live_state.SCRIPTS / "serve.py"), str(report), "--port", str(self.viewer_port)],
                                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline and not live_state._viewer_process(proc.pid, report):
                    time.sleep(0.05)
                self.assertTrue(live_state._viewer_process(proc.pid, report))
                self.assertFalse(live_state._viewer_process(proc.pid, other))
            finally:
                viewer_test_guard.stop_viewers(directory, (proc.pid,))
                proc.wait(timeout=5)

    def test_merged_keeps_terminal_data_and_emits_todo_when_retarget_api_fails(self):
        doc = json.loads(self.data.read_text())
        doc["tracking"]["pull_request"]["url"] = "https://origin.example/example/project/pull/123"
        doc = self.merge_ready(doc)
        doc["tracking"]["workflow"] = {"stage": "report_rollover", "updated_at": "2026-11-14T11:00:00Z"}
        contents = (json.dumps(doc, indent=2) + "\n").encode()
        self.data.write_bytes(contents)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        live.write_bytes(contents)
        env = {**self.env, "BCL_FAKE_PR_LIST_FAIL":"1"}
        result = subprocess.run([sys.executable, str(BCL), "--data", str(live), "merged", "--merge-commit", "c" * 40,
                                 "--merged-at", "2026-11-14T12:00:00Z", "--base-branch", "feature-123"],
                                env=env, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("TODO:", result.stderr)
        saved = json.loads(live.read_text())["tracking"]["merged"]
        self.assertEqual(saved["stacked_prs"]["status"], "pending")
        self.assertIn("feature-123", saved["stacked_prs"]["todo"])

    def test_missing_home_worktree_marks_live_unsnapshotted(self):
        registry = self.state / "registry.json"; records = json.loads(registry.read_text())
        record = next(iter(records.values())); record["home"] = str(self.root / "missing-home"); registry.write_text(json.dumps(records))
        second_tracker = self.second / record["snapshot"]
        result = self.call("start", second_tracker, cwd=self.second)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("snapshot home worktree missing", result.stderr)
        live = Path(record["live"])
        self.assertTrue(live.with_suffix(".unsnapshotted").exists())

    def test_missing_capture_fails_and_preserves_recovery_marker(self):
        import render
        record = next(iter(json.loads((self.state / "registry.json").read_text()).values()))
        live = Path(record["live"])
        missing = self.home / Path(record["snapshot"]).parent / "missing.png"
        error = FileNotFoundError(2, "missing capture", str(missing))
        with patch.object(render, "render", side_effect=error):
            with self.assertRaisesRegex(RuntimeError, "snapshot capture missing"):
                live_state.snapshot(record, live)
        self.assertTrue(live.with_suffix(".unsnapshotted").exists())

    def test_viewer_avoids_default_port_reserved_by_another_list(self):
        self.assertEqual(self.call("start").returncode, 0)
        path = self.viewer_state_path()
        state = json.loads(path.read_text())
        record = json.loads((self.state / "registry.json").read_text())["example/project/123"]
        self.assertEqual(json.loads((self.state / "viewers/other-list.json").read_text())["port"], 53366)
        self.assertEqual(state["port"], record["viewer_port"])
        self.assertEqual(state["port"], self.viewer_port)
        self.assertEqual(state["version"], json.loads((PLUGIN / "plugin.json").read_text())["version"])
        self.assertIn("started_at", state)
        self.assertTrue(state["data"].endswith("123.json"))
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", state["port"]), timeout=.2): break
            except OSError: time.sleep(.05)
        else: self.fail("viewer did not bind its recorded loopback port")

    def test_port_probe_propagates_non_occupancy_socket_error(self):
        class FailedSocket:
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def setsockopt(self, *args): pass
            def bind(self, *args): raise OSError(errno.EACCES, "permission denied")

        with patch.object(live_state.socket, "socket", return_value=FailedSocket()):
            with self.assertRaisesRegex(OSError, "permission denied"):
                live_state._port_is_free(53366)

    def test_corrupt_other_viewer_state_is_reported(self):
        state = self.state / "viewers" / "other-list.json"
        state.write_text("{")
        result = self.call("start")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(self.viewer_state_path().exists())

    def test_viewer_restarts_for_version_and_data_path_mismatch(self):
        self.assertEqual(self.call("start").returncode, 0)
        path = self.viewer_state_path()
        state = json.loads(path.read_text()); first_pid = state["pid"]
        state["version"] = "0.1.16"; path.write_text(json.dumps(state))
        result = self.call("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        updated = json.loads(path.read_text()); self.assertNotEqual(updated["pid"], first_pid)
        updated["data"] = "/tmp/wrong.json"; path.write_text(json.dumps(updated))
        corrupted = path.read_bytes()
        result = self.call("status")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot verify viewer ownership", result.stderr)
        self.assertEqual(path.read_bytes(), corrupted)

    def test_viewer_restarts_when_report_path_moves(self):
        self.assertEqual(self.call("start").returncode, 0)
        path = self.viewer_state_path()
        before = json.loads(path.read_text())
        records_path = self.state / "registry.json"
        records = json.loads(records_path.read_text())
        record = records["example/project/123"]
        new_home = self.second
        (new_home / Path(record["html"]).parent).mkdir(parents=True, exist_ok=True)
        (new_home / Path(record["snapshot"]).parent).mkdir(parents=True, exist_ok=True)
        shutil.copy2(self.page, new_home / record["html"])
        shutil.copy2(self.data, new_home / record["snapshot"])
        record["home"] = str(new_home)
        records_path.write_text(json.dumps(records))
        result = self.call("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        after = json.loads(path.read_text())
        self.assertNotEqual(after["pid"], before["pid"])
        self.assertEqual(Path(after["report"]).resolve(), (new_home / record["html"]).resolve())

    def test_collect_start_uses_default_port_when_free(self):
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        self.call("rollover", "--new-pr", "124", "--worktree", "feature-124", "--force", "--reason", "test override")
        records = json.loads((self.state / "registry.json").read_text())
        new_record = records["example/project/124"]
        new_live = Path(new_record["live"])
        (self.state / "viewers" / "other-list.json").unlink()
        binds = []

        class FakeSocket:
            def __init__(self, *args, **kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def setsockopt(self, *args): pass
            def bind(self, address): binds.append(address)

        class FakeResponse:
            status = 204
            def __enter__(self): return self
            def __exit__(self, *args): return False

        real_popen = subprocess.Popen
        def safe_popen(command, *args, **kwargs):
            if len(command) > 1 and str(command[1]).endswith("/serve.py"):
                return SimpleNamespace(pid=87006)
            return real_popen(command, *args, **kwargs)

        with patch.dict(os.environ, self.env), patch.object(live_state, "STATE", self.state), \
             patch.object(live_state.socket, "socket", FakeSocket), \
             patch.object(live_state, "_viewer_responds", return_value=True), \
             patch.object(live_state.urllib.request, "urlopen", return_value=FakeResponse()), \
             patch.object(live_state, "_wait_for_port", return_value=True), \
             patch.object(bcl_entrypoint.subprocess, "Popen", safe_popen), \
             patch.object(live_state, "_viewer_ready", return_value=True), \
             patch.object(sys, "argv", [str(BCL), "--data", str(new_live), "--ids", "ISSUE-01", "start"]):
            bcl_entrypoint.main()

        viewer = json.loads(self.viewer_state_path(new_live).read_text())
        self.assertEqual(viewer["port"], new_record["viewer_port"])
        self.assertEqual(binds, [("127.0.0.1", new_record["viewer_port"])])

    def test_viewer_reuses_recorded_default_port_when_this_list_owns_it(self):
        records = json.loads((self.state / "registry.json").read_text())
        key, record = next(iter(records.items()))
        live = Path(record["live"])
        viewer_path = self.viewer_state_path(live)
        current = json.loads(viewer_path.read_text())
        viewer_path.write_text(json.dumps({"port":record["viewer_port"], "pid":None, "version":"old", "data":str(live)}))
        (self.state / "viewers" / "other-list.json").unlink()
        binds = []
        class FakeSocket:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def setsockopt(self, *args): pass
            def bind(self, address): binds.append(address)
        with patch.object(live_state, "STATE", self.state), patch.object(live_state.socket, "socket", FakeSocket), \
             patch.object(live_state.subprocess, "Popen", return_value=SimpleNamespace(pid=87006)) as popen, \
             patch.object(live_state, "_viewer_ready", return_value=True):
            value = live_state.ensure_viewer(key, record, live.resolve(), "0.1.17")
        self.assertEqual(value["port"], record["viewer_port"])
        self.assertEqual(binds, [("127.0.0.1", record["viewer_port"])])
        self.assertEqual(popen.call_args.args[0][popen.call_args.args[0].index("--port") + 1], str(record["viewer_port"]))

    def test_outdated_running_viewer_releases_owned_default_port_before_restart(self):
        self.assertEqual(self.call("start").returncode, 0)
        records = json.loads((self.state / "registry.json").read_text())
        key, record = next(iter(records.items()))
        live = Path(record["live"]).resolve()
        viewer_path = self.viewer_state_path(live)
        current = json.loads(viewer_path.read_text())
        viewer_path.write_text(json.dumps({"port":record["viewer_port"], "pid":12345, "version":"old", "data":str(live), "instance":"test"}))
        (self.state / "viewers" / "other-list.json").unlink()
        signals, probes, binds = [], [], []

        class FakeSocket:
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def bind(self, address): binds.append(address)
            def getsockname(self): return ("127.0.0.1", 54444)

        def fake_kill(pid, sig): signals.append((pid, sig))
        class FakeResponse:
            status = 204
            def __enter__(self): return self
            def __exit__(self, *args): return False
        def port_is_free(port):
            probes.append(port)
            return len(probes) > 1

        with patch.object(live_state, "STATE", self.state), patch.object(live_state.os, "kill", fake_kill), \
             patch.object(live_state, "_viewer_responds", return_value=True), \
             patch.object(live_state.urllib.request, "urlopen", return_value=FakeResponse()), \
             patch.object(live_state, "_wait_for_port", return_value=True), \
             patch.object(live_state, "_port_is_free", side_effect=port_is_free), \
             patch.object(live_state.socket, "socket", FakeSocket), \
             patch.object(live_state.subprocess, "Popen", return_value=SimpleNamespace(pid=87006)), \
             patch.object(live_state, "_viewer_ready", return_value=True):
            value = live_state.ensure_viewer(key, record, live, "0.1.17")

        self.assertEqual(set(signals), {(12345, 0)})
        self.assertEqual(probes, [record["viewer_port"]])
        self.assertEqual(value["port"], record["viewer_port"])
        self.assertEqual(binds, [])

    def test_viewer_start_failure_is_reported_and_not_recorded(self):
        state = self.state / "viewers/test-1.json"
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"pid": 87006}))
        previous = state.read_bytes()
        live = self.root / "live.json"
        live.write_text("{}")
        page = self.root / "page.html"
        page.write_text("viewer")
        process = SimpleNamespace(pid=99999, poll=lambda: 1)
        def fail_start(*args, **kwargs):
            kwargs["stderr"].write("Traceback (most recent call last):\nOSError: child startup cause\n")
            return process
        with patch.object(live_state, "STATE", self.state), \
             patch.object(live_state, "report_paths", return_value=(page, self.root)), \
             patch.object(live_state, "_port_is_free", return_value=True), \
             patch.object(live_state.subprocess, "Popen", side_effect=fail_start), \
             patch.object(live_state, "_viewer_ready", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "(?s)viewer failed to start.*OSError: child startup cause"):
                live_state.ensure_viewer("test/1", {"repo": "test", "id": "1"}, live, "new-version")
        self.assertEqual(state.read_bytes(), previous)

    def test_unresponsive_recorded_viewer_is_not_reported_as_healthy(self):
        records = json.loads((self.state / "registry.json").read_text())
        key, record = next(iter(records.items()))
        state_path = self.viewer_state_path(record["live"])
        state = {"pid": 28743, "port": record["viewer_port"], "version": "old", "instance": "instance", "data": record["live"]}
        state_path.write_text(json.dumps(state))
        previous = state_path.read_bytes()
        with patch.object(live_state, "STATE", self.state), \
             patch.object(live_state.os, "kill") as signal_process, \
             patch.object(live_state, "_viewer_responds", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "cannot verify viewer ownership"):
                live_state.ensure_viewer(key, record, Path(record["live"]), state["version"])
        self.assertTrue(signal_process.called)
        self.assertTrue(all(item == call(state["pid"], 0) for item in signal_process.call_args_list))
        self.assertEqual(state_path.read_bytes(), previous)

    def test_unverified_viewer_is_never_signalled(self):
        records = json.loads((self.state / "registry.json").read_text())
        key, record = next(iter(records.items()))
        state_path = self.viewer_state_path(record["live"])
        state = {"pid": 28743, "port": record["viewer_port"], "version": "old", "instance": "instance", "data": record["live"]}
        state_path.write_text(json.dumps(state))
        previous = state_path.read_bytes()
        with patch.object(live_state, "STATE", self.state), \
             patch.object(live_state.os, "kill") as signal_process, \
             patch.object(live_state, "_viewer_responds", return_value=False):
            with self.assertRaisesRegex(RuntimeError, "cannot verify viewer ownership"):
                live_state.ensure_viewer(key, record, Path(record["live"]), "new-version")
        self.assertTrue(signal_process.called)
        self.assertTrue(all(item == call(state["pid"], 0) for item in signal_process.call_args_list))
        self.assertEqual(state_path.read_bytes(), previous)

    def test_legacy_viewer_is_not_stopped_without_identity(self):
        records = json.loads((self.state / "registry.json").read_text())
        key, record = next(iter(records.items()))
        path = self.viewer_state_path(record["live"])
        state = {"pid": 28743, "port": 53367, "version": "old", "data": record["live"]}
        path.write_text(json.dumps(state))
        unchanged = path.read_bytes()
        with patch.object(live_state, "STATE", self.state), \
             patch.object(live_state.os, "kill") as signal_process, \
             patch.object(live_state.urllib.request, "urlopen") as request:
            with self.assertRaisesRegex(RuntimeError, "cannot verify viewer ownership"):
                live_state.ensure_viewer(key, record, Path(record["live"]), "new-version")
        signal_process.assert_called_once_with(state['pid'], 0)
        request.assert_not_called()
        self.assertEqual(path.read_bytes(), unchanged)

    def test_status_reconciles_legacy_viewer(self):
        self.assertEqual(self.call("start").returncode, 0)
        state = self.viewer_state_path()
        before = json.loads(state.read_text())
        before.pop('instance')
        state.write_text(json.dumps(before))
        result = self.call('status')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot verify viewer ownership", result.stderr)
        self.assertEqual(json.loads(state.read_text()), before)

    def pause_lane(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        script = self.root / "pause-verify.sh"
        script.write_text("#!/bin/sh\nexit 0\n"); script.chmod(0o755)
        plan = self.root / "pause-plan.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"],
            "status": "planned", "verify": {"command": str(script)}}]}))
        self.assertEqual(self.call_without_viewer("plan", "--plan", str(plan), "--ids", "ISSUE-01").returncode, 0)
        return Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])

    def pause_job(self, child, live=None):
        return subprocess.run([sys.executable, str(BCL), "--data", str(live or self.data), "--ids", "ISSUE-01",
            "--phase", "fix", "job", "--", sys.executable, "-c", child], env=self.env, capture_output=True, text=True)

    def test_pause_and_resume_repeat_without_rewriting_the_live_tracker(self):
        live = self.pause_lane()
        first = self.call_without_viewer("pause", "--reason", "maintenance", "--now", "2026-11-22T10:00:00Z")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn('"paused": true', first.stdout)
        stored = json.loads(live.read_text())["tracking"]["workflow"]["paused"]
        self.assertEqual(stored, {"reason": "maintenance", "at": "2026-11-22T10:00:00Z"})
        before, before_mtime = live.read_bytes(), live.stat().st_mtime_ns
        again = self.call_without_viewer("pause", "--reason", " maintenance ", "--now", "2026-11-22T11:00:00Z")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already paused", again.stdout)
        self.assertEqual(live.read_bytes(), before)
        self.assertEqual(live.stat().st_mtime_ns, before_mtime)
        changed = self.call_without_viewer("pause", "--reason", "release freeze", "--now", "2026-11-22T12:00:00Z")
        self.assertEqual(changed.returncode, 0, changed.stderr)
        self.assertEqual(json.loads(live.read_text())["tracking"]["workflow"]["paused"],
                         {"reason": "release freeze", "at": "2026-11-22T12:00:00Z"})
        resumed = self.call_without_viewer("resume")
        self.assertEqual(resumed.returncode, 0, resumed.stderr)
        self.assertIn('"paused": false', resumed.stdout)
        self.assertNotIn("paused", json.loads(live.read_text())["tracking"]["workflow"])
        before, before_mtime = live.read_bytes(), live.stat().st_mtime_ns
        again = self.call_without_viewer("resume")
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("not paused", again.stdout)
        self.assertEqual(live.read_bytes(), before)
        self.assertEqual(live.stat().st_mtime_ns, before_mtime)

    def test_pause_requires_a_nonblank_reason_and_leaves_the_tracker(self):
        live = self.pause_lane()
        before, before_mtime = live.read_bytes(), live.stat().st_mtime_ns
        for extra in ((), ("--reason", "   ")):
            with self.subTest(extra=extra):
                result = self.call_without_viewer("pause", *extra)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("--reason", result.stderr)
                self.assertEqual(live.read_bytes(), before)
                self.assertEqual(live.stat().st_mtime_ns, before_mtime)
                self.assertNotIn("paused", json.loads(live.read_text())["tracking"].get("workflow", {}))

    def test_pause_survives_a_same_round_workflow_replacement(self):
        live = self.pause_lane()
        self.assertEqual(self.call_without_viewer("pause", "--reason", "maintenance").returncode, 0)
        manager = PLUGIN / "skills/batched-change-list/scripts/manage_findings.py"
        result = subprocess.run([sys.executable, str(manager), "batch", str(live), "-", "--render", str(self.page)],
            input=json.dumps([{"action": "set-stage", "stage": "review"}]), text=True, capture_output=True, env=self.env)
        self.assertEqual(result.returncode, 0, result.stderr)
        workflow = json.loads(live.read_text())["tracking"]["workflow"]
        self.assertEqual(workflow["stage"], "review")
        self.assertEqual(workflow["paused"]["reason"], "maintenance")

    def test_pause_while_a_job_runs_keeps_its_receipt_and_lets_it_finish(self):
        live = self.pause_lane()
        marker = self.root / "running-marker"
        release = self.root / "release-running-child"
        child = (f"import time\nfrom pathlib import Path\n"
                 f"while not Path({str(release)!r}).exists():\n    time.sleep(0.02)\n"
                 f"Path({str(marker)!r}).write_text('done')\n")
        process = subprocess.Popen([sys.executable, str(BCL), "--data", str(self.data), "--ids", "ISSUE-01",
            "--phase", "fix", "job", "--", sys.executable, "-c", child], env=self.env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 15
            receipt = None
            while time.monotonic() < deadline:
                try:
                    receipt = json.loads(self.data.read_text())["tracking"]["plan"]["groups"][0]["codex"].get("job")
                except (OSError, ValueError, KeyError, IndexError):
                    receipt = None
                if isinstance(receipt, dict) and isinstance(receipt.get("pid"), int):
                    break
                time.sleep(0.05)
            self.assertIsInstance(receipt, dict)
            self.assertIsInstance(receipt.get("pid"), int)
            self.assertNotIn("exit_code", receipt)
            job_id, pid = receipt["id"], receipt["pid"]
            paused = self.call_without_viewer("pause", "--reason", "maintenance")
            self.assertEqual(paused.returncode, 0, paused.stderr)
            stored = json.loads(live.read_text())
            self.assertEqual(stored["tracking"]["workflow"]["paused"]["reason"], "maintenance")
            running = stored["tracking"]["plan"]["groups"][0]["codex"]["job"]
            self.assertEqual((running["id"], running["pid"]), (job_id, pid))
            self.assertNotIn("exit_code", running)
            release.write_text("go")
            _, stderr = process.communicate(timeout=30)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertTrue(marker.exists())
            finished = json.loads(live.read_text())
            receipt = finished["tracking"]["plan"]["groups"][0]["codex"]["job"]
            self.assertEqual((receipt["id"], receipt["pid"], receipt["exit_code"]), (job_id, pid, 0))
            self.assertEqual(finished["tracking"]["workflow"]["paused"]["reason"], "maintenance")
        finally:
            if process.poll() is None:
                process.kill(); process.wait()

    def test_paused_lane_refuses_a_new_job_until_resume(self):
        live = self.pause_lane()
        self.assertEqual(self.call_without_viewer("pause", "--reason", "maintenance").returncode, 0)
        before = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        self.assertNotIn("job", before.get("codex") or {})
        marker = self.root / "paused-child-marker"
        child = f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\n"
        refused = self.pause_job(child)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("round paused; run bcl resume", refused.stderr)
        self.assertFalse(marker.exists())
        self.assertEqual(json.loads(live.read_text())["tracking"]["plan"]["groups"][0], before)
        self.assertEqual(self.call_without_viewer("resume").returncode, 0)
        ran = self.pause_job(child)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        self.assertTrue(marker.exists())
        self.assertNotIn("paused", json.loads(live.read_text())["tracking"]["workflow"])

    def test_paused_round_refuses_only_work_starting_stages(self):
        self.pause_lane()
        self.assertEqual(self.call_without_viewer("pause", "--reason", "maintenance").returncode, 0)
        install = self.call_without_viewer("install", "--ids", "ISSUE-01")
        self.assertNotEqual(install.returncode, 0)
        self.assertIn("round paused; run bcl resume", install.stderr)
        stopped = self.call_without_viewer("stop-viewer")
        self.assertNotIn("round paused", stopped.stderr)

    def _definition_copy(self, group, members):
        """Copy the package under test, change one lane group, return the copy's bcl."""
        copy_root = self.root / "pkg"
        shutil.copytree(BCL.parent.parent, copy_root, ignore=shutil.ignore_patterns("__pycache__", ".build"))
        definition = copy_root / "skills/batched-change-list/scripts/workflow_definition.json"
        data = json.loads(definition.read_text())
        data["lane"]["groups"][group] = members
        definition.write_text(json.dumps(data, indent=2))
        return copy_root / "bin/bcl"

    def _run_bcl(self, bcl, *args):
        return subprocess.run([sys.executable, str(bcl), "--data", str(self.data), *map(str, args)],
                              env=self.env, capture_output=True, text=True)

    def test_definition_controls_manager(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        data = json.loads(live.read_text())
        extra = [dict(data["findings"][0], id=f"ISSUE-X{index}") for index in range(5)]
        data["findings"].extend(extra); live.write_text(json.dumps(data)); self.data.write_text(json.dumps(data))
        plan = self.root / "five.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "status": "planned",
            "finding_ids": [item["id"] for item in extra]}]}))
        refused = self._run_bcl(BCL, "--plan", plan, "--ids", extra[0]["id"], "plan")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("cap a parallel fix group", refused.stderr)
        released = sorted(__import__("workflow_definition").LANE["groups"]["released"] | {"planned"})
        accepted = self._run_bcl(self._definition_copy("released", released), "--plan", plan, "--ids", extra[0]["id"], "plan")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)
        self.assertEqual(len(json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["finding_ids"]), 5)

    def test_definition_controls_release_check_open_group(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        data = json.loads(live.read_text())
        data.setdefault("tracking", {})["plan"] = {"round": 1, "groups": [
            {"id": "A", "finding_ids": ["ISSUE-01"], "status": "verifying"}]}
        live.write_text(json.dumps(data)); self.data.write_text(json.dumps(data))
        base = self._run_bcl(BCL, "release-check")
        self.assertEqual(json.loads(base.stdout)["lanes"], [])
        opened = sorted(__import__("workflow_definition").LANE["groups"]["open"] | {"verifying"})
        changed = self._run_bcl(self._definition_copy("open", opened), "release-check")
        self.assertEqual(changed.returncode, 2, changed.stderr)
        self.assertEqual([lane["id"] for lane in json.loads(changed.stdout)["lanes"]], ["A"])

    def _runtime_identity_setup(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        first = self.root / "identity-plan.json"
        first.write_text(json.dumps({"round": 1, "groups": [{"id": "A", "finding_ids": ["ISSUE-01"], "status": "planned"}]}))
        self.assertEqual(self._run_bcl(BCL, "--plan", first, "--ids", "ISSUE-01", "plan").returncode, 0)
        data = json.loads(live.read_text())
        group = data["tracking"]["plan"]["groups"][0]
        group.update(status="review", phase="review")
        group["codex"] = {"fix_status": "passed", "review_status": "passed",
                          "job": {"id": "j1", "phase": "review", "exit_code": 0, "pid": 1}}
        live.write_text(json.dumps(data)); self.data.write_text(json.dumps(data))
        return live

    def _submit_plan(self, groups):
        plan = self.root / "identity-next.json"
        plan.write_text(json.dumps({"round": 1, "groups": groups}))
        return self._run_bcl(BCL, "--plan", plan, "--ids", "ISSUE-01", "plan")

    def test_plan_runtime_identity(self):
        live = self._runtime_identity_setup()
        stored = json.loads(live.read_text())["tracking"]["plan"]
        for claim in ({"failure_history": [{"attempt_id": "x", "counted": True}]}, {"install": {"started_at": "2026-11-18T08:00:00Z"}},
                      {"verify_reruns": [{"reason": "x"}]}, {"codex": {"fix_status": "passed"}}):
            with self.subTest(claim=sorted(claim)):
                result = self._submit_plan([json.loads(json.dumps(stored["groups"][0])),
                                            {"id": "B", "finding_ids": ["ISSUE-02"], "status": "planned", **claim}])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("set-plan cannot claim", result.stderr)
                self.assertEqual(json.loads(live.read_text())["tracking"]["plan"], stored)
        changed = json.loads(json.dumps(stored["groups"][0])); changed["codex"]["review_status"] = "pending"
        result = self._submit_plan([changed])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("set-plan cannot change codex.review_status", result.stderr)
        nulled = json.loads(json.dumps(stored["groups"][0])); nulled["codex"]["job"] = None
        self.assertIn("set-plan cannot change codex.job", self._submit_plan([nulled]).stderr)
        self.assertEqual(json.loads(live.read_text())["tracking"]["plan"], stored)

    def test_plan_runtime_identity_controls(self):
        live = self._runtime_identity_setup()
        stored = json.loads(live.read_text())["tracking"]["plan"]
        self.assertEqual(self._run_bcl(BCL, "--ids", "ISSUE-01", "plan").returncode, 0)
        equal = self._submit_plan([json.loads(json.dumps(stored["groups"][0]))])
        self.assertEqual(equal.returncode, 0, equal.stderr)
        omitted = self._submit_plan([{"id": "A", "finding_ids": ["ISSUE-01"], "status": "review", "phase": "review"},
            {"id": "B", "finding_ids": ["ISSUE-02"], "status": "planned",
             "codex": {"fix_status": "pending", "review_status": "pending", "plan_review_status": "pending"}}])
        self.assertEqual(omitted.returncode, 0, omitted.stderr)
        kept = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["codex"]
        self.assertEqual((kept["fix_status"], kept["review_status"], kept["job"]["id"]), ("passed", "passed", "j1"))
        replaced = self._submit_plan([{"id": "A", "finding_ids": ["ISSUE-02"], "status": "planned"},
                                      {"id": "B", "finding_ids": ["ISSUE-01"], "status": "planned"}])
        self.assertEqual(replaced.returncode, 0, replaced.stderr)
        fresh = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]
        self.assertNotIn("job", fresh.get("codex") or {})
        self.assertNotIn("fix_status", fresh.get("codex") or {})

    def test_plan_refuses_pending_claim_when_existing_protected_value_is_absent(self):
        live = self._runtime_identity_setup()
        data = json.loads(live.read_text())
        group = data["tracking"]["plan"]["groups"][0]
        group.setdefault("codex", {}).pop("fix_status", None)
        live.write_text(json.dumps(data)); self.data.write_text(json.dumps(data))
        before = live.read_bytes()
        result = self._submit_plan([{"id": "A", "finding_ids": ["ISSUE-01"], "status": "review",
                                     "phase": "review", "codex": {"fix_status": "pending"}}])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("set-plan cannot claim completed job state (codex.fix_status)", result.stderr)
        self.assertEqual(live.read_bytes(), before)

    def test_update_plan_group_refuses_pending_claim_when_existing_value_is_absent(self):
        live = self._one_lane()
        before = live.read_bytes()
        result = self._lane_batch(live, [{"action": "update-plan-group", "id": "A",
                                          "patch": {"codex": {"review_status": "pending"}}}])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("update-plan-group cannot claim completed job state (codex.review_status)", result.stderr)
        self.assertEqual(live.read_bytes(), before)

    def test_new_plan_lane_strips_pending_protected_defaults(self):
        live = self._runtime_identity_setup()
        result = self._submit_plan([
            {"id": "A", "finding_ids": ["ISSUE-01"], "status": "review", "phase": "review"},
            {"id": "B", "finding_ids": ["ISSUE-02"], "status": "planned",
             "codex": {"fix_status": "pending", "review_status": "pending", "plan_review_status": "pending"}},
        ])
        self.assertEqual(result.returncode, 0, result.stderr)
        new_lane = next(group for group in json.loads(live.read_text())["tracking"]["plan"]["groups"] if group["id"] == "B")
        for field in ("fix_status", "review_status", "plan_review_status"):
            self.assertNotIn(field, new_lane.get("codex") or {})

    def _lane_copy(self, mutate):
        """Copy the package under test, let mutate change its lane table, return the copy's root."""
        copy_root = self.root / "lanepkg"
        shutil.copytree(BCL.parent.parent, copy_root, ignore=shutil.ignore_patterns("__pycache__", ".build"))
        definition = copy_root / "skills/batched-change-list/scripts/workflow_definition.json"
        data = json.loads(definition.read_text()); mutate(data["lane"])
        definition.write_text(json.dumps(data, indent=2))
        return copy_root

    def _lane_batch(self, live, operations, root=None):
        manager = (root or PLUGIN) / "skills/batched-change-list/scripts/manage_findings.py"
        return subprocess.run([sys.executable, str(manager), "batch", str(live), "-", "--render", str(self.page)],
                              input=json.dumps(operations), text=True, capture_output=True, env=self.env)

    def test_bcl180_blocked_lane_move_to_verifying_remains_refused(self):
        live, command = self._lane_ready()
        marker = self.root / "lane-ran"
        (self.root / "lane.py").write_text(f"from pathlib import Path; Path({str(marker)!r}).touch()\n")
        document = json.loads(live.read_text())
        document["tracking"]["plan"]["groups"][0].update(status="blocked", phase="verify")
        live.write_text(json.dumps(document)); self.data.write_text(json.dumps(document))
        baseline = self._run_bcl(BCL, "verify", "--ids", "ISSUE-01", "--then", command)
        self.assertNotEqual(baseline.returncode, 0)
        self.assertIn("verify cannot start a blocked, failed, or parked lane", baseline.stderr)
        self.assertFalse(marker.exists())
        root = self._lane_copy(lambda lane: lane["groups"]["verify_refused"].remove("blocked"))
        changed = self._run_bcl(root / "bin/bcl", "verify", "--ids", "ISSUE-01", "--then", command)
        self.assertNotEqual(changed.returncode, 0)
        self.assertIn("cannot move from blocked to verifying", changed.stderr)
        self.assertFalse(marker.exists())

    def test_one_dependency_group_controls_validation_and_invalidation(self):
        script = ("import json, manage_findings as m\n"
                  "groups=[{'id':'A','finding_ids':['A'],'status':'verified','phase':'verify'},"
                  "{'id':'B','finding_ids':['B'],'status':'running','phase':'fix','depends_on':['A']}]\n"
                  "try:\n"
                  "    waiting=json.loads(json.dumps(groups)); waiting[0]['status']='review'; waiting[0]['phase']='review'\n"
                  "    m.validate_dependencies(waiting, [{'id':'A','status':'in_progress'},{'id':'B','status':'in_progress'}], {})\n"
                  "    print('accepted')\n"
                  "except ValueError as error:\n"
                  "    print('refused' if 'must wait for verified dependencies' in str(error) else 'other:'+str(error).replace(' ','_'))\n"
                  "d={'findings':[{'id':'A','status':'in_progress'},{'id':'B','status':'in_progress'}],"
                  "'tracking':{'round':1,'plan':{'round':1,'groups':json.loads(json.dumps(groups))}}}\n"
                  "p={'findings':[{'id':'A','status':'verified_fixed','verification_refs':['receipt']},{'id':'B','status':'in_progress'}],"
                  "'tracking':{'round':1,'verification_run':{'checks':{'A':{'state':'passed'}}}}}\n"
                  "m.invalidate_dependents(d,p)\n"
                  "print(d['tracking']['plan']['groups'][1]['status'])\n")
        def decisions(root):
            scripts = root / "skills/batched-change-list/scripts"
            run = subprocess.run([sys.executable, "-c", script], cwd=scripts, env={**self.env, "PYTHONPATH": str(scripts)},
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            return run.stdout.split()
        self.assertEqual(decisions(PLUGIN), ["refused", "blocked"])
        self.assertEqual(decisions(self._lane_copy(lambda lane: lane["groups"]["dependency"].remove("running"))), ["accepted", "running"])

    def _one_lane(self):
        live = self._runtime_identity_setup()
        data = json.loads(live.read_text())
        data["tracking"]["plan"]["groups"][0].update(status="planned", phase="fix", codex={})
        live.write_text(json.dumps(data)); self.data.write_text(json.dumps(data))
        return live

    def test_lane_table_refuses_moves_it_does_not_declare(self):
        live = self._one_lane()
        parked = self._lane_batch(live, [{"action": "update-plan-group", "id": "A", "patch": {"status": "deferred", "parked_to": 2}}])
        self.assertEqual(parked.returncode, 0, parked.stderr)
        stored = live.read_bytes()
        jump = [{"action": "update-plan-group", "id": "A", "patch": {"status": "verifying", "phase": "verify"}}]
        refused = self._lane_batch(live, jump)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("lane A cannot move from parked to verifying", refused.stderr)
        self.assertEqual(live.read_bytes(), stored)
        widened = self._lane_copy(lambda lane: lane["moves"]["parked"].append("verifying"))
        allowed = self._lane_batch(live, jump, widened)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)
        self.assertEqual(json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["status"], "verifying")

    def test_plan_writes_refuse_runtime_fields_the_table_does_not_declare(self):
        live = self._runtime_identity_setup()
        stored = json.loads(live.read_text())["tracking"]["plan"]
        for extra in ({"codex": {**stored["groups"][0]["codex"], "exit_code": 0}}, {"attempts": 3}):
            with self.subTest(extra=sorted(extra)):
                result = self._submit_plan([{**json.loads(json.dumps(stored["groups"][0])), **extra}])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("cannot write undeclared runtime field", result.stderr)
                self.assertEqual(json.loads(live.read_text())["tracking"]["plan"], stored)
        resubmit = self._run_bcl(BCL, "--ids", "ISSUE-01", "plan")
        self.assertEqual(resubmit.returncode, 0, resubmit.stderr)
        declared = self._lane_copy(lambda lane: lane["plan_fields"].append("attempts"))
        plan = self.root / "declared.json"
        plan.write_text(json.dumps({"round": 1, "groups": [{**json.loads(json.dumps(stored["groups"][0])), "attempts": 3}]}))
        accepted = self._run_bcl(declared / "bin/bcl", "--plan", plan, "--ids", "ISSUE-01", "plan")
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

    def test_update_plan_group_guards_declared_runtime_paths(self):
        live = self._runtime_identity_setup()
        stored = live.read_bytes()
        for patch in ({"presuite": {"status": "passed"}}, {"codex": {"review_status": "pending"}},
                      {"codex": {"tool_fault_streak": 0}}, {"finding_ids": ["ISSUE-02"]}):
            with self.subTest(patch=patch):
                refused = self._lane_batch(live, [{"action": "update-plan-group", "id": "A", "patch": patch}])
                self.assertNotEqual(refused.returncode, 0)
                self.assertEqual(live.read_bytes(), stored)
        session = self._lane_batch(live, [{"action": "update-plan-group", "id": "A", "patch": {"codex": {"implementer_session": "s2"}}}])
        self.assertEqual(session.returncode, 0, session.stderr)
        codex = json.loads(live.read_text())["tracking"]["plan"]["groups"][0]["codex"]
        self.assertEqual((codex["implementer_session"], codex["review_status"], codex["job"]["id"]), ("s2", "passed", "j1"))

    def test_unknown_stage_is_rejected_before_viewer_state_is_read(self):
        viewers = self.state / "viewers"
        viewers.mkdir(parents=True, exist_ok=True)
        for path in viewers.glob("*.json"):
            path.write_text("{not-json")
        (viewers / "damaged.json").write_text("{not-json")
        for stage in ("sync-main", "review", "resort-failures", "not-a-command"):
            result = self.call(stage)
            combined = (result.stderr or "") + (result.stdout or "")
            self.assertNotEqual(result.returncode, 0, combined)
            self.assertIn("unknown stage", combined)
            self.assertNotIn("Traceback", combined)
            self.assertNotIn("JSONDecodeError", combined)

    def test_install_local_ignores_tracker_snapshot_and_page(self):
        repo = self.root / "plugin-home-repo"
        plugin = repo / "plugins/batched-change-list"
        shutil.copytree(PLUGIN, plugin)
        triage = repo / "docs/triage"
        triage.mkdir(parents=True)
        (triage / "pr-123-findings.json").write_text("{}")
        (triage / "pr-123.html").write_text("page")
        self.git(repo, "init", "-q")
        self.git(repo, "config", "user.email", "test@example.com")
        self.git(repo, "config", "user.name", "Test")
        self.git(repo, "add", ".")
        self.git(repo, "commit", "-qm", "fixture")
        (triage / "pr-123-findings.json").write_text('{"dirty": true}')
        (triage / "pr-123.html").write_text("dirty page")
        home = self.root / "install-home-ignore-triage"
        with patch.object(bcl_entrypoint, "HERE", plugin), patch.object(Path, "home", return_value=home), \
             patch.object(sys, "argv", [str(BCL), "install-local"]), contextlib.redirect_stdout(io.StringIO()) as receipt:
            bcl_entrypoint.main()
        self.assertTrue((home / ".agents/plugins/batched-change-list/plugin.json").is_file())
        self.assertIn("bcl install-local: revision", receipt.getvalue())
        (plugin / "plugin.json").write_text(json.dumps({"name": "batched-change-list", "version": "dirty"}))
        stderr = io.StringIO()
        with patch.object(bcl_entrypoint, "HERE", plugin), patch.object(Path, "home", return_value=home), \
             patch.object(sys, "argv", [str(BCL), "install-local"]), contextlib.redirect_stderr(stderr), \
             self.assertRaises(SystemExit) as exit_result:
            bcl_entrypoint.main()
        self.assertNotEqual(exit_result.exception.code, 0)
        self.assertIn("plugin checkout has local changes", stderr.getvalue())

    def test_merge_check_reports_exact_remote_head_and_gate_exclusions_read_only(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(live.read_text())
        for finding in doc["findings"]:
            finding["status"] = "untested"
        doc["findings"][0]["status"] = "verified_fixed"
        retained_id = doc["findings"][1]["id"]
        doc["findings"][1]["status"] = "verified_fixed"
        issue_id = doc["findings"][0]["id"]
        doc["tracking"]["rollover"] = {"excluded_ids": [issue_id]}
        doc["tracking"]["verification_run"] = {"checks": {retained_id: {
            "state": "inconclusive", "evidence": "This issue was not in the current verify wave."}}}
        live.write_text(json.dumps(doc))
        before = live.read_bytes()
        remote = {"provider": "origin", "state": "open", "head": "a" * 40,
                  "ci_passing": True, "mergeable": True}
        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote):
            result = self.call_without_viewer("merge-check", live)
        self.assertEqual(result.returncode, 0, result.stderr)
        summary = json.loads(result.stdout)
        self.assertEqual(summary["remote"]["head"], "a" * 40)
        self.assertEqual(summary["verified_exclusions"][issue_id], "excluded_by_rollover")
        self.assertNotIn(issue_id, summary["pending_ids"])
        self.assertNotIn(retained_id, summary["verified_exclusions"])
        self.assertEqual(summary["gates"]["merge"]["fixed"], 1)
        self.assertEqual(summary["next_action"], "resolve_bcl_gates")
        self.assertEqual(live.read_bytes(), before)
        self.assertNotIn("plan", summary)

    def test_merge_check_remote_drops_origin_check_output(self):
        response = {"status": "open", "headSha": "a" * 40,
                    "mergeability": {"mergeable": True, "ciPassing": True, "ciState": {"log": "x" * 100_000}}}
        with patch.object(live_state, "repo_id", return_value="example/project"), \
                patch.object(bcl_entrypoint.subprocess, "run", return_value=SimpleNamespace(stdout=json.dumps(response))):
            result = bcl_entrypoint._merge_check_remote("https://cursor.com/codebase/example/project/pull/123", self.home)
        self.assertEqual(result, {"provider": "origin", "state": "open", "head": "a" * 40,
                                  "ci_passing": True, "mergeable": True})

    def test_release_check_does_not_rewrite_the_live_tracker(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        before = live.read_bytes()
        mtime = live.stat().st_mtime_ns
        result = self.call("release-check")
        self.assertIn(result.returncode, (0, 2), result.stderr)
        self.assertEqual(live.read_bytes(), before)
        self.assertEqual(live.stat().st_mtime_ns, mtime)


    def test_hotfix_records_a_one_lane_mini_round(self):
        self.assertEqual(self.call_without_viewer("start").returncode, 0)
        result = self.call_without_viewer("hotfix", "--ids", "ISSUE-01", "--by", "Guru",
                                          "--reason", "tool bug on the release path")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["approver"], "Guru")
        self.assertEqual(payload["reason"], "tool bug on the release path")
        self.assertTrue(payload["mini_round"])
        self.assertIn("clear", payload["release_check"])
        saved = json.loads(self.data.read_text())
        group = saved["tracking"]["plan"]["groups"][-1]
        self.assertEqual(group["finding_ids"], ["ISSUE-01"])
        self.assertEqual(group["hotfix"]["approver"], "Guru")
        missing = self.call_without_viewer("hotfix", "--ids", "ISSUE-01", "--reason", "tool bug")
        self.assertNotEqual(missing.returncode, 0)

    def test_direct_hotfix_admission_pins_head_and_preserves_findings(self):
        started = self.call_without_viewer("start")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.git(self.home, "add", ".")
        self.git(self.home, "commit", "--allow-empty", "-qm", "freeze adopted tracker")
        tracker = json.loads((self.state / "registry.json").read_text())["example/project/123"]
        live = Path(tracker["live"])
        before = json.loads(live.read_text())
        head = live_state.git(self.home, "rev-parse", "HEAD")
        spec_file = self.root / "hotfix.json"
        spec = {"title": "Restore rollover", "base_head": head, "paths": ["plugins/batched-change-list"],
                "reproduction": "fixture: post-merge Collect fails",
                "acceptance": "Run the rollover and Collect fixture",
                "recovery": "Revert the bounded patch",
                "authorization_ref": "owner decision: local fix and validation only"}
        args = ("--hotfix-spec", spec_file, "--reason", "Restore Collect", "--by", "Owner")
        remote = {"state": "open", "head": head}
        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote):
            spec_file.write_text(json.dumps({key: value for key, value in spec.items() if key != "authorization_ref"}))
            self.assertIn("authorization_ref", self.call_without_viewer("hotfix", live, *args).stderr)
            spec_file.write_text(json.dumps(spec))
            outside = self.home / "unrelated.txt"
            outside.write_text("outside scope")
            self.assertIn("outside its declared paths", self.call_without_viewer("hotfix", live, *args).stderr)
            outside.unlink()
            remote["head"] = "a" * 40 if head != "a" * 40 else "b" * 40
            self.assertIn("matching tracker, worktree, and open PR heads",
                          self.call_without_viewer("hotfix", live, *args).stderr)
            self.assertEqual(json.loads(live.read_text()), before)
            remote["head"] = head
            admitted = self.call_without_viewer("hotfix", live, *args)
            self.assertEqual(admitted.returncode, 0, admitted.stderr)
            replay = self.call_without_viewer("hotfix", live, *args)
            self.assertEqual(replay.returncode, 0, replay.stderr)
        receipt = json.loads(admitted.stdout)
        self.assertEqual(json.loads(replay.stdout), receipt)
        after = json.loads(live.read_text())
        self.assertEqual(after["tracking"]["hotfix_history"], [receipt])
        self.assertEqual(receipt["base_head"], head)
        self.assertEqual(receipt["phase"], "planned")
        self.assertEqual(after["findings"], before["findings"])
        self.assertEqual(after["tracking"].get("plan"), before["tracking"].get("plan"))
        self.assertEqual(bcl_entrypoint.manage_findings.check_gate_count.merge_gate_count(after),
                         bcl_entrypoint.manage_findings.check_gate_count.merge_gate_count(before))

        proof = self.root / "proof.json"
        authority = self.root / "authority.json"
        identity = ("--hotfix-id", receipt["id"])
        self.git(self.home, "add", tracker["snapshot"], tracker["html"])
        self.git(self.home, "commit", "-qm", "snapshot admission")
        snapshots_only = live_state.git(self.home, "rev-parse", "HEAD")
        proof_data = {"head": snapshots_only, "verifier": "Reviewer",
                      "focused_ref": "disposable check receipt", "suite_ref": "package suite receipt"}
        proof.write_text(json.dumps(proof_data))
        self.assertIn("requires a committed patch in scope",
                      self.call_without_viewer("hotfix", live, *identity, "--hotfix-proof", proof).stderr)
        changed = self.home / "plugins" / "batched-change-list" / "fix.py"
        changed.parent.mkdir(parents=True)
        for revision in ("first", "second"):
            changed.write_text(f"# {revision}\n")
            self.git(self.home, "add", str(changed))
            self.git(self.home, "commit", "-qm", revision)
            candidate = live_state.git(self.home, "rev-parse", "HEAD")
            proof_data["head"] = candidate
            proof.write_text(json.dumps(proof_data))
            result = self.call_without_viewer("hotfix", live, *identity, "--hotfix-proof", proof)
            self.assertEqual(result.returncode, 0, result.stderr)
            current = json.loads(result.stdout)
            self.assertEqual(current["verification"]["head"], candidate)
            self.assertEqual(current["phase"], "verified")
            self.assertNotIn("authority", current)
            if revision == "first":
                authority.write_text(json.dumps({"head": candidate, "owner": "Owner",
                                                 "decision_ref": "owner approved this exact head",
                                                 "actions": ["merge", "rollover"]}))
                with patch.object(bcl_entrypoint, "_merge_check_remote", return_value={"state": "open", "head": head}):
                    refused = self.call_without_viewer("hotfix", live, *identity, "--hotfix-authority", authority)
                self.assertIn("current remote PR head", refused.stderr)
                with patch.object(bcl_entrypoint, "_merge_check_remote", return_value={"state": "open", "head": candidate}):
                    authorized = self.call_without_viewer("hotfix", live, *identity, "--hotfix-authority", authority)
                self.assertEqual(authorized.returncode, 0, authorized.stderr)
                self.assertEqual(json.loads(authorized.stdout)["phase"], "authorized")
        refused = self.call_without_viewer("hotfix", live, *identity, "--hotfix-authority", authority)
        self.assertIn("match the verified head", refused.stderr)
        outside.write_text("unrelated committed change")
        self.git(self.home, "add", str(outside))
        self.git(self.home, "commit", "-qm", "outside admitted scope")
        proof_data["head"] = live_state.git(self.home, "rev-parse", "HEAD")
        proof.write_text(json.dumps(proof_data))
        refused = self.call_without_viewer("hotfix", live, *identity, "--hotfix-proof", proof)
        self.assertIn("outside its declared paths", refused.stderr)
        self.assertEqual(json.loads(live.read_text())["findings"], before["findings"])

    def test_direct_hotfix_manual_merge_and_rollover_rehearsal(self):
        registry_path = self.state / "registry.json"
        source = json.loads(registry_path.read_text())["example/project/123"]
        live = Path(source["live"])
        doc = json.loads(live.read_text())
        stamp = "2026-11-24T12:00:00Z"
        doc["tracking"]["pull_request"]["url"] = "https://cursor.com/codebase/example/project/pull/123"
        doc["findings"][0]["status"] = "in_progress"
        doc["findings"][1]["status"] = "verified_fixed"
        doc["tracking"].update(round=1, cycle=1, stages_reached=["collect", "introspect"],
                               workflow={"stage": "gate", "updated_at": stamp}, introspect={
                                   "result": "Source run reviewed", "at": stamp, "steps": [], "none": [],
                                   "round": 1, "cycle": 1, "sections": {
                                       name: {"none": "Reviewed"} for name in
                                       ("delete", "simplify", "optimize", "automate")}})
        live.write_text(json.dumps(doc))
        self.data.write_text(json.dumps(doc))
        parked = live.parent / "parked.json"
        blocked = {**doc["findings"][0], "id": "PARKED-01", "status": "blocked", "needs": "external device"}
        parked.write_text(json.dumps([blocked]))
        parked_before = parked.read_bytes()

        product = self.home / "check.py"
        product.write_text("assert False\n")
        self.git(self.home, "add", ".")
        self.git(self.home, "commit", "-qm", "reproducible baseline")
        base = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        self.git(self.second, "merge", "--ff-only", base)
        self.assertNotEqual(subprocess.run([sys.executable, str(product)], capture_output=True).returncode, 0)
        spec = self.root / "admission.json"
        spec.write_text(json.dumps({"title": "Restore check", "base_head": base, "paths": ["check.py"],
                                    "reproduction": "check.py exits 1 on the baseline",
                                    "acceptance": "check.py exits 0", "recovery": "Revert check.py",
                                    "authorization_ref": "disposable fixture owner decision"}))
        remote = {"provider": "gh", "state": "open", "head": base, "ci_passing": True, "mergeable": True}
        reason = "fixture owner authorized the threshold override"
        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote):
            admit = self.call_without_viewer("hotfix", live, "--hotfix-spec", spec, "--by", "Owner", "--reason", reason)
        self.assertEqual(admit.returncode, 0, admit.stderr)
        hotfix_id = json.loads(admit.stdout)["id"]
        product.write_text("assert True\n")
        self.git(self.home, "add", "check.py")
        self.git(self.home, "commit", "-qm", "restore check")
        candidate = self.git(self.home, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(subprocess.run([sys.executable, str(product)], capture_output=True).returncode, 0)
        proof = self.root / "manual-proof.json"
        proof.write_text(json.dumps({"head": candidate, "verifier": "fixture reviewer",
                                     "focused_ref": "check.py subprocess exit 0",
                                     "suite_ref": "disposable fixture package has one check"}))
        result = self.call_without_viewer("hotfix", live, "--hotfix-id", hotfix_id, "--hotfix-proof", proof)
        self.assertEqual(result.returncode, 0, result.stderr)
        authority = self.root / "manual-authority.json"
        authority.write_text(json.dumps({"head": candidate, "owner": "Owner", "decision_ref": reason,
                                         "actions": ["merge", "rollover", "override_gate"]}))
        remote["head"] = candidate
        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote):
            result = self.call_without_viewer("hotfix", live, "--hotfix-id", hotfix_id, "--hotfix-authority", authority)
            self.assertEqual(result.returncode, 0, result.stderr)
            preflight = self.call_without_viewer("merge-check", live)
        self.assertEqual(preflight.returncode, 0, preflight.stderr)
        self.assertEqual(json.loads(preflight.stdout)["remote"]["head"], candidate)
        self.assertEqual(json.loads(preflight.stdout)["gates"]["merge"]["fixed"], 1)
        result = self.call_without_viewer("report", live, "--force", "--reason", reason)
        self.assertEqual(result.returncode, 0, result.stderr)

        resume = ("--hotfix-id", hotfix_id, "--hotfix-resume")
        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote), \
                patch.object(bcl_entrypoint, "_resume_call") as merge_call:
            remote["ci_passing"] = False
            refused = self.call_without_viewer("hotfix", live, *resume)
            self.assertIn("passing CI on the authorized head", refused.stderr)
            merge_call.assert_not_called()
            remote["ci_passing"] = True

            def timeout_before_merge(_home, command):
                raise subprocess.TimeoutExpired(command[0], 45)

            merge_call.side_effect = timeout_before_merge
            interrupted_before_merge = self.call_without_viewer("hotfix", live, *resume)
            self.assertIn("timed out", interrupted_before_merge.stderr)
            self.assertEqual(remote["state"], "open")
            authorized = json.loads(live.read_text())["tracking"]["hotfix_history"][-1]
            self.assertEqual(authorized["phase"], "authorized")
            self.assertNotIn("merge", authorized)
            merge_call.assert_called_once()
            merge_call.reset_mock()

            def lose_merge_reply(_home, command):
                self.assertEqual(command[-2:], ["--match-head-commit", candidate])
                self.git(self.second, "merge", "--no-ff", candidate, "-m", "merge exactly the verified hotfix")
                raise subprocess.TimeoutExpired(command[0], 45)

            merge_call.side_effect = lose_merge_reply
            interrupted_merge = self.call_without_viewer("hotfix", live, *resume)
            self.assertIn("timed out", interrupted_merge.stderr)
            self.assertNotIn("merged", json.loads(live.read_text())["tracking"])
            merge_call.assert_called_once()
        merge_sha = self.git(self.second, "rev-parse", "HEAD").stdout.strip()
        self.assertEqual(self.git(self.second, "rev-parse", "HEAD^2").stdout.strip(), candidate)
        remote.update(state="merged", head=base, commit_sha=merge_sha, merged_at=stamp, branch="feature-123")
        merge_args = ("--hotfix-id", hotfix_id, "--force")
        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote):
            stale = self.call_without_viewer("merged", live, *merge_args, "--reason", reason)
            self.assertIn("authority for the verified remote head", stale.stderr)
            remote["head"] = candidate
            unapproved = self.call_without_viewer("merged", live, *merge_args, "--reason", "different reason")
            self.assertIn("requires the recorded owner decision", unapproved.stderr)
            result = self.call_without_viewer("merged", live, *merge_args, "--reason", reason)
            self.assertEqual(result.returncode, 0, result.stderr)
            replay = self.call_without_viewer("merged", live, *merge_args, "--reason", reason)
            self.assertEqual(replay.returncode, 0, replay.stderr)
        saved = json.loads(live.read_text())["tracking"]["hotfix_history"][-1]
        self.assertEqual(saved["phase"], "merged")
        self.assertEqual(saved["merge"]["commit_sha"], merge_sha)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("example/project/124", json.loads(registry_path.read_text()))
        merged_source = live.read_bytes()

        successor_home = self.root / "feature-124"
        self.git(self.second, "worktree", "add", "-qb", "feature-124", str(successor_home), merge_sha)
        rollover = ("--new-pr", "124", "--worktree", "feature-124", "--force", "--reason", reason,
                    "--hotfix-id", hotfix_id)
        destination = {"state": "draft", "head": base}
        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=destination) as lookup:
            drift = self.call_without_viewer("rollover", live, *rollover)
            self.assertIn("must match its remote PR head", drift.stderr)
            self.assertFalse((live.parent / "124.json").exists())
            destination["head"] = merge_sha
            atomic_write = bcl_entrypoint.manage_findings.atomic_write

            def fail_archive(path, *values, **kwargs):
                if Path(path).name == "archive.json":
                    raise OSError("archive unavailable")
                return atomic_write(path, *values, **kwargs)

            with patch.object(bcl_entrypoint.manage_findings, "atomic_write", side_effect=fail_archive):
                interrupted_archive = self.call_without_viewer("rollover", live, *rollover)
            self.assertIn("archive unavailable", interrupted_archive.stderr)
            self.assertFalse((live.parent / "124.json").exists())
            result = self.call_without_viewer("rollover", live, *rollover)
            self.assertEqual(result.returncode, 0, result.stderr)
            lookup.reset_mock()
            duplicate = self.call_without_viewer("rollover", live, *rollover)
            self.assertEqual(duplicate.returncode, 0, duplicate.stderr)
            self.assertEqual(json.loads(duplicate.stdout), json.loads(result.stdout))
            conflict = self.call_without_viewer("rollover", live, "--new-pr", "125", *rollover[2:])
            self.assertIn("already has a different rollover successor", conflict.stderr)
            lookup.assert_not_called()
        registry = json.loads(registry_path.read_text())
        successor = registry["example/project/124"]
        successor_live = Path(successor["live"])
        next_doc = json.loads(successor_live.read_text())
        self.assertEqual(next_doc["tracking"]["rollover"]["source_merge"]["commit_sha"], merge_sha)
        self.assertEqual(next_doc["tracking"]["rollover"]["source_hotfix_id"], hotfix_id)
        self.assertEqual(next_doc["tracking"]["hotfix_history"][-1]["phase"], "rollover_registered")
        self.assertEqual([(r["id"], r["status"]) for r in next_doc["findings"]], [("ISSUE-01", "untested")])
        self.assertEqual(parked.read_bytes(), parked_before)
        self.assertEqual(live.read_bytes(), merged_source)

        def local_call(_home, command):
            self.assertEqual(command[2], "--data")
            result = self.call_without_viewer(command[4], Path(command[3]), *command[5:])
            if result.returncode:
                raise ValueError(result.stderr)
            return result.stdout

        def fail_viewer_start(_home, command):
            if command[-1] == "start":
                raise OSError("viewer publication unavailable")
            return local_call(_home, command)

        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote), \
                patch.object(bcl_entrypoint, "_resume_call", side_effect=fail_viewer_start), \
                patch.object(bcl_entrypoint, "_hotfix_origin_successor") as create:
            interrupted_publish = self.call_without_viewer("hotfix", live, *resume)
            self.assertIn("viewer publication unavailable", interrupted_publish.stderr)
            current = json.loads(successor_live.read_text())["tracking"]["hotfix_history"][-1]
            self.assertEqual(current["phase"], "rollover_registered")
            registry = json.loads(registry_path.read_text())
            self.assertTrue(registry["example/project/124"].get("rollover_pending"))
            self.assertNotIn("example/project/125", registry)
            create.assert_not_called()

        started = self.call("start", successor_live)
        self.assertEqual(started.returncode, 0, started.stderr)
        viewer = json.loads(self.viewer_state_path(successor_live).read_text())
        self.assertEqual(Path(viewer["data"]), successor_live)
        page = (successor_home / successor["html"]).read_text()
        self.assertIn("ISSUE-01", page)
        self.assertIn('aria-label="Hotfix progress"', page)
        self.assertIn("Restore check · Successor registered", page)
        self.assertIn('href="https://cursor.com/codebase/example/project/pull/124">Successor PR', page)

        with patch.object(bcl_entrypoint, "_merge_check_remote", return_value=remote), \
                patch.object(bcl_entrypoint, "_resume_call", side_effect=local_call), \
                patch.object(bcl_entrypoint, "_hotfix_origin_successor") as create:
            with bcl_entrypoint.tracker_lock.exclusive_lock(live.with_suffix(".hotfix-resume.lock")):
                busy = self.call_without_viewer("hotfix", live, *resume)
                self.assertNotEqual(busy.returncode, 0)
            with patch.object(bcl_entrypoint, "urlopen", side_effect=OSError("viewer temporarily unavailable")):
                interrupted = self.call_without_viewer("hotfix", live, *resume)
            self.assertIn("viewer temporarily unavailable", interrupted.stderr)
            current = json.loads(successor_live.read_text())["tracking"]["hotfix_history"][-1]
            self.assertEqual(current["phase"], "rollover_registered")
            completed = self.call_without_viewer("hotfix", live, *resume)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(json.loads(completed.stdout)["phase"], "complete")
            replay = self.call_without_viewer("hotfix", live, *resume)
            self.assertEqual(json.loads(replay.stdout), json.loads(completed.stdout))
            create.assert_not_called()
        self.assertEqual(json.loads(successor_live.read_text())["tracking"]["hotfix_history"][-1]["phase"], "complete")
        self.assertEqual(parked.read_bytes(), parked_before)

    def test_hotfix_successor_reconciles_lost_create_reply(self):
        candidate = "b" * 40
        branch = f"hotfix-after-123-{candidate[:12]}"
        rows = [{"number": 124, "headRef": branch, "baseRef": "main", "status": "draft", "headSha": candidate}]
        commands = []
        remote_rows = []

        def forge(_home, command):
            commands.append(command)
            if command[:3] == ["origin", "pr", "create"]:
                remote_rows.extend(rows)
                raise subprocess.TimeoutExpired(command[0], 45)
            return json.dumps(remote_rows) if command[:3] == ["origin", "pr", "list"] else ""

        with patch.object(live_state, "rollover_home", return_value=self.home), \
                patch.object(live_state, "repo_id", return_value="example/project"), \
                patch.object(live_state, "git", side_effect=lambda _home, *args:
                             branch if args[0] == "branch" else candidate), \
                patch.object(bcl_entrypoint, "_resume_call", side_effect=forge):
            record = {"home": str(self.home), "id": "123"}
            with self.assertRaises(subprocess.TimeoutExpired):
                bcl_entrypoint._hotfix_origin_successor(record, candidate)
            self.assertEqual(bcl_entrypoint._hotfix_origin_successor(record, candidate), (124, self.home))
        self.assertEqual(sum(c[:3] == ["origin", "pr", "create"] for c in commands), 1)

    def test_post_merge_introspect_command_records_on_a_fresh_list(self):
        registry_path = self.state / "registry.json"
        registry = json.loads(registry_path.read_text())
        registry["example/project/123"]["rollover_pending"] = True
        registry_path.write_text(json.dumps(registry))
        live = Path(registry["example/project/123"]["live"])
        source_tracking = {
            "round": 1, "cycle": 1, "stages_reached": ["collect", "plan_fix", "review", "install", "verify"],
            "plan": {"round": 1, "cycle": 1, "groups": [
                {"id": "A", "codex": {"implementer_session": "writer", "reviewer_session": "reviewer"},
                 "verify": {"command": "python3 -m unittest test_a.py"}}]},
        }
        (live.parent / "122.json").write_text(json.dumps({"findings": [], "tracking": source_tracking}))
        document = json.loads(live.read_text())
        document["tracking"] = {
            "cycle": 2, "round": 1, "stages_reached": [],
            "workflow": {"stage": "collect", "updated_at": "2026-11-24T12:00:00Z"},
            "rollover": {"source_pr": 122, "source_merge": {"commit_sha": "a" * 40, "merged_at": "2026-11-24T12:00:00Z"}},
            "pull_request": document.get("tracking", {}).get("pull_request") or {"label": "PR #123", "url": "https://github.com/example/project/pull/123"},
        }
        payload = json.dumps(document)
        live.write_text(payload)
        self.data.write_text(payload)
        started = self.call_without_viewer("start")
        self.assertEqual(started.returncode, 0, started.stderr)
        draft_path = self.root / "post-merge-draft.json"
        drafted = self.call_without_viewer("introspect", "--scope", "post_merge", "--draft", str(draft_path))
        self.assertEqual(drafted.returncode, 0, drafted.stderr)
        draft = json.loads(draft_path.read_text())
        self.assertEqual(draft["scope"], "post_merge")
        self.assertTrue(draft["steps"])
        draft["none"] = list(draft["steps"])
        for name, section in list(draft["sections"].items()):
            if "items" in section:
                draft["sections"][name] = {"none": "Reviewed after merge; no further change."}
        # drop keys the recorder does not accept
        record = {"steps": draft["steps"], "none": draft["none"], "sections": draft["sections"]}
        draft_path.write_text(json.dumps(record))
        recorded = self.call_without_viewer("introspect", "--scope", "post_merge", "--sections", str(draft_path))
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        saved = json.loads(live.read_text())
        self.assertEqual(saved["tracking"]["post_merge_introspect"]["scope"], "post_merge")
        self.assertNotIn("introspect", saved["tracking"].get("stages_reached") or [])
        self.assertIsNone(saved["tracking"].get("introspect"))
        self.assertEqual(saved["tracking"]["workflow"]["stage"], "collect")
        started = self.call_without_viewer("start")
        self.assertEqual(started.returncode, 0, started.stderr)

    def test_post_merge_introspect_command_uses_merged_list_after_successor_verify(self):
        live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        source_tracking = {
            "round": 1, "cycle": 1, "stages_reached": ["collect", "plan_fix", "review", "install", "verify"],
            "plan": {"round": 1, "cycle": 1, "groups": [
                {"id": "A", "codex": {"implementer_session": "writer", "reviewer_session": "reviewer"},
                 "verify": {"command": "python3 -m unittest test_merged.py"}}]},
        }
        (live.parent / "122.json").write_text(json.dumps({"findings": [], "tracking": source_tracking}))
        document = json.loads(live.read_text())
        document["tracking"] = {
            "cycle": 2, "round": 1,
            "stages_reached": ["collect", "plan_fix", "review", "install", "verify"],
            "workflow": {"stage": "verify", "updated_at": "2026-11-24T12:00:00Z"},
            "plan": {"cycle": 2, "round": 1, "status": "active", "groups": [
                {"id": "R1", "finding_ids": ["ISSUE-1"], "status": "verified",
                 "codex": {"implementer_session": "new"},
                 "verify": {"command": "python3 -m unittest test_successor.py"}}]},
            "rollover": {"source_pr": 122, "source_merge": {"commit_sha": "a" * 40, "merged_at": "2026-11-24T12:00:00Z"}},
            "pull_request": document.get("tracking", {}).get("pull_request") or {"label": "PR #123", "url": "https://github.com/example/project/pull/123"},
        }
        payload = json.dumps(document)
        live.write_text(payload)
        self.data.write_text(payload)
        draft_path = self.root / "post-merge-after-verify.json"
        drafted = self.call_without_viewer("introspect", "--scope", "post_merge", "--draft", str(draft_path))
        self.assertEqual(drafted.returncode, 0, drafted.stderr)
        draft = json.loads(draft_path.read_text())
        self.assertTrue(any("test_merged.py" in step for step in draft["steps"]))
        self.assertFalse(any("test_successor.py" in step for step in draft["steps"]))
        draft["none"] = list(draft["steps"])
        for name, section in list(draft["sections"].items()):
            if "items" in section:
                draft["sections"][name] = {"none": "Reviewed after merge; no further change."}
        record = {"steps": draft["steps"], "none": draft["none"], "sections": draft["sections"]}
        draft_path.write_text(json.dumps(record))
        recorded = self.call_without_viewer("introspect", "--scope", "post_merge", "--sections", str(draft_path))
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        saved = json.loads(live.read_text())
        self.assertEqual(saved["tracking"]["post_merge_introspect"]["scope"], "post_merge")
        self.assertNotIn("introspect", saved["tracking"].get("stages_reached") or [])
        self.assertIsNone(saved["tracking"].get("introspect"))
        self.assertEqual(saved["tracking"]["workflow"]["stage"], "verify")
        self.assertEqual(saved["tracking"]["plan"]["status"], "active")
        self.assertEqual(saved["tracking"]["stages_reached"],
                         ["collect", "plan_fix", "review", "install", "verify"])

    def test_sync_closes_findings_from_merged_prs_once(self):
        _record, live = self._live_record()
        document = json.loads(live.read_text())
        document["findings"][0]["agent"] = {
            "name": "Ada", "harness": "cursor", "session": "session-1", "since": "2026-12-02T10:00:00Z"}
        live.write_text(json.dumps(document))
        self.data.write_text(json.dumps(document))
        closing = {
            "number": 200,
            "url": "https://github.com/example/project/pull/200",
            "body": "Closes: ISSUE-01 / DO-9",
            "mergeCommit": {"oid": "b" * 40},
            "mergedAt": "2026-12-02T10:00:00Z",
            "state": "MERGED",
        }
        self.env["BCL_FAKE_PR_LIST"] = json.dumps([closing])
        self.env["BCL_SYNC_MAIN_SHA"] = "c" * 40
        first = self.call_without_viewer("sync")
        self.assertEqual(first.returncode, 0, first.stderr)
        saved = json.loads(live.read_text())
        issue = next(item for item in saved["findings"] if item["id"] == "ISSUE-01")
        self.assertEqual(issue["status"], "verified_fixed")
        self.assertEqual(issue["verification"], "A merged pull request closed this finding.")
        self.assertIn("https://github.com/example/project/pull/200", issue["verification_refs"])
        self.assertEqual(issue["fixed_by"]["commit_sha"], "b" * 40)
        self.assertNotIn("agent", issue)
        self.assertFalse(any(item["id"] == "DO-9" for item in saved["findings"]))
        self.assertEqual(saved["tracking"]["merged"]["commit_sha"], "a" * 40)
        self.assertEqual(saved["tracking"]["workflow"]["stage"], "merged")
        overrides = saved["tracking"]["rollover"]["forced_gate_overrides"]
        self.assertEqual(len(overrides), 1)
        self.assertEqual(overrides[0]["commit_sha"], "a" * 40)
        listed = [json.loads(line) for line in self.command_log.read_text().splitlines() if json.loads(line)[:2] == ["pr", "list"]]
        self.assertEqual(len(listed), 1)
        before = live.read_bytes()
        second = self.call_without_viewer("sync")
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(live.read_bytes(), before)
        listed_again = [json.loads(line) for line in self.command_log.read_text().splitlines() if json.loads(line)[:2] == ["pr", "list"]]
        self.assertEqual(len(listed_again), 1)
        cache = self.state / "sync"
        self.assertTrue(any(cache.glob("*.json")))
        for path in cache.glob("*.json"):
            path.unlink()
        third = self.call_without_viewer("sync")
        self.assertEqual(third.returncode, 0, third.stderr)
        self.assertEqual(live.read_bytes(), before)
        self.assertEqual(len(json.loads(live.read_text())["tracking"]["rollover"]["forced_gate_overrides"]), 1)

    def test_page_load_syncs_the_registered_list(self):
        _record, live = self._live_record()
        closing = {
            "number": 200,
            "url": "https://github.com/example/project/pull/200",
            "body": "Closes: ISSUE-01 / DO-9",
            "mergeCommit": {"oid": "b" * 40},
            "mergedAt": "2026-12-02T10:00:00Z",
            "state": "MERGED",
        }
        self.env["BCL_FAKE_PR_LIST"] = json.dumps([closing])
        self.env["BCL_SYNC_MAIN_SHA"] = "d" * 40
        import serve
        serve._BCL = None
        with patch.object(live_state, "STATE", self.state), patch.dict(os.environ, self.env):
            serve._sync_on_load(live)
        issue = next(item for item in json.loads(live.read_text())["findings"] if item["id"] == "ISSUE-01")
        self.assertEqual(issue["status"], "verified_fixed")
        self.assertIn("https://github.com/example/project/pull/200", issue["verification_refs"])

    def test_record_stores_an_outcome_and_help_lists_it(self):
        listed = subprocess.run([sys.executable, str(BCL), "--help"], env=self.env, capture_output=True, text=True)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertIn("record", listed.stdout)
        self.assertIn("wont-fix", listed.stdout)
        _record, live = self._live_record()
        unknown = self.call_job_without_viewer(
            live, "record", "NEVER-ADDED", "--outcome", "blocked", "--note", "not on the list")
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("finding-not-found", unknown.stderr)
        self.assertIn("manage_findings.py add", unknown.stderr)
        self.assertIn(str(live), unknown.stderr)
        self.assertIn("bcl record NEVER-ADDED", unknown.stderr)
        document = json.loads(live.read_text())
        document["findings"].append({
            "id": "ISSUE-03", "title": "The export button stays disabled", "source": "User reported",
            "status": "untested", "summary": "Export stays disabled.", "impact": "Readers cannot export.",
            "done_when": "Export enables after a selection.", "observed": "The export button never enables.",
            "recommendation": "Enable export after a selection.", "evidence": []})
        document["findings"].append({
            "id": "ISSUE-04", "title": "A printer is offline", "source": "User reported", "status": "untested",
            "summary": "The printer is offline.", "impact": "Printing waits.", "done_when": "The printer is online.",
            "observed": "The printer is offline.", "recommendation": "Wait for the printer.", "evidence": []})
        live.write_text(json.dumps(document))
        self.env.update({"CURSOR_CONVERSATION_ID": "cursor-session", "GROK_SESSION_ID": "grok-session",
                         "GROK_AGENT": "Grok One"})
        started = self.call_without_viewer("start", live, "--ids", "ISSUE-01", "--ids", "ISSUE-04")
        self.assertEqual(started.returncode, 0, started.stderr)
        saved = {item["id"]: item for item in json.loads(live.read_text())["findings"]}
        self.assertEqual(saved["ISSUE-01"]["agent"]["harness"], "grok")
        self.assertEqual(saved["ISSUE-01"]["agent"]["session"], "grok-session")
        self.assertEqual(saved["ISSUE-04"]["agent"]["name"], "Grok One")
        before = live.read_bytes()
        missing = self.call_job_without_viewer(live, "record", "ISSUE-01", "--outcome", "verified")
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("record requires", missing.stderr)
        self.assertEqual(live.read_bytes(), before)
        verified = self.call_job_without_viewer(
            live, "record", "ISSUE-01", "--outcome", "verified", "--note", "The item opens in the installed view")
        self.assertEqual(verified.returncode, 0, verified.stderr)
        issue = next(item for item in json.loads(live.read_text())["findings"] if item["id"] == "ISSUE-01")
        self.assertEqual(issue["status"], "verified_fixed")
        self.assertIn("The item opens in the installed view", issue["verification_refs"])
        self.assertNotIn("agent", issue)
        blocked = self.call_job_without_viewer(
            live, "record", "ISSUE-03", "--outcome", "blocked", "--note", "Waiting on the owner")
        self.assertEqual(blocked.returncode, 0, blocked.stderr)
        issue = next(item for item in json.loads(live.read_text())["findings"] if item["id"] == "ISSUE-03")
        self.assertEqual(issue["status"], "blocked")
        self.assertEqual(issue["needs"], "Waiting on the owner")
        self.assertNotIn("agent", issue)
        declined = self.call_job_without_viewer(
            live, "record", "ISSUE-04", "--outcome", "wont-fix", "--note", "The owner declined this change")
        self.assertEqual(declined.returncode, 0, declined.stderr)
        issue = next(item for item in json.loads(live.read_text())["findings"] if item["id"] == "ISSUE-04")
        self.assertEqual(issue["status"], "closed")
        self.assertEqual(issue["agent"]["harness"], "grok")

    def test_merged_pending_rollover_records_a_verified_outcome_before_rollover(self):
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        old_live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = self.merge_ready(json.loads(old_live.read_text()))
        open_finding = doc["findings"][-1]
        open_finding.update(id="X", status="untested")
        open_finding.pop("verification", None)
        open_finding.pop("verification_refs", None)
        stamp = "2026-11-24T12:00:00Z"
        doc["tracking"].update(merged={"commit_sha": "a" * 40, "merged_at": stamp},
                               workflow={"stage": "merged", "updated_at": stamp})
        contents = (json.dumps(doc, indent=2) + "\n").encode()
        self.data.write_bytes(contents)
        old_live.write_bytes(contents)
        registry = json.loads((self.state / "registry.json").read_text())
        registry["example/project/123"]["rollover_pending"] = True
        (self.state / "registry.json").write_text(json.dumps(registry))
        status = self.call_without_viewer("status", old_live)
        self.assertEqual(status.returncode, 0, status.stderr)
        self.assertEqual(json.loads(status.stdout)["recorded_stage"], "merged")
        self.assertFalse(json.loads(status.stdout)["rollover_gate"]["met"])
        opened = self.call_without_viewer("status", old_live, "--open")
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertIn("X", opened.stdout)
        fetched = subprocess.run(
            [sys.executable, str(bcl_entrypoint.MANAGE), "get", str(old_live), "X"],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(fetched.returncode, 0, fetched.stderr)
        self.assertEqual(json.loads(fetched.stdout)["id"], "X")
        blocked = self.call_without_viewer("plan", old_live)
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn("merged is terminal", blocked.stderr)
        short = self.call_without_viewer(
            "rollover", old_live, "--new-pr", "124", "--worktree", "feature-124")
        self.assertNotEqual(short.returncode, 0)
        self.assertIn("rollover gate not met", short.stderr)
        recorded = self.call_job_without_viewer(
            old_live, "record", "X", "--outcome", "verified", "--note", "t")
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        saved = next(item for item in json.loads(old_live.read_text())["findings"] if item["id"] == "X")
        self.assertEqual(saved["status"], "verified_fixed")
        self.assertIn("t", saved["verification_refs"])
        still_blocked = self.call_without_viewer("plan", old_live)
        self.assertNotEqual(still_blocked.returncode, 0)
        self.assertIn("merged is terminal", still_blocked.stderr)
        rolled = self.call_without_viewer(
            "rollover", old_live, "--new-pr", "124", "--worktree", "feature-124")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertNotIn("rollover gate not met", rolled.stderr)
        registry = json.loads((self.state / "registry.json").read_text())
        self.assertNotIn("rollover_pending", registry["example/project/123"])
        successor = registry["example/project/124"]
        self.assertTrue(successor["rollover_pending"])
        refused = self.call_job_without_viewer(
            Path(successor["live"]), "record", "X", "--outcome", "verified", "--note", "t")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("run bcl start to begin Collect", refused.stderr)

    def test_merged_pending_list_rolls_over_and_keeps_the_viewer_port(self):
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        old_live = Path(json.loads((self.state / "registry.json").read_text())["example/project/123"]["live"])
        doc = json.loads(old_live.read_text())
        stamp = "2026-11-24T12:00:00Z"
        doc["tracking"].update(merged={"commit_sha": "a" * 40, "merged_at": stamp},
                               workflow={"stage": "merged", "updated_at": stamp})
        contents = (json.dumps(doc, indent=2) + "\n").encode()
        self.data.write_bytes(contents)
        old_live.write_bytes(contents)
        before = old_live.read_bytes()
        registry = json.loads((self.state / "registry.json").read_text())
        registry["example/project/123"]["rollover_pending"] = True
        (self.state / "registry.json").write_text(json.dumps(registry))
        refused = self.call_without_viewer("start", old_live)
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("bcl rollover --new-pr N --new-url URL --worktree NAME", refused.stderr)
        rolled = self.call("rollover", "--new-pr", "124", "--new-url", "https://github.com/example/project/pull/124",
                           "--worktree", "feature-124", "--force", "--reason", "test override")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(old_live.read_bytes(), before)
        registry = json.loads((self.state / "registry.json").read_text())
        self.assertNotIn("rollover_pending", registry["example/project/123"])
        new_record = registry["example/project/124"]
        self.assertTrue(new_record["rollover_pending"])
        new_live = Path(new_record["live"])
        viewer = json.loads(self.viewer_state_path(new_live).read_text())
        self.assertEqual(viewer["port"], self.viewer_port)
        self.assertEqual(Path(viewer["data"]).resolve(), new_live.resolve())
        again = self.call_without_viewer(
            "rollover", new_live, "--new-pr", "125", "--new-url", "https://github.com/example/project/pull/125",
            "--worktree", "feature-125", "--force", "--reason", "test override")
        self.assertNotEqual(again.returncode, 0)
        self.assertIn("run bcl start to begin Collect", again.stderr)
        self.env.update({"CURSOR_CONVERSATION_ID": "cursor-session", "GROK_SESSION_ID": "grok-session",
                         "GROK_AGENT": "Grok One"})
        started = self.call("start", old_live, "--ids", "ISSUE-01")
        self.assertEqual(started.returncode, 0, started.stderr)
        registry = json.loads((self.state / "registry.json").read_text())
        self.assertNotIn("rollover_pending", registry["example/project/124"])
        issue = next(item for item in json.loads(new_live.read_text())["findings"] if item["id"] == "ISSUE-01")
        self.assertEqual(issue["agent"]["harness"], "grok")
        self.assertEqual(issue["agent"]["session"], "grok-session")
        self.assertEqual(json.loads(old_live.read_text())["tracking"]["workflow"]["stage"], "merged")

    def test_newest_live_uses_the_highest_list_id_on_the_port(self):
        record, live = self._live_record()
        newer = live.with_name("200.json")
        newer.write_text(live.read_text())
        registry = json.loads((self.state / "registry.json").read_text())
        registry["example/project/200"] = {**record, "id": "200", "live": str(newer)}
        (self.state / "registry.json").write_text(json.dumps(registry))
        with patch.object(live_state, "STATE", self.state):
            self.assertEqual(live_state.newest_live(record["viewer_port"], live).resolve(), newer.resolve())
            self.assertEqual(live_state.newest_live(1, live).resolve(), live.resolve())

    def test_newest_live_prefers_the_active_list_on_the_same_port(self):
        record, live = self._live_record()
        higher = live.with_name("200.json")
        merged = json.loads(live.read_text())
        merged.setdefault("tracking", {})["workflow"] = {"stage": "merged"}
        higher.write_text(json.dumps(merged))
        pending = live.with_name("201.json")
        pending.write_text(live.read_text())
        registry = json.loads((self.state / "registry.json").read_text())
        registry["example/project/200"] = {**record, "id": "200", "live": str(higher)}
        registry["example/project/201"] = {**record, "id": "201", "live": str(pending), "rollover_pending": True}
        (self.state / "registry.json").write_text(json.dumps(registry))
        with patch.object(live_state, "STATE", self.state):
            self.assertEqual(live_state.newest_live(record["viewer_port"], live).resolve(), live.resolve())
        merged_source = json.loads(live.read_text())
        merged_source.setdefault("tracking", {})["workflow"] = {"stage": "merged"}
        live.write_text(json.dumps(merged_source))
        with patch.object(live_state, "STATE", self.state):
            self.assertEqual(live_state.newest_live(record["viewer_port"], live).resolve(), pending.resolve())

    def test_start_adopts_saved_port_then_record_merge_rollover_repoints_viewer(self):
        record, live = self._live_record()
        page, base = live_state.report_paths(record, live)
        metadata = self.state / "viewers" / "adopt.viewer.json"
        metadata.write_text(json.dumps({
            "instance": "adopt-instance", "path": str(live.resolve()),
            "version": "0.1.89", "started": "Dec 3, 2026, 3:00 PM IST",
        }))
        stderr = self.root / "adopt-viewer.log"
        log = stderr.open("ab")
        self.addCleanup(log.close)
        proc = subprocess.Popen(
            [sys.executable, str(live_state.SCRIPTS / "serve.py"), str(page),
             "--port", str(self.viewer_port), "--data", str(live), "--base", str(base),
             "--viewer-metadata", str(metadata)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log, env=self.env)
        def reap():
            try:
                proc.wait()
            except Exception:
                pass
        threading.Thread(target=reap, daemon=True).start()
        def stop_prestarted():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=5)
        self.addCleanup(stop_prestarted)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{self.viewer_port}/__bcl_health", timeout=0.2) as response:
                    if json.load(response).get("pid") == proc.pid:
                        break
            except (OSError, ValueError):
                time.sleep(0.05)
        else:
            self.fail(f"prestarted viewer did not bind: {stderr.read_text() if stderr.exists() else ''}")
        started = self.call("start", "--ids", "ISSUE-01")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertNotIn("occupied", started.stderr)
        state = json.loads(self.viewer_state_path(live).read_text())
        self.assertEqual(state["port"], self.viewer_port)
        self.assertEqual(state["pid"], proc.pid)
        recorded = subprocess.run(
            [sys.executable, str(BCL), "--data", str(self.data), "record", "ISSUE-01",
             "--outcome", "verified", "--note", "adopted the saved port"],
            env=self.env, capture_output=True, text=True)
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        issue = next(item for item in json.loads(live.read_text())["findings"] if item["id"] == "ISSUE-01")
        self.assertEqual(issue["status"], "verified_fixed")
        reported = self.call("report", "--force", "--reason", "ship the adopted list")
        self.assertEqual(reported.returncode, 0, reported.stderr)
        merged = self.call("merged", "--force", "--reason", "close the adopted list")
        self.assertEqual(merged.returncode, 0, merged.stderr)
        self.assertEqual(json.loads(live.read_text())["tracking"]["workflow"]["stage"], "merged")
        self.git(self.home, "worktree", "add", "-qb", "feature-124", str(self.root / "feature-124"))
        rolled = self.call(
            "rollover", "--new-pr", "124", "--new-url", "https://github.com/example/project/pull/124",
            "--worktree", "feature-124", "--force", "--reason", "successor after the adopted list")
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        registry = json.loads((self.state / "registry.json").read_text())
        successor = Path(registry["example/project/124"]["live"])
        viewer = json.loads(self.viewer_state_path(successor).read_text())
        self.assertEqual(viewer["port"], self.viewer_port)
        self.assertEqual(Path(viewer["data"]).resolve(), successor.resolve())
        body = ""
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{self.viewer_port}/", timeout=10) as response:
                    body = response.read().decode("utf-8", "replace")
                if "PR #124" in body:
                    break
            except (OSError, urllib.error.URLError):
                time.sleep(0.05)
        log_path = self.viewer_state_path(successor).with_suffix(".log")
        detail = log_path.read_text() if log_path.exists() else ""
        self.assertIn("PR #124", body, detail[-500:])
        self.assertNotIn("occupied", rolled.stderr)


if __name__ == "__main__": unittest.main()
