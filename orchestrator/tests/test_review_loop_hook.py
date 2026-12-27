"""Tests for the priority PR automatic review-loop workflow hook."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve()
ORCH = HERE.parents[1]
sys.path.insert(0, str(ORCH))
import review_loop_hook as hook  # noqa: E402

SHA = "a" * 40
SHA2 = "b" * 40


class FakeProc:
    def __init__(self, rc=0):
        self.returncode = rc


class Runner:
    def __init__(self, rc=0, boom=None):
        self.calls, self.rc, self.boom = [], rc, boom

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.boom:
            raise self.boom
        return FakeProc(self.rc)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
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

    def test_non_priority_pr_does_not_match(self):
        for n in (1, 11, 30, 43, 55):
            self.assertFalse(hook.is_priority_pr(self.pr(n), self.roster), n)

    def test_parallel_launch_named_stream_matches_branch_label_title(self):
        self.assertTrue(hook.is_priority_pr(self.pr(99, headRefName="parallel-launch"), self.roster))
        self.assertTrue(hook.is_priority_pr(self.pr(99, branch="Parallel-Launch"), self.roster))
        self.assertTrue(hook.is_priority_pr(self.pr(99, labels=[{"name": "parallel-launch"}]), self.roster))
        self.assertTrue(hook.is_priority_pr(self.pr(99, title="same-pass parallel-launch proof"), self.roster))
        self.assertTrue(hook.is_priority_pr(self.pr(99, title="same-pass parallel launch proof"), self.roster))
        self.assertFalse(hook.is_priority_pr(self.pr(99, title="unrelated work", headRefName="other"), self.roster))


class TriggerTests(Base):
    def test_priority_pr_triggers_loop_once(self):
        run = Runner()
        r1 = hook.on_pr_opened(self.state_root, self.pr(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, runner=run, now=100)
        r2 = hook.on_pr_opened(self.state_root, self.pr(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, runner=run, now=101)
        self.assertTrue(r1["triggered"])
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["rc"], 0)
        self.assertEqual(r1["engine"], "review_loop")
        self.assertEqual(len(run.calls), 1)
        self.assertEqual(run.calls[0][0][1:4], ["orchestrator/review_loop.py", "--pr", "26"])
        self.assertIn("--gh-repo", run.calls[0][0])
        self.assertIn("SkyLanter/Hermes", run.calls[0][0])
        self.assertEqual(run.calls[0][1]["cwd"], str(self.root))
        self.assertFalse(r2["triggered"])
        self.assertEqual(r2["reason"], "already triggered")
        self.assertEqual(len(run.calls), 1)

    def test_non_priority_pr_never_calls_runner(self):
        run = Runner()
        r = hook.on_pr_opened(self.state_root, self.pr(55), repo_dir=self.root, roster=self.roster,
                              config=self.config, runner=run)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "not priority")
        self.assertEqual(run.calls, [])

    def test_parallel_launch_pr_triggers(self):
        run = Runner()
        r = hook.on_pr_opened(self.state_root, self.pr(77, headRefName="parallel-launch"),
                              repo_dir=self.root, roster=self.roster, config=self.config, runner=run)
        self.assertTrue(r["triggered"])
        self.assertEqual(len(run.calls), 1)

    def test_new_head_sha_triggers_again(self):
        run = Runner()
        self.assertTrue(hook.on_pr_opened(self.state_root, self.pr(26, SHA), repo_dir=self.root,
                                          roster=self.roster, config=self.config, runner=run)["triggered"])
        self.assertTrue(hook.on_pr_opened(self.state_root, self.pr(26, SHA2), repo_dir=self.root,
                                          roster=self.roster, config=self.config, runner=run)["triggered"])
        self.assertEqual(len(run.calls), 2)
        state = json.loads((self.state_root / "orchestrator" / "review_loop_hook_state.json").read_text("utf-8"))
        self.assertEqual(sorted(state["triggered"]), [f"26:{SHA}", f"26:{SHA2}"])

    def test_job_done_path_triggers_once_across_events(self):
        run = Runner()
        plan = {"work_id": "W-1", "opened_prs": [self.pr(24, SHA), self.pr(99, SHA, title="unrelated")]}
        r1 = hook.on_job_done(self.state_root, plan, repo_dir=self.root, roster=self.roster,
                              config=self.config, runner=run, now=50)
        self.assertEqual([x["triggered"] for x in r1], [True, False])
        self.assertEqual(r1[1]["reason"], "not priority")
        self.assertEqual(len(run.calls), 1)
        # PR-opened already fired for the same head: job_done does not call the CLI again
        again = hook.on_job_done(self.state_root, plan, repo_dir=self.root, roster=self.roster,
                                 config=self.config, runner=run, now=51)
        self.assertFalse(again[0]["triggered"])
        self.assertEqual(again[0]["reason"], "already triggered")
        self.assertEqual(len(run.calls), 1)

    def test_pr_opened_then_job_done_same_pr_calls_once(self):
        run = Runner()
        hook.on_pr_opened(self.state_root, self.pr(20, SHA), repo_dir=self.root,
                          roster=self.roster, config=self.config, runner=run, now=1)
        hook.on_job_done(self.state_root, {"opened_prs": [self.pr(20, SHA)]}, repo_dir=self.root,
                         roster=self.roster, config=self.config, runner=run, now=2)
        self.assertEqual(len(run.calls), 1)

    def test_disabled_config_skips(self):
        run = Runner()
        cfg = dict(self.config, enabled=False)
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=cfg, runner=run)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "disabled")
        self.assertEqual(run.calls, [])

    def test_unknown_event_ignored(self):
        run = Runner()
        r = hook.trigger_review_loop(self.pr(12), state_root=self.state_root, repo_dir=self.root,
                                     roster=self.roster, config=self.config, event="chat", runner=run)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "event ignored: chat")
        self.assertEqual(run.calls, [])

    def test_runner_exception_is_not_recorded(self):
        run = Runner(boom=OSError("no python"))
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, runner=run)
        self.assertFalse(r["triggered"])
        self.assertIn("error: OSError", r["reason"])
        self.assertFalse((self.state_root / "orchestrator" / "review_loop_hook_state.json").exists())

    def test_blocked_exit_code_is_a_successful_trigger(self):
        run = Runner(rc=2)
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, runner=run)
        self.assertTrue(r["triggered"])
        self.assertTrue(r["ok"])

    def test_error_exit_code_is_triggered_but_not_ok(self):
        run = Runner(rc=1)
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, runner=run)
        self.assertTrue(r["triggered"])
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "cli exit 1")


class CommandResolutionTests(Base):
    def test_falls_back_to_engine_cli_when_runner_missing(self):
        (self.root / "orchestrator" / "review_loop.py").unlink()
        (self.root / "orchestrator" / "pr_review_loop_cli.py").write_text("# stub\n", encoding="utf-8")
        run = Runner()
        r = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                              config=self.config, runner=run)
        self.assertTrue(r["triggered"])
        self.assertEqual(r["engine"], "pr_review_loop_cli")
        argv = run.calls[0][0]
        self.assertEqual(argv[1:3], ["orchestrator/pr_review_loop_cli.py", "tick"])
        self.assertIn("--prs", argv)
        self.assertIn("13", argv)
        self.assertIn("--state", argv)

    def test_no_cli_present_skips_without_fake_success(self):
        (self.root / "orchestrator" / "review_loop.py").unlink()
        run = Runner()
        r = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                              config=self.config, runner=run)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "no loop cli available")
        self.assertEqual(run.calls, [])


class CliTests(Base):
    def test_cli_main_runs_real_loop_script(self):
        marker = self.root / "called.json"
        (self.root / "orchestrator" / "review_loop.py").write_text(
            "import json, sys\n"
            f"open(r'{marker}', 'w').write(json.dumps(sys.argv[1:]))\n"
            "sys.exit(0)\n", encoding="utf-8")
        rc = hook.main(["--event", "pr_opened", "--pr", "27", "--sha", SHA, "--title", "fix",
                        "--repo-dir", str(self.root), "--state-root", str(self.state_root)])
        self.assertEqual(rc, 0)
        called = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(called[:2], ["--pr", "27"])
        # second run is deduped: script not called again
        marker.unlink()
        rc2 = hook.main(["--event", "pr_opened", "--pr", "27", "--sha", SHA, "--title", "fix",
                         "--repo-dir", str(self.root), "--state-root", str(self.state_root)])
        self.assertEqual(rc2, 0)
        self.assertFalse(marker.exists())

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

    def _run_advance(self, pr_number):
        orc = self._load_orchestrator()
        od, queue, results = self._workload(pr_number)
        calls = []

        def fake_run(argv, **kw):
            calls.append(argv)
            return FakeProc(0)

        saved = (hook.resolve_loop_command, hook.subprocess.run)
        hook.resolve_loop_command = lambda *a, **k: (["fake-loop", "--pr", "x"], "stub")
        hook.subprocess.run = fake_run
        try:
            orc.advance(od.parent, queue, results, lambda m: None, {"budget": 0})
            orc.advance(od.parent, queue, results, lambda m: None, {"budget": 0})
        finally:
            hook.resolve_loop_command, hook.subprocess.run = saved
        return calls

    def test_orchestrator_pr_opened_triggers_priority_pr_once(self):
        calls = self._run_advance(26)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "fake-loop")

    def test_orchestrator_pr_opened_skips_non_priority_pr(self):
        calls = self._run_advance(55)
        self.assertEqual(calls, [])


class WiringTests(unittest.TestCase):
    def test_orchestrator_calls_hook_on_both_paths(self):
        src = (ORCH / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("import review_loop_hook", src)
        self.assertIn("review_loop_hook.on_pr_opened(root, new_pr, log=log)", src)
        self.assertIn("review_loop_hook.on_job_done(root, plan, log=log)", src)

    def test_hook_module_imports_and_exports(self):
        for name in ("on_pr_opened", "on_job_done", "trigger_review_loop", "is_priority_pr",
                     "load_roster", "load_config", "roster_readback"):
            self.assertTrue(callable(getattr(hook, name)), name)


if __name__ == "__main__":
    unittest.main()
