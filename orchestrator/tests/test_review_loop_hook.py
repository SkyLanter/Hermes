"""Tests for the priority PR automatic review-loop workflow hook."""
import contextlib
import io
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
    def __init__(self, pid=None, boom=None, fail_times=0):
        self.calls, self.pid, self.boom, self.fail_times = [], pid, boom, fail_times
        self.timeouts = []

    def __call__(self, argv, cwd=None, log_path=None, timeout_s=None):
        self.calls.append(argv)
        self.timeouts.append(timeout_s)
        if self.boom and (self.fail_times == 0 or len(self.calls) <= self.fail_times):
            raise self.boom
        if self.fail_times and len(self.calls) <= self.fail_times:
            raise OSError("simulated launch failure")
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
        self.no_info = lambda repo, n: {}

    def tearDown(self):
        self.tmp.cleanup()

    def pr(self, number=26, sha=SHA, **kw):
        d = {"number": number, "headRefOid": sha, "repo": "SkyLanter/Hermes"}
        d.update(kw)
        return d

    def entry(self, number=26, repo="skylanter/hermes", title="fix"):
        # The real orchestrator entry shape from collect_signals: no head sha, no branch.
        return {"num": number, "repo": repo, "title": title, "detail": "details"}

    def state(self):
        return json.loads((self.state_root / STATE_REL).read_text(encoding="utf-8"))

    def rec(self, number=26, sha=SHA, repo="SkyLanter/Hermes"):
        return self.state()["triggered"][hook.state_key(repo, number, sha)]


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
        self.assertTrue(r1["log"].endswith(".log"))
        self.assertEqual(len(launch.calls), 1)
        self.assertEqual(launch.calls[0][1:4], ["orchestrator/review_loop.py", "--pr", "26"])
        self.assertIn("--gh-repo", launch.calls[0])
        self.assertIn("skylanter/hermes", launch.calls[0])
        self.assertEqual(launch.timeouts[0], 1800)
        self.assertFalse(r2["triggered"])
        self.assertEqual(r2["reason"], "already triggered")
        self.assertEqual(len(launch.calls), 1)

    def test_launch_passes_cwd_and_log_path(self):
        seen = {}

        def launcher(argv, cwd=None, log_path=None, timeout_s=None):
            seen.update(argv=argv, cwd=cwd, log_path=log_path, timeout_s=timeout_s)
            return {"pid": os.getpid(), "rc": None, "log": log_path}

        hook.on_pr_opened(self.state_root, self.pr(26), repo_dir=self.root, roster=self.roster,
                          config=self.config, launcher=launcher)
        self.assertEqual(seen["cwd"], str(self.root))
        self.assertTrue(seen["log_path"].endswith(".log"))
        self.assertEqual(seen["timeout_s"], 1800)

    def test_non_priority_pr_never_calls_launcher(self):
        launch = Launcher()
        r = hook.on_pr_opened(self.state_root, self.pr(55), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, info_lookup=self.no_info)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "not priority")
        self.assertEqual(launch.calls, [])

    def test_parallel_launch_pr_triggers(self):
        launch = Launcher()
        r = hook.on_pr_opened(self.state_root, self.pr(77, headRefName="parallel-launch"),
                              repo_dir=self.root, roster=self.roster, config=self.config, launcher=launch)
        self.assertTrue(r["triggered"])
        self.assertEqual(len(launch.calls), 1)

    def test_real_entry_parallel_stream_matches_via_gh_info_lookup(self):
        launch = Launcher()
        seen_lookups = []

        def info_lookup(repo, n):
            seen_lookups.append((repo, n))
            return {"sha": SHA, "branch": "parallel-launch", "labels": []}

        r = hook.on_pr_opened(self.state_root, self.entry(99), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, info_lookup=info_lookup)
        self.assertTrue(r["triggered"])
        self.assertEqual(seen_lookups, [("skylanter/hermes", 99)])
        self.assertEqual(r["sha"], SHA)
        self.assertEqual(len(launch.calls), 1)

    def test_real_entry_unmatched_title_not_priority(self):
        launch = Launcher()
        lookup = lambda repo, n: {"sha": SHA, "branch": "feature/other", "labels": ["docs"]}
        r = hook.on_pr_opened(self.state_root, self.entry(99, title="parallel launch mention"),
                              repo_dir=self.root, roster=self.roster, config=self.config, launcher=launch,
                              info_lookup=lookup)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "not priority")
        self.assertEqual(launch.calls, [])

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
        r1 = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, sha_lookup=lambda repo, n: SHA,
                               info_lookup=self.no_info)
        self.assertTrue(r1["triggered"])
        self.assertEqual(r1["sha"], SHA)
        self.assertEqual(r1["engine"], "review_loop")
        r2 = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, sha_lookup=lambda repo, n: "",
                               info_lookup=self.no_info)
        self.assertFalse(r2["triggered"])
        self.assertEqual(r2["reason"], "no head sha")
        r3 = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, sha_lookup=lambda repo, n: SHA,
                               info_lookup=self.no_info)
        self.assertFalse(r3["triggered"])
        self.assertEqual(r3["reason"], "already triggered")
        r4 = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch, sha_lookup=lambda repo, n: SHA2,
                               info_lookup=self.no_info)
        self.assertTrue(r4["triggered"])
        self.assertEqual(len(launch.calls), 2)

    def test_sha_lookup_failure_records_pending_not_triggered(self):
        launch = Launcher()
        logs = []
        r = hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, sha_lookup=lambda repo, n: "",
                              info_lookup=self.no_info, log=logs.append)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "no head sha")
        st = self.state()
        self.assertEqual(st["triggered"], {})
        self.assertEqual(st["pending"][hook.pending_key("skylanter/hermes", 26)]["lookup_attempts"], 1)
        self.assertTrue(any("no head sha" in line for line in logs))

    def test_job_done_path_triggers_once_across_events(self):
        launch = Launcher()
        plan = {"work_id": "W-1", "opened_prs": [self.pr(24, SHA), self.pr(99, SHA, title="unrelated")]}
        r1 = hook.on_job_done(self.state_root, plan, repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, now=50, info_lookup=self.no_info)
        self.assertEqual([x["triggered"] for x in r1], [True, False])
        self.assertEqual(r1[1]["reason"], "not priority")
        self.assertEqual(len(launch.calls), 1)
        again = hook.on_job_done(self.state_root, plan, repo_dir=self.root, roster=self.roster,
                                 config=self.config, launcher=launch, now=51, info_lookup=self.no_info)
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

    def test_real_entry_lookup_pr_info_real_parser(self):
        class P:
            returncode = 0
            stdout = json.dumps({"sha": SHA, "branch": "parallel-launch", "labels": ["prio"]})
            stderr = ""
        saved = hook.subprocess.run
        seen = []

        def fake_run(argv, **kw):
            seen.append(argv)
            return P()

        hook.subprocess.run = fake_run
        try:
            info = hook.lookup_pr_info("skylanter/hermes", 99)
        finally:
            hook.subprocess.run = saved
        self.assertEqual(info, {"sha": SHA, "branch": "parallel-launch", "labels": ["prio"]})
        self.assertIn("headRefOid,headRefName,labels", seen[0])

        class Bad(P):
            returncode = 1
            stdout = ""

        class Garbled(P):
            stdout = "not json"
        hook.subprocess.run = lambda argv, **kw: Bad()
        try:
            self.assertIsNone(hook.lookup_pr_info("skylanter/hermes", 99))
        finally:
            hook.subprocess.run = lambda argv, **kw: Garbled()
            try:
                self.assertIsNone(hook.lookup_pr_info("skylanter/hermes", 99))
            finally:
                hook.subprocess.run = saved

    def test_real_entry_parallel_stream_triggers_with_real_lookup_parser(self):
        class P:
            returncode = 0
            stdout = json.dumps({"sha": SHA, "branch": "parallel-launch", "labels": []})
            stderr = ""
        launch = Launcher()
        saved = hook.subprocess.run
        hook.subprocess.run = lambda argv, **kw: P()
        try:
            r = hook.on_pr_opened(self.state_root, self.entry(99), repo_dir=self.root,
                                  roster=self.roster, config=self.config, launcher=launch)
        finally:
            hook.subprocess.run = saved
        self.assertTrue(r["triggered"])
        self.assertEqual(r["sha"], SHA)
        self.assertEqual(len(launch.calls), 1)

    def test_info_lookup_failure_logs_and_records_pending(self):
        launch = Launcher()
        logs = []
        r = hook.on_pr_opened(self.state_root, self.entry(99), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, info_lookup=lambda repo, n: None,
                              log=logs.append)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "info lookup failed")
        st = self.state()
        pk = hook.pending_key("skylanter/hermes", 99)
        self.assertEqual(st["pending"][pk]["reason"], "info lookup failed")
        self.assertEqual(st["pending"][pk]["lookup_attempts"], 1)
        self.assertTrue(any("info lookup failed" in line for line in logs))
        # tick retries the lookup and launches once it succeeds
        out = hook.tick(self.state_root, repo_dir=self.root, roster=self.roster, config=self.config,
                        launcher=launch, now=2_000_000_000,
                        info_lookup=lambda repo, n: {"sha": SHA, "branch": "parallel-launch", "labels": []})
        self.assertEqual(len(out["pending"]), 1)
        self.assertTrue(out["pending"][0]["triggered"])
        self.assertNotIn(pk, self.state()["pending"])
        self.assertEqual(len(launch.calls), 1)

    def test_successful_info_lookup_nonmatch_clears_pending(self):
        launch = Launcher()
        hook.on_pr_opened(self.state_root, self.entry(99), repo_dir=self.root, roster=self.roster,
                          config=self.config, launcher=launch, info_lookup=lambda repo, n: None)
        pk = hook.pending_key("skylanter/hermes", 99)
        self.assertIn(pk, self.state()["pending"])
        r = hook.on_pr_opened(self.state_root, self.entry(99), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch,
                              info_lookup=lambda repo, n: {"sha": SHA, "branch": "feature/other", "labels": []})
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "not priority")
        self.assertNotIn(pk, self.state()["pending"])
        self.assertEqual(launch.calls, [])

    def test_pending_with_no_cli_backs_off_and_stops_calling_gh(self):
        (self.root / "orchestrator" / "review_loop.py").unlink()
        launch = Launcher()
        r = hook.on_pr_opened(self.state_root, self.pr(13), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, now=1000)
        self.assertEqual(r["reason"], "no loop cli available")
        pk = hook.pending_key("skylanter/hermes", 13)
        self.assertEqual(self.state()["pending"][pk]["lookup_attempts"], 1)
        lookups = []

        def sha_lookup(repo, n):
            lookups.append((repo, n))
            return SHA

        # before the backoff window: no lookup at all
        hook.tick(self.state_root, repo_dir=self.root, roster=self.roster, config=self.config,
                  launcher=launch, now=1030, retry_backoff_s=60, sha_lookup=sha_lookup)
        self.assertEqual(lookups, [])
        # after the window: one lookup, still no CLI -> pending updated, backoff restarts
        hook.tick(self.state_root, repo_dir=self.root, roster=self.roster, config=self.config,
                  launcher=launch, now=1061, retry_backoff_s=60, sha_lookup=sha_lookup)
        self.assertEqual(len(lookups), 1)
        self.assertEqual(self.state()["pending"][pk]["lookup_attempts"], 2)
        # immediate next tick: no new lookup
        hook.tick(self.state_root, repo_dir=self.root, roster=self.roster, config=self.config,
                  launcher=launch, now=1062, retry_backoff_s=60, sha_lookup=sha_lookup)
        self.assertEqual(len(lookups), 1)
        self.assertEqual(launch.calls, [])

    def test_repo_full_name_override_cannot_leave_roster_repo(self):
        launch = Launcher()
        r = hook.on_pr_opened(self.state_root, self.pr(26), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launch, repo_full_name="other/repo",
                              info_lookup=self.no_info)
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "not priority")
        self.assertEqual(launch.calls, [])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = hook.main(["--event", "pr_opened", "--pr", "26", "--sha", SHA,
                            "--repo-full-name", "other/repo", "--repo-dir", str(self.root),
                            "--state-root", str(self.state_root)])
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertFalse(out["result"]["triggered"])
        self.assertEqual(out["result"]["reason"], "not priority")
        self.assertEqual(launch.calls, [])


class ClaimAndRetryTests(Base):
    def test_claim_is_written_before_launch(self):
        st = self.state_root / STATE_REL

        def launcher(argv, cwd=None, log_path=None, timeout_s=None):
            doc = json.loads(st.read_text(encoding="utf-8"))
            rec = doc["triggered"][hook.state_key("SkyLanter/Hermes", 12, SHA)]
            self.assertEqual((rec["status"], rec["attempts"]), ("claim", 1))
            return {"pid": os.getpid(), "rc": None, "log": log_path}

        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=launcher)
        self.assertTrue(r["triggered"])
        rec = self.rec(12)
        self.assertEqual(rec["status"], "started")
        self.assertEqual(rec["attempts"], 1)

    def test_two_prs_have_separate_logs_and_results(self):
        launch = Launcher()
        r24 = hook.on_pr_opened(self.state_root, self.pr(24, SHA), repo_dir=self.root, roster=self.roster,
                                config=self.config, launcher=launch)
        r26 = hook.on_pr_opened(self.state_root, self.pr(26, SHA), repo_dir=self.root, roster=self.roster,
                                config=self.config, launcher=launch)
        self.assertNotEqual(r24["log"], r26["log"])
        self.assertNotEqual(hook.launch_result_path(r24["log"]), hook.launch_result_path(r26["log"]))
        # 24 finishes OK, 26 fails: neither outcome touches the other
        Path(hook.launch_result_path(r24["log"])).write_text(json.dumps({"rc": 0, "ended_at": 1}), encoding="utf-8")
        Path(hook.launch_result_path(r26["log"])).write_text(json.dumps({"rc": 1, "ended_at": 1}), encoding="utf-8")
        again24 = hook.on_pr_opened(self.state_root, self.pr(24, SHA), repo_dir=self.root, roster=self.roster,
                                    config=self.config, launcher=launch)
        self.assertFalse(again24["triggered"])
        self.assertEqual(again24["reason"], "already triggered")
        again26 = hook.on_pr_opened(self.state_root, self.pr(26, SHA), repo_dir=self.root, roster=self.roster,
                                    config=self.config, launcher=launch)
        self.assertTrue(again26["triggered"])
        self.assertEqual(again26["reason"], "relaunched (attempt 2)")
        self.assertNotEqual(again26["log"], r26["log"])
        self.assertEqual(len(launch.calls), 3)

    def test_launch_exception_is_recorded_and_retried(self):
        boom = Launcher(boom=OSError("no python"))
        logs = []
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=boom, log=logs.append)
        self.assertFalse(r["triggered"])
        self.assertIn("error: OSError", r["reason"])
        rec = self.rec(12)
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

    def test_finished_blocked_rc2_is_final(self):
        launch = Launcher()
        r1 = hook.on_pr_opened(self.state_root, self.pr(27), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch)
        Path(hook.launch_result_path(r1["log"])).write_text(json.dumps({"rc": 2, "ended_at": 1}), encoding="utf-8")
        r2 = hook.on_pr_opened(self.state_root, self.pr(27), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch)
        self.assertFalse(r2["triggered"])
        self.assertEqual(r2["reason"], "already triggered")
        self.assertEqual(r2["rc"], 2)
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

    def test_deferred_rc3_is_retried(self):
        launch = Launcher()
        r1 = hook.on_pr_opened(self.state_root, self.pr(28), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch)
        Path(hook.launch_result_path(r1["log"])).write_text(json.dumps({"rc": 3, "ended_at": 1}), encoding="utf-8")
        r2 = hook.on_pr_opened(self.state_root, self.pr(28), repo_dir=self.root, roster=self.roster,
                               config=self.config, launcher=launch)
        self.assertTrue(r2["triggered"])
        self.assertEqual(r2["reason"], "relaunched (attempt 2)")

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
                                    log_path=log_path, timeout_s=30)
        elapsed = time.monotonic() - t0
        self.assertLess(elapsed, 1.0)
        self.assertTrue(hook._pid_alive(res["pid"]))
        deadline = time.time() + 8
        while time.time() < deadline and hook._read_launch_result(log_path) is None:
            time.sleep(0.1)
        self.assertEqual(hook._read_launch_result(log_path)["rc"], 0)

    def test_timeout_enforced_by_wrapper(self):
        (self.root / "hung.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
        log_path = str(self.root / "hung.log")
        res = hook._launch_detached([sys.executable, str(self.root / "hung.py")], cwd=str(self.root),
                                    log_path=log_path, timeout_s=0.5)
        deadline = time.time() + 10
        outcome = None
        while time.time() < deadline:
            outcome = hook._read_launch_result(log_path)
            if outcome is not None:
                break
            time.sleep(0.1)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome["rc"], 124)
        self.assertTrue(outcome["timed_out"])
        deadline = time.time() + 5
        while time.time() < deadline and hook._pid_alive(res["pid"]):
            time.sleep(0.1)
        self.assertFalse(hook._pid_alive(res["pid"]))

    def test_timeout_kills_child_tree(self):
        gp = self.root / "grandchild.pid"
        (self.root / "parent.py").write_text(
            "import subprocess, sys, time\n"
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
            f"open(r'{gp}', 'w').write(str(c.pid))\n"
            "time.sleep(30)\n", encoding="utf-8")
        log_path = str(self.root / "tree.log")
        hook._launch_detached([sys.executable, str(self.root / "parent.py")], cwd=str(self.root),
                              log_path=log_path, timeout_s=1.5)
        deadline = time.time() + 10
        outcome = None
        while time.time() < deadline:
            outcome = hook._read_launch_result(log_path)
            if outcome is not None and gp.exists():
                break
            time.sleep(0.1)
        self.assertIsNotNone(outcome)
        self.assertEqual(outcome["rc"], 124)
        child_pid = int(gp.read_text(encoding="utf-8").strip())
        deadline = time.time() + 5
        while time.time() < deadline and hook._pid_alive(child_pid):
            time.sleep(0.1)
        self.assertFalse(hook._pid_alive(child_pid))


class TickTests(Base):
    def test_tick_retries_failed_launch_after_backoff(self):
        fail = Launcher(fail_times=1)
        r = hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                              config=self.config, launcher=fail, now=1000)
        self.assertFalse(r["triggered"])
        # too early: no retry inside the backoff window
        out0 = hook.tick(self.state_root, repo_dir=self.root, roster=self.roster, config=self.config,
                         launcher=Launcher(), now=1030, retry_backoff_s=60,
                         sha_lookup=lambda repo, n: SHA, info_lookup=self.no_info)
        self.assertEqual(out0["retried"], [])
        # after backoff the tick relaunches and succeeds
        ok = Launcher()
        out = hook.tick(self.state_root, repo_dir=self.root, roster=self.roster, config=self.config,
                        launcher=ok, now=1061, retry_backoff_s=60,
                        sha_lookup=lambda repo, n: SHA, info_lookup=self.no_info)
        self.assertEqual(len(out["retried"]), 1)
        self.assertTrue(out["retried"][0]["triggered"])
        self.assertEqual(out["retried"][0]["reason"], "relaunched (attempt 2)")
        self.assertEqual(len(ok.calls), 1)

    def test_tick_retries_pending_sha_lookup(self):
        launch = Launcher()
        hook.on_pr_opened(self.state_root, self.entry(26), repo_dir=self.root, roster=self.roster,
                          config=self.config, launcher=launch, sha_lookup=lambda repo, n: "",
                          info_lookup=self.no_info, now=2000)
        out = hook.tick(self.state_root, repo_dir=self.root, roster=self.roster, config=self.config,
                        launcher=launch, now=2100, retry_backoff_s=10,
                        sha_lookup=lambda repo, n: SHA, info_lookup=self.no_info)
        self.assertEqual(len(out["pending"]), 1)
        self.assertTrue(out["pending"][0]["triggered"])
        self.assertEqual(self.state()["pending"], {})
        self.assertEqual(len(launch.calls), 1)

    def test_tick_skips_alive_process_and_final_rc(self):
        launch = Launcher()
        hook.on_pr_opened(self.state_root, self.pr(12), repo_dir=self.root, roster=self.roster,
                          config=self.config, launcher=launch, now=1)
        hook.on_pr_opened(self.state_root, self.pr(24), repo_dir=self.root, roster=self.roster,
                          config=self.config, launcher=launch, now=2)
        Path(hook.launch_result_path(self.rec(24)["log"])).write_text(json.dumps({"rc": 0}), encoding="utf-8")
        out = hook.tick(self.state_root, repo_dir=self.root, roster=self.roster, config=self.config,
                        launcher=launch, now=100000, retry_backoff_s=1,
                        sha_lookup=lambda repo, n: SHA, info_lookup=self.no_info)
        self.assertEqual(out["retried"], [])
        self.assertEqual(len(launch.calls), 2)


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
        log_path = self.state()["triggered"][hook.state_key("SkyLanter/Hermes", 27, SHA)]["log"]
        self.assertTrue(self._wait_result(log_path))
        called = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(called[:2], ["--pr", "27"])
        marker.unlink()
        rc2 = hook.main(["--event", "pr_opened", "--pr", "27", "--sha", SHA, "--title", "fix",
                         "--repo-dir", str(self.root), "--state-root", str(self.state_root)])
        self.assertEqual(rc2, 0)
        self.assertFalse(marker.exists())
        rc3 = hook.main(["--event", "pr_opened", "--pr", "27", "--sha", SHA2, "--title", "fix",
                         "--repo-dir", str(self.root), "--state-root", str(self.state_root)])
        self.assertEqual(rc3, 0)
        deadline = time.time() + 8
        while time.time() < deadline and not marker.exists():
            time.sleep(0.1)
        self.assertTrue(marker.exists())
        log2 = self.state()["triggered"][hook.state_key("SkyLanter/Hermes", 27, SHA2)]["log"]
        self._wait_result(log2)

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

    def test_cli_main_tick_needs_no_event(self):
        rc = hook.main(["--tick", "--repo-dir", str(self.root), "--state-root", str(self.state_root)])
        self.assertEqual(rc, 0)

    def test_cli_main_requires_event_without_tick(self):
        rc = hook.main(["--pr", "27", "--sha", SHA, "--repo-dir", str(self.root),
                        "--state-root", str(self.state_root)])
        self.assertEqual(rc, 1)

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

    def _run_advance(self, pr_number, launchers=None):
        orc = self._load_orchestrator()
        od, queue, results = self._workload(pr_number)
        calls = []
        cfg = dict(hook.load_config(), retry_backoff_s=0)
        saved = (hook.resolve_loop_command, hook.lookup_head_sha, hook._launch_detached,
                 hook.load_config, hook.lookup_pr_info)
        hook.load_config = lambda *a, **k: dict(cfg)
        hook.lookup_pr_info = lambda repo, n: {}
        hook.resolve_loop_command = lambda *a, **k: (["fake-loop", "--pr", "x"], "stub")
        hook.lookup_head_sha = lambda repo, n: SHA
        launcher = (launchers or [Launcher()])[0]

        def fake_launch(argv, cwd=None, log_path=None, timeout_s=None):
            calls.append(argv)
            return {"pid": os.getpid(), "rc": None, "log": str(log_path)}

        hook._launch_detached = fake_launch
        try:
            orc.advance(od.parent, queue, results, lambda m: None, {"budget": 0})
            orc.advance(od.parent, queue, results, lambda m: None, {"budget": 0})
        finally:
            (hook.resolve_loop_command, hook.lookup_head_sha, hook._launch_detached,
             hook.load_config, hook.lookup_pr_info) = saved
        return calls

    def test_orchestrator_real_entry_shape_triggers_once(self):
        calls = self._run_advance(26)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "fake-loop")
        doc = json.loads((self.root / "orchestrator" / "review_loop_hook_state.json").read_text(encoding="utf-8"))
        self.assertEqual(list(doc["triggered"]), [hook.state_key("SkyLanter/Hermes", 26, SHA)])

    def test_orchestrator_first_launch_failure_relaunched_on_later_tick(self):
        orc = self._load_orchestrator()
        od = self.root / "orchestrator"
        for d in ("inbox", "processed", "plans", "reviews"):
            (od / d).mkdir(parents=True, exist_ok=True)
        queue, results = self.root / "test-queue", self.root / "test-results"
        queue.mkdir(exist_ok=True)
        results.mkdir(exist_ok=True)
        calls = []
        fail = {"left": 1}
        cfg = dict(hook.load_config(), retry_backoff_s=0)
        saved = (hook.resolve_loop_command, hook.lookup_head_sha, hook._launch_detached,
                 hook.load_config, hook.lookup_pr_info)
        hook.load_config = lambda *a, **k: dict(cfg)
        hook.lookup_pr_info = lambda repo, n: {}
        hook.resolve_loop_command = lambda *a, **k: (["fake-loop", "--pr", "x"], "stub")
        hook.lookup_head_sha = lambda repo, n: SHA
        def failing_launch(argv, cwd=None, log_path=None, timeout_s=None):
            calls.append(argv)
            if fail["left"] > 0:
                fail["left"] -= 1
                raise OSError("launch failed")
            return {"pid": os.getpid(), "rc": None, "log": str(log_path)}

        hook._launch_detached = failing_launch
        try:
            # the plan already finished (state done), the first launch failed earlier
            r = hook.on_pr_opened(self.root, self.entry(26), repo_dir=self.root, roster=self.roster,
                                  config=hook.load_config(), launcher=hook._launch_detached,
                                  sha_lookup=hook.lookup_head_sha, info_lookup=self.no_info, now=1000)
            self.assertFalse(r["triggered"])
            st_path = self.root / "orchestrator" / "review_loop_hook_state.json"
            self.assertEqual(json.loads(st_path.read_text(encoding="utf-8"))["triggered"][hook.state_key("SkyLanter/Hermes", 26, SHA)]["status"], "launch_error")
            orc.advance(self.root, queue, results, lambda m: None, {"budget": 0})
        finally:
            (hook.resolve_loop_command, hook.lookup_head_sha, hook._launch_detached,
             hook.load_config, hook.lookup_pr_info) = saved
        self.assertEqual(len(calls), 2)
        rec = json.loads((self.root / "orchestrator" / "review_loop_hook_state.json").read_text(encoding="utf-8"))["triggered"][hook.state_key("SkyLanter/Hermes", 26, SHA)]
        self.assertEqual(rec["status"], "started")
        self.assertEqual(rec["attempts"], 2)

    def test_orchestrator_pr_opened_skips_non_priority_pr(self):
        calls = self._run_advance(55)
        self.assertEqual(calls, [])

    def test_orchestrator_foreign_repo_priority_number_skipped(self):
        saved = hook.lookup_pr_info
        hook.lookup_pr_info = lambda repo, n: {}
        try:
            r = hook.on_pr_opened(self.root, self.entry(26, repo="other/repo"), repo_dir=self.root)
        finally:
            hook.lookup_pr_info = saved
        self.assertFalse(r["triggered"])
        self.assertEqual(r["reason"], "not priority")


class WiringTests(unittest.TestCase):
    def test_orchestrator_calls_hook_on_all_paths(self):
        src = (ORCH / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("import review_loop_hook", src)
        self.assertIn("review_loop_hook.on_pr_opened(root, new_pr, log=log)", src)
        self.assertIn("review_loop_hook.on_job_done(root, plan, log=log)", src)
        self.assertIn("review_loop_hook.tick(root, log=log)", src)

    def test_hook_module_imports_and_exports(self):
        for name in ("on_pr_opened", "on_job_done", "tick", "trigger_review_loop", "is_priority_pr",
                     "load_roster", "load_config", "roster_readback", "state_key", "lookup_head_sha",
                     "lookup_pr_info"):
            self.assertTrue(callable(getattr(hook, name)), name)


if __name__ == "__main__":
    unittest.main()