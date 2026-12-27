"""Tests for the priority PR automatic review-loop workflow hook."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
ORCH = HERE.parents[1]
sys.path.insert(0, str(ORCH))
import review_loop_hook as hook  # noqa: E402

SHA = "a" * 40
SHA2 = "b" * 40
STATE_REL = Path("orchestrator") / "review_loop_hook_state.json"


class Launcher:
    def __init__(self, pid=None, boom=None):
        self.calls, self.pid, self.boom, self.seen_claim = [], pid, boom, False

    def __call__(self, argv, cwd=None, log_path=None):
        self.calls.append(argv)
        if self.boom:
            raise self.boom
        return {"pid": self.pid if self.pid is not None else os.getpid(), "rc": None, "log": str(log_path)}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.root = Path(self.tmp.name)
        (self.root / "orchestrator").mkdir()
        (self.root / "orchestrator" / "review_loop.py").write_text("# stub\n", encoding="utf-8")
        self.roster = hook.load_roster()
        self.config = hook.load_config()
        self.state_root = self.root / "jobroot"

    def tearDown(self):
        self.tmp.cleanup()

    def pr(self, number=26, sha=SHA, **kw):
        d = {"number": number, "headRefOid": sha, "repo": "SkyLanter/Hermes"}
        d.update(kw)
        return d

    def entry(self, number=26, repo="skylanter/hermes", title="fix"):
        # The real orchestrator entry shape from collect_signals: no head sha.
        return {"num": number, "repo": repo, "title": title, "detail": "details"}

    def state(self):
        return json.loads((self.state_root / STATE_REL).read_text(encoding="utf-8"))


class RosterTests(Base):
    def test_roster_readback_exact(self):
        self.assertEqual(hook.roster_readback(self.roster),
                         ["#12", "#13", "#20", "#24", "#25", "#26", "#27", "#28", "parallel-launch"])

    def test_roster_json_contains_exact_entries(self):
        doc = json.loads((ORCH / "priority_review_roster.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["priority_prs"], [12, 13, 20, 24, 25, 26, 27, 28])
        self.assertEqual(doc["named_streams"], ["parallel-launch"])
        self.assertEqual(len(doc["priority_prs"]) + len(doc["named_streams"]), 9)

    def test_each_priority_pr_matches(self):
        for n in (12, 13, 20, 24, 25, 26, 27, 28):
            self.assertTrue(hook.is_priority_pr(self.pr(n), self.roster), n)
            self.assertTrue(hook.is_priority_pr(self.entry(n), self.roster), n)

    def test_non_priority_pr_does_not_match(self):
        for n in (1, 11, 30, 43, 55):
            self.assertFalse(hook.is_priority_pr(self.pr(n), self.roster), n)

    def test_same_number_in_other_repo_is_not_priority(self):
        self.assertFalse(hook.is_priority_pr(self.pr(26, repo="Other/Repo"), self.roster))
        self.assertFalse(hook.is_priority_pr(self.entry(26, repo="someone/else"), self.roster))
        self.assertTrue(hook.is_priority_pr(self.pr(26, repo="skylanter/hermes"), self.roster))

    def test_parallel_launch_named_stream_matches_branch_and_label_only(self):
        self.assertTrue(hook.is_priority_pr(self.pr(99, headRefName="parallel-launch"), self.roster))
        self.assertTrue(hook.is_priority_pr(self.pr(99, branch="Parallel-Launch"), self.roster))
        self.assertTrue(hook.is_priority_pr(self.pr(99, headRefName="parallel-launch/step-2"), self.roster))
        self.assertTrue(hook.is_priority_pr(self.pr(99, labels=[{"name": "parallel-launch"}]), self.roster))
        self.assertFalse(hook.is_priority_pr(self.pr(99, title="same-pass parallel launch proof"), self.roster))
        self.assertFalse(hook.is_priority_pr(self.pr(99, title="unrelated work", headRefName="other"), self.roster))


class TriggerTests(Base):
    def test_priority_pr_triggers_loop_once_while_alive(self):
        launch = Launcher()
        r1 = hook.on_pr_opened(self.state_root, self.pr(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, now=100)
        r2 = hook.on_pr_opened(self.state_root, self.pr(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, now=101)
        self.assertTrue(r1["triggered"])
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["engine"], "review_loop")
        self.assertEqual(r1["pid"], os.getpid())
        self.assertTrue(r1["log"].endswith("review_loop_hook.log"))
        self.assertEqual(len(launch.calls), 1)
        self.assertEqual(launch.calls[0][1:4], ["orchestrator/review_loop.py", "--pr", "26"])
        self.assertIn("--gh-repo", launch.calls[0])
        self.assertIn("skylanter/hermes", launch.calls[0])
        self.assertFalse(r2["triggered"])
        self.assertEqual(r2["reason"], "already triggered")
        self.assertEqual(len(launch.calls), 1)

    def test_launch_passes_cwd_and_log_path(self):
        seen = {}

        def launcher(argv, cwd=None, log_path=None):
            seen.update(argv=argv, cwd=cwd, log_path=log_path)
            return {"pid": os.getpid(), "rc": None, "log": log_path}

        hook.on_pr_opened(self.state_root, self.pr(26), repo_dir=self.root, roster=self.roster,
                          config=self.config, launcher=launcher)
        self.assertEqual(seen["cwd"], str(self.root))
        self.assertTrue(seen["log_path"].endswith("review_loop_hook.log"))

    def test_non_priority_pr_never_calls_launcher(self):
        launch = Launcher()
        r = hook.on_pr_opened(self.state_root, self.pr(55), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "not priority")
        self.assertEqual(launch.calls, [])

    def test_parallel_launch_pr_triggers(self):
        launch = Launcher()
        r = hook.on_pr_opened(self.state_root, self.pr(77, headRefName="parallel-launch"),
                              repo_dir=self.root, roster=self.roster, config=self.config, launcher=launch)
        self.assertTrue(r["triggered"])
        self.assertEqual(len(launch.calls), 1)

    def test_new_head_sha_triggers_again(self):
        launch = Launcher()
        self.assertTrue(hook.on_pr_opened(self.state_root, self.pr(26, SHA), repo_dir=self.root,
                                          roster=self.roster, config=self.config, launcher=launch)["triggered"])
        self.assertTrue(hook.on_pr_opened(self.state_root, self.pr(26, SHA2), repo_dir=self.root,
                                          roster=self.roster, config=self.config, launcher=launch)["triggered"])
        self.assertEqual(len(launch.calls), 2)
        keys = sorted(self.state()["triggered"])
        self.assertEqual(keys, [hook.state_key("SkyLanter/Hermes", 26, SHA),
                                hook.state_key("SkyLanter/Hermes", 26, SHA2)])

    def test_real_entry_shape_looks_up_head_sha(self):
        launch = Launcher()
        shas = [SHA, SHA2]
        r1 = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, sha_lookup=lambda repo, n: shas.pop(0))
        self.assertTrue(r1["triggered"])
        self.assertEqual(r1["sha"], SHA)
        self.assertEqual(r1["engine"], "review_loop")
        # same entry again: no sha left in stub -> lookup fails -> skipped, no launch
        r2 = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, sha_lookup=lambda repo, n: "")
        self.assertFalse(r2["triggered"])
        self.assertEqual(r2["reason"], "no head sha")
        # the same head with the sha resolved again is already triggered
        r3 = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, sha_lookup=lambda repo, n: SHA)
        self.assertFalse(r3["triggered"])
        self.assertEqual(r3["reason"], "already triggered")
        # a new head triggers again
        r4 = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, sha_lookup=lambda repo, n: SHA2)
        self.assertTrue(r4["triggered"])
        self.assertEqual(len(launch.calls), 2)

    def test_sha_lookup_failure_records_nothing(self):
        launch = Launcher()
        logs = []
        r = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, sha_lookup=lambda repo, n: "",
                              log=logs.append)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "no head sha")
        self.assertFalse((self.state_root / STATE_REL).exists())
        self.assertTrue(any("no head sha" in line for line in logs))

    def test_job_done_path_triggers_once_across_events(self):
        launch = Launcher()
        plan = {"work_id": "W-1", "opened_prs": [self.pr(24, SHA), self.pr(99, SHA, title="unrelated")]}
        r1 = hook.on_job_done(self.state_root, plan, repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, now=50)
        self.assertEqual([x["triggered"] for x in r1], [True, False])
        self.assertEqual(r1[1]["reason"], "not priority")
        self.assertEqual(len(launch.calls), 1)
        again = hook.on_job_done(self.state_root, plan, repo_dir=self.root, roster=self.roster,
                                 config=self.config, launcher=launch, now=51)
        self.assertFalse(again[0]["triggered"])
        self.assertEqual(again[0]["reason"], "already triggered")
        self.assertEqual(len(launch.calls), 1)

    def test_pr_opened_then_job_done_same_pr_calls_once(self):
        launch = Launcher()
        hook.on_pr_opened(self.state_root, self.pr(20, SHA), repo_dir=self.root,
                          roster=self.roster, config=self.config, launcher=launch, now=1)
        hook.on_job_done(self.state_root, {"opened_prs": [self.pr(20, SHA)]}, repo_dir=self.root,
                         roster=self.roster, config=self.config, launcher=launch, now=2)
        self.assertEqual(len(launch.calls), 1)

    def test_disabled_config_skips(self):
        launch = Launcher()
        cfg = dict(self.config, enabled=False)
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=cfg, launcher=launch)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "disabled")
        self.assertEqual(launch.calls, [])

    def test_unknown_event_ignored(self):
        launch = Launcher()
        r = hook.trigger_review_loop(self.pr(12), state_root=self.state_root, repo_dir=self.root,
                                     roster=self.roster, config=self.config, event="chat", launcher=launch)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "event ignored: chat")
        self.assertEqual(launch.calls, [])


class ClaimAndRetryTests(Base):
    def test_claim_is_written_before_launch(self):
        st = self.state_root / STATE_REL

        def launcher(argv, cwd=None, log_path=None):
            doc = json.loads(st.read_text(encoding="utf-8"))
            rec = doc["triggered"][hook.state_key("SkyLanter/Hermes", 12, SHA)]
            self.assertEqual((rec["status"], rec["attempts"]), ("claim", 1))
            return {"pid": os.getpid(), "rc": None, "log": log_path}

        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launcher)
        self.assertTrue(r["triggered"])
        rec = self.state()["triggered"][hook.state_key("SkyLanter/Hermes", 12, SHA)]
        self.assertEqual(rec["status"], "started")
        self.assertEqual(rec["attempts"], 1)

    def test_launch_exception_is_recorded_and_retried(self):
        boom = Launcher(boom=OSError("no python"))
        logs = []
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=boom, log=logs.append)
        self.assertFalse(r["triggered"])
        self.assertIn("error: OSError", r["reason"])
        rec = self.state()["triggered"][hook.state_key("SkyLanter/Hermes", 12, SHA)]
        self.assertEqual(rec["status"], "launch_error")
        self.assertTrue(any("launch_error" in line for line in logs))
        ok = Launcher()
        r2 = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=ok)
        self.assertTrue(r2["triggered"])
        self.assertEqual(r2["reason"], "relaunched (attempt 2)")
        self.assertEqual(len(ok.calls), 1)

    def test_stale_claim_dead_pid_retries_up_to_max(self):
        dead = Launcher(pid=999999)
        r1 = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=dead)
        self.assertTrue(r1["triggered"])
        r2 = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=dead)
        self.assertTrue(r2["triggered"])
        self.assertEqual(r2["reason"], "relaunched (attempt 2)")
        r3 = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=dead)
        self.assertTrue(r3["reason"].startswith("relaunched (attempt 3)"))
        r4 = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=dead)
        self.assertFalse(r4["triggered"])
        self.assertEqual(r4["reason"], "retries exhausted")
        self.assertEqual(len(dead.calls), 3)

    def test_finished_good_rc_never_relaunches(self):
        launch = Launcher()
        r1 = hook.on_pr_opened(self.state_root, self.pr(25), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch)
        Path(hook.launch_result_path(r1["log"])).write_text(json.dumps({"rc": 0, "ended_at": 1}), encoding="utf-8")
        r2 = hook.on_pr_opened(self.state_root, self.pr(25), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch)
        self.assertFalse(r2["triggered"])
        self.assertEqual(r2["reason"], "already triggered")
        self.assertEqual(r2["rc"], 0)
        self.assertEqual(len(launch.calls), 1)

    def test_finished_bad_rc_relaunches(self):
        launch = Launcher()
        r1 = hook.on_pr_opened(self.state_root, self.pr(24), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch)
        Path(hook.launch_result_path(r1["log"])).write_text(json.dumps({"rc": 1, "ended_at": 1}), encoding="utf-8")
        r2 = hook.on_pr_opened(self.state_root, self.pr(24), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch)
        self.assertTrue(r2["triggered"])
        self.assertEqual(r2["reason"], "relaunched (attempt 2)")
        self.assertEqual(len(launch.calls), 2)

    def test_unreadable_state_fails_closed(self):
        sp = self.state_root / STATE_REL
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text("{not json", encoding="utf-8")
        launch = Launcher()
        logs = []
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, log=logs.append)
        self.assertFalse(r["triggered"])
        self.assertTrue(r["reason"].startswith("state unreadable"))
        self.assertEqual(launch.calls, [])
        self.assertTrue(any("unreadable" in line for line in logs))

    def test_detached_launch_returns_at_once(self):
        (self.root / "slow.py").write_text("import time\ntime.sleep(1.5)\n", encoding="utf-8")
        log_path = str(self.root / "detached.log")
        t0 = time.monotonic()
        res = hook._launch_detached([sys.executable, str(self.root / "slow.py")], cwd=str(self.root),
                                    log_path=log_path)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0)
        self.assertTrue(hook._pid_alive(res["pid"]))
        deadline = time.time() + 8
        while time.time() < deadline and hook._read_launch_result(log_path) is None:
            time.sleep(0.1)
        self.assertEqual(hook._read_launch_result(log_path)["rc"], 0)


class CommandResolutionTests(Base):
    def test_falls_back_to_engine_cli_when_runner_missing(self):
        (self.root / "orchestrator" / "review_loop.py").unlink()
        (self.root / "orchestrator" / "pr_review_loop_cli.py").write_text("# stub\n", encoding="utf-8")
        launch = Launcher()
        r = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch)
        self.assertTrue(r["triggered"])
        self.assertEqual(r["engine"], "pr_review_loop_cli")
        argv = launch.calls[0]
        self.assertEqual(argv[1:3], ["orchestrator/pr_review_loop_cli.py", "tick"])
        self.assertIn("--prs", argv)
        self.assertIn("13", argv)
        self.assertIn("--state", argv)

    def test_no_cli_present_skips_without_fake_success_and_logs(self):
        (self.root / "orchestrator" / "review_loop.py").unlink()
        launch = Launcher()
        logs = []
        r = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, log=logs.append)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "no loop cli available")
        self.assertEqual(launch.calls, [])
        self.assertTrue(any("no loop cli available" in line for line in logs))


class CliTests(Base):
    def _wait_result(self, log_path, seconds=8):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if Path(hook.launch_result_path(log_path)).exists():
                return True
            time.sleep(0.1)
        return False

    def test_cli_main_runs_real_loop_script(self):
        marker = self.root / "called.json"
        (self.root / "orchestrator" / "review_loop.py").write_text(
            "import json, sys\n"
            f"open(r'{marker}', 'w').write(json.dumps(sys.argv[1:]))\n"
            "sys.exit(0)\n", encoding="utf-8")
        rc = hook.main(["--event", "pr_opened", "--pr", "27", "--sha", SHA, "--title", "fix",
                        "--repo-dir", str(self.root), "--state-root", str(self.state_root)])
        self.assertEqual(rc, 0)
        log_path = str(self.state_root / "orchestrator" / "review_loop_hook.log")
        self.assertTrue(self._wait_result(log_path))
        called = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(called[:2], ["--pr", "27"])
        # second run is deduped: script not called again for the same head
        marker.unlink()
        rc2 = hook.main(["--event", "pr_opened", "--pr", "27", "--sha", SHA, "--title", "fix",
                         "--repo-dir", str(self.root), "--state-root", str(self.state_root)])
        self.assertEqual(rc2, 0)
        self.assertFalse(marker.exists())
        # a new head runs it again
        rc3 = hook.main(["--event", "pr_opened", "--pr", "27", "--sha", SHA2, "--title", "fix",
                         "--repo-dir", str(self.root), "--state-root", str(self.state_root)])
        self.assertEqual(rc3, 0)
        deadline = time.time() + 5
        while time.time() < deadline and not marker.exists():
            time.sleep(0.1)
        self.assertTrue(marker.exists())

    def test_cli_main_job_done_with_plan_file(self):
        plan = self.root / "plan.json"
        plan.write_text(json.dumps({"opened_prs": [self.pr(28, SHA)]}), encoding="utf-8")
        run_proc = subprocess.run(
            [sys.executable, str(ORCH / "review_loop_hook.py"), "--event", "job_done",
             "--plan-file", str(plan), "--repo-dir", str(self.root), "--state-root", str(self.state_root)],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(run_proc.returncode, 0, run_proc.stderr)
        out = json.loads(run_proc.stdout)
        self.assertTrue(out["ok"])
        self.assertTrue(out["results"][0]["triggered"])
        self._wait_result(out["results"][0]["log"])

    def test_cli_main_rejects_missing_pr(self):
        rc = hook.main(["--event", "pr_opened", "--repo-dir", str(self.root),
                        "--state-root", str(self.state_root)])
        self.assertEqual(rc, 1)


class OrchestratorIntegrationTests(Base):
    def _load_orchestrator(self):
        import types
        added = []
        if "review_gate" not in sys.modules:
            g = types.ModuleType("review_gate")
            g.load_settings = lambda p: {"enabled": False, "reviewers": []}
            g.collect = lambda *a, **k: None
            g.sticky = lambda plan: False
            g.reason = lambda plan: ""
            g.tick = lambda plan, cfg, slot_busy=False, refuse=None, start_review=None: "done"
            g.filter_reports = lambda plan, reports, cfg, name: reports
            g.result_tag = lambda plan, cfg: "result"
            g.status_line = lambda plan: ""
            sys.modules["review_gate"] = g
            added.append("review_gate")
        if "review_runner" not in sys.modules:
            r = types.ModuleType("review_runner")
            r.busy = lambda d: False
            r.unsupported = lambda rv: ""
            r.launch = lambda od, pl, folders: None
            sys.modules["review_runner"] = r
            added.append("review_runner")
        sys.modules.pop("orchestrator", None)
        import orchestrator
        for name in added:
            sys.modules.pop(name, None)
        sys.modules.pop("orchestrator", None)
        return orchestrator

    def _workload(self, pr_number):
        od = self.root / "orchestrator"
        for d in ("inbox", "processed", "plans", "reviews"):
            (od / d).mkdir(parents=True, exist_ok=True)
        queue, results = self.root / "test-queue", self.root / "test-results"
        queue.mkdir(exist_ok=True)
        results.mkdir(exist_ok=True)
        stem = "w1-p1"
        folder = results / ("20261226-000000-" + stem)
        folder.mkdir()
        (folder / "status.json").write_text(json.dumps({"state": "done", "device": "nuc2"}), encoding="utf-8")
        (folder / "brief.md").write_text("# brief\n", encoding="utf-8")
        (folder / "result.md").write_text(
            "Verdict: PASS\nPR opened: https://github.com/SkyLanter/Hermes/pull/%d - roster fix: details\n" % pr_number,
            encoding="utf-8")
        plan = {"work_id": "W-1", "state": "running", "count": 1, "finished": 0,
                "briefs": [{"stem": stem, "piece": "p1", "kind": "coding", "phase": 1, "queued": True}]}
        (od / "plans" / "W-1.json").write_text(json.dumps(plan), encoding="utf-8")
        return od, queue, results

    def _run_advance(self, pr_number, shas=(SHA,)):
        orc = self._load_orchestrator()
        od, queue, results = self._workload(pr_number)
        calls = []
        shas = list(shas)

        def fake_launch(argv, cwd=None, log_path=None):
            calls.append(argv)
            return {"pid": os.getpid(), "rc": None, "log": str(log_path)}

        saved = (hook.resolve_loop_command, hook.lookup_head_sha, hook._launch_detached)
        hook.resolve_loop_command = lambda *a, **k: (["fake-loop", "--pr", "x"], "stub")
        hook.lookup_head_sha = lambda repo, n: shas.pop(0) if shas else ""
        hook._launch_detached = fake_launch
        try:
            orc.advance(od.parent, queue, results, lambda m: None, {"budget": 0})
            orc.advance(od.parent, queue, results, lambda m: None, {"budget": 0})
        finally:
            hook.resolve_loop_command, hook.lookup_head_sha, hook._launch_detached = saved
        return calls

    def test_orchestrator_real_entry_shape_triggers_once(self):
        calls = self._run_advance(26)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "fake-loop")
        self.assertTrue((self.root / "orchestrator" / "review_loop_hook_state.json").exists())
        doc = json.loads((self.root / "orchestrator" / "review_loop_hook_state.json").read_text(encoding="utf-8"))
        self.assertEqual(list(doc["triggered"]), [hook.state_key("SkyLanter/Hermes", 26, SHA)])

    def test_orchestrator_new_head_triggers_again(self):
        calls = self._run_advance(26)
        self.assertEqual(len(calls), 1)
        # a later pr_opened event for the same real entry with a new head triggers again
        saved = (hook.resolve_loop_command, hook._launch_detached, hook.lookup_head_sha)
        seen = []
        hook.resolve_loop_command = lambda *a, **k: (["fake-loop", "--pr", "x"], "stub")
        hook._launch_detached = lambda argv, cwd=None, log_path=None: (seen.append(argv) or
            {"pid": os.getpid(), "rc": None, "log": str(log_path)})
        hook.lookup_head_sha = lambda repo, n: SHA2
        try:
            res = hook.on_pr_opened(self.root, self.entry(26), repo_dir=self.root)
        finally:
            hook.resolve_loop_command, hook._launch_detached, hook.lookup_head_sha = saved
        self.assertTrue(res["triggered"])
        self.assertEqual(res["sha"], SHA2)
        self.assertEqual(len(seen), 1)

    def test_orchestrator_pr_opened_skips_non_priority_pr(self):
        calls = self._run_advance(55)
        self.assertEqual(calls, [])

    def test_orchestrator_foreign_repo_priority_number_skipped(self):
        r = hook.on_pr_opened(self.root, self.entry(26, repo="other/repo"), repo_dir=self.root)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "not priority")


class WiringTests(unittest.TestCase):
    def test_orchestrator_calls_hook_on_both_paths(self):
        src = (ORCH / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("import review_loop_hook", src)
        self.assertIn("review_loop_hook.on_pr_opened(root, new_pr, log=log)", src)
        self.assertIn("review_loop_hook.on_job_done(root, plan, log=log)", src)

    def test_hook_module_imports_and_exports(self):
        for name in ("on_pr_opened", "on_job_done", "trigger_review_loop", "is_priority_pr",
                     "load_roster", "load_config", "roster_readback", "state_key", "lookup_head_sha"):
            self.assertTrue(callable(getattr(hook, name)), name)


if __name__ == "__main__":
    unittest.main()
