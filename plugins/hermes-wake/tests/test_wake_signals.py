"""Tests for wake_signals: every signal type, no-change, quiet hours, filter, CLI, engine hook."""
import json, subprocess, sys, tempfile, unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import wake_signals as WS

PT = timezone(timedelta(hours=-8))
NOON = datetime(2026, 12, 26, 12, 0, tzinfo=PT).timestamp()
NIGHT = datetime(2026, 12, 26, 23, 0, tzinfo=PT).timestamp()

class Base(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        d = Path(self.t.name)
        self.results = d / "RESULTS-FOR-HERMES.md"
        self.jobs = d / "JOBS.md"
        self.fleet = d / "FLEET.md"
        self.watch = d / "WATCH-STATE.json"
        self.lim = d / "claude-limit.txt"
        self.note = d / "WAKE.md"
        self.state = str(d / "scan-state.json")
        self.results.write_text("# Results\n\n## W-1: alpha\nstate: running 4/9\nVerdict: pending\n", encoding="utf-8")
        self.jobs.write_text("| ID | Goal | Status | Next |\n|---|---|---|---|\n| J-1 | alpha | running | go |\n", encoding="utf-8")
        self.fleet.write_text("# Fleet\nUpdated: 2026-12-26 12:00 PT\n* NUC 2: online, 50% RAM, 0 jobs\n* NUC 3: online, 40% RAM, 0 jobs\n", encoding="utf-8")
        self.watch.write_text(json.dumps({"prs": [{"number": 5, "isDraft": True, "state": "OPEN"}]}), encoding="utf-8")
        self.lim.write_text("read_at_pt=2026-12-26T12:00:00-08:00\nfive_hour_used=0.20\n", encoding="utf-8")
        self.cfg = {"results": str(self.results), "jobs_md": str(self.jobs), "fleet_md": str(self.fleet),
                    "watcher_state": str(self.watch), "limits_claude": str(self.lim), "wake_note": str(self.note),
                    "scan_state": self.state}
        WS.scan(self.cfg, now=NOON)  # baseline

    def tearDown(self):
        self.t.cleanup()

    def edit(self, path, old, new):
        t = path.read_text(encoding="utf-8")
        self.assertIn(old, t)
        path.write_text(t.replace(old, new), encoding="utf-8")

    def scan(self, now=NOON):
        return WS.scan(self.cfg, now=now)

class TestSignals(Base):
    def test_baseline_then_no_change(self):
        r = WS.scan(self.cfg, now=NOON)
        self.assertFalse(r["changed"]); self.assertFalse(r["wake"]); self.assertEqual(r["reason"], "no_change")
        self.assertTrue(Path(r["state_file"]).exists())
        r2 = self.scan()
        self.assertFalse(r2["changed"]); self.assertEqual(r2["reason"], "no_change")

    def test_baseline_first_scan(self):
        Path(self.state).unlink()
        r = WS.scan(self.cfg, now=NOON)
        self.assertFalse(r["changed"]); self.assertEqual(r["reason"], "baseline"); self.assertEqual(r["signal_type"], "none")

    def test_job_state_running_to_blocked(self):
        self.edit(self.results, "state: running", "state: blocked")
        r = self.scan()
        self.assertTrue(r["changed"]); self.assertTrue(r["wake"]); self.assertEqual(r["signal_type"], "multiple")
        self.assertEqual(r["signals"][0]["type"], "job_blocked"); self.assertTrue(r["signals"][0]["broken"])
        self.assertIn("blocked", r["summary"])

    def test_job_state_done_then_failed(self):
        self.edit(self.results, "state: running", "state: done")
        r = self.scan()
        self.assertEqual(r["signals"][0]["type"], "job_done"); self.assertTrue(r["wake"])
        self.edit(self.results, "state: done", "state: failed")
        r2 = self.scan()
        self.assertEqual(r2["signals"][0]["type"], "job_failed"); self.assertTrue(r2["signals"][0]["broken"])

    def test_job_progress(self):
        self.edit(self.results, "4/9", "5/9")
        r = self.scan()
        self.assertTrue(r["changed"]); self.assertTrue(r["wake"])
        self.assertEqual(r["signals"][0]["type"], "job_progress")
        self.assertIn("5/9", r["summary"])

    def test_results_section_added_and_rewrite_filtered(self):
        self.edit(self.results, "Verdict: pending", "Verdict: pending\n## W-2: beta\nstate: done\n")
        r = self.scan()
        self.assertEqual(r["signal_type"], "multiple"); self.assertTrue(r["wake"])
        self.assertIn("added", r["summary"])
        self.assertTrue(any(x["type"] == "job_done" for x in r["signals"]))
        self.edit(self.results, "# Results", "# Results\nrewritten header note")
        r2 = self.scan()
        self.assertTrue(r2["changed"]); self.assertTrue(r2["wake"]); self.assertEqual(r2["signal_type"], "results_edit")

    def test_job_board_flags(self):
        self.edit(self.jobs, "| running | go |", "| blocked | none |")
        r = self.scan()
        self.assertEqual(r["signal_type"], "job_board"); self.assertTrue(r["wake"])
        self.assertEqual(r["signals"][0]["type"], "job_board_flag")

    def test_fleet_change_and_volatile_ignored(self):
        self.edit(self.fleet, "50% RAM", "77% RAM")
        r = self.scan()
        self.assertFalse(r["changed"])
        self.edit(self.fleet, "NUC 3: online", "NUC 3: offline")
        r2 = self.scan()
        self.assertEqual(r2["signal_type"], "fleet"); self.assertTrue(r2["wake"])
        self.assertTrue(r2["signals"][0]["broken"])

    def test_pr_state(self):
        self.watch.write_text(json.dumps({"prs": [{"number": 5, "isDraft": False, "state": "MERGED"}]}), encoding="utf-8")
        r = self.scan()
        self.assertEqual(r["signal_type"], "pr"); self.assertTrue(r["wake"])
        self.assertIn("PR #5", r["summary"])

    def test_limit_reset_is_not_broken_and_full_is_broken(self):
        self.edit(self.lim, "five_hour_used=0.20", "five_hour_used=0.96")
        r = self.scan()
        self.assertTrue(r["signals"][0]["broken"])
        self.edit(self.lim, "five_hour_used=0.96", "five_hour_used=0.55")
        r2 = self.scan()
        self.assertFalse(r2["signals"][0]["broken"])
        self.edit(self.lim, "five_hour_used=0.55", "five_hour_used=0.0")
        r3 = self.scan()
        self.assertTrue(r3["changed"]); self.assertTrue(r3["wake"])
        self.assertFalse(r3["signals"][0]["broken"])

    def test_limit_percent_full_is_broken(self):
        self.lim.write_text("Claude 5h used 50.0%\n", encoding="utf-8")
        WS.scan(self.cfg, now=NOON)
        self.lim.write_text("Claude 5h used 97.0%\n", encoding="utf-8")
        r = self.scan()
        self.assertTrue(r["wake"]); self.assertTrue(any(x["broken"] for x in r["signals"]))

    def test_fleet_router_date_and_queue_are_noise(self):
        t = self.fleet.read_text(encoding="utf-8")
        self.fleet.write_text(t + "* Router status at 2026-12-24 23:11:41: queued 0\n", encoding="utf-8")
        WS.scan(self.cfg, now=NOON)
        self.edit(self.fleet, "2026-12-24 23:11:41: queued 0", "2026-12-25 00:26:41: queued 3")
        r = self.scan()
        self.assertFalse(r["changed"]); self.assertEqual(r["reason"], "no_change")

    def test_limits_any_change_detected(self):
        self.edit(self.lim, "five_hour_used=0.20", "five_hour_used=0.21")
        r = self.scan()
        self.assertTrue(r["changed"]); self.assertTrue(r["wake"]); self.assertEqual(r["signal_type"], "limits")
        self.edit(self.lim, "five_hour_used=0.21", "five_hour_used=0.55")
        r2 = self.scan()
        self.assertEqual(r2["signal_type"], "limits"); self.assertTrue(r2["wake"])
        self.assertIn("limit", r2["summary"])

    def test_date_in_block_and_unblocked_not_false_positive(self):
        self.edit(self.results, "state: running 4/9", "note updated 12/26 11:08\nstate: unblocked 4/9")
        r = self.scan()
        js = [x for x in r["signals"] if x["type"].startswith("job_")]
        self.assertEqual(len(js), 1)
        self.assertEqual(js[0]["type"], "job_state")
        self.assertFalse(js[0]["broken"])
        self.assertNotIn("12/26", r["summary"])

class TestQuietHours(Base):
    def test_quiet_suppresses_progress(self):
        WS.scan(self.cfg, now=NIGHT)  # rebaseline at night not needed; uses prev state from setUp
        self.edit(self.results, "4/9", "5/9")
        # state was already committed at NOON baseline; scan at night compares to it
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["changed"]); self.assertTrue(r["quiet_hours"])
        self.assertFalse(r["wake"]); self.assertEqual(r["reason"], "quiet_hours"); self.assertIsNone(r["exempt"])

    def test_quiet_broken_exempt(self):
        self.edit(self.results, "state: running", "state: failed")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "broken")

    def test_quiet_finished_report_exempt(self):
        self.edit(self.results, "Verdict: pending", "Verdict: pending\n## W-2: beta\nstate: done\n")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "finished_report")

    def test_quiet_verdict_pass_exempt(self):
        self.edit(self.results, "Verdict: pending", "Verdict: pass")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertEqual(r["signals"][0]["type"], "job_verdict")
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "finished_report")

    def test_quiet_results_rewrite_exempt(self):
        Path(self.state).unlink()
        WS.scan(self.cfg, now=NOON)
        self.edit(self.results, "# Results", "# Results rewritten")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertEqual(r["signals"][0]["type"], "results_rewrite")
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "finished_report")

    def test_quiet_verdict_fail_is_broken(self):
        self.edit(self.results, "Verdict: pending", "Verdict: fail, 2 checks not ok")
        r = WS.scan(self.cfg, now=NIGHT)
        s = [x for x in r["signals"] if x["type"] == "job_verdict"][0]
        self.assertTrue(s["broken"]); self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "broken")

    def test_results_section_removed_is_broken(self):
        self.edit(self.results, "Verdict: pending", "Verdict: pending\n## W-2: beta\nstate: done\n")
        self.scan()
        t = self.results.read_text(encoding="utf-8")
        self.results.write_text(t.split("## W-2")[0], encoding="utf-8")
        r = self.scan()
        self.assertTrue(any(x["type"] == "results_edit" and x["broken"] for x in r["signals"]))

    def test_quiet_due_exempt(self):
        d = datetime.fromtimestamp(NIGHT, PT).strftime("%Y-%m-%d")
        self.note.write_text("- [ ] send report, due: %s\n" % d, encoding="utf-8")
        self.edit(self.results, "4/9", "5/9")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "due")

class TestCliAndEngine(Base):
    def test_cli_returns_json_decision(self):
        self.edit(self.results, "4/9", "5/9")
        cfgp = Path(self.t.name) / "cfg.json"
        cfgp.write_text(json.dumps(self.cfg), encoding="utf-8")
        out = subprocess.run([sys.executable, str(ROOT / "wake_signals.py"), "--config", str(cfgp),
                              "--state", self.state, "--now", str(NOON)], capture_output=True, text=True, check=True)
        r = json.loads(out.stdout)
        for k in ("changed", "reason", "signal_type", "summary", "state_file"):
            self.assertIn(k, r)
        self.assertTrue(r["changed"]); self.assertTrue(r["wake"])

    def test_engine_snapshot_has_resultwatch(self):
        import wake_engine as E
        snap = E.builtin_snapshot(self.cfg)
        self.assertIn("resultwatch", snap)
        self.assertIn("job:W-1:progress", snap["resultwatch"])
        self.edit(self.results, "4/9", "5/9")
        snap2 = E.builtin_snapshot(self.cfg)
        self.assertNotEqual(snap["resultwatch"], snap2["resultwatch"])

class TestJobDirAndQuietBroken(Base):
    def test_new_jobdir_running_is_not_finished_at_night(self):
        jd = Path(self.t.name) / "jobs3"
        d = jd / "W-new"
        d.mkdir(parents=True)
        (d / "status.json").write_text(json.dumps({"id": "W-new", "state": "running"}), encoding="utf-8")
        self.cfg["jobs_dir"] = str(jd)
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["changed"]); self.assertFalse(r["wake"]); self.assertEqual(r["reason"], "quiet_hours")
        self.assertEqual(r["signals"][0]["type"], "job_state")

    def test_new_jobdir_done_finishes_at_night(self):
        jd = Path(self.t.name) / "jobs4"
        d = jd / "W-done"
        d.mkdir(parents=True)
        (d / "status.json").write_text(json.dumps({"id": "W-done", "state": "done"}), encoding="utf-8")
        self.cfg["jobs_dir"] = str(jd)
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertEqual(r["signals"][0]["type"], "job_done")
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "finished_report")

    def _jobdir(self):
        jd = Path(self.t.name) / "jobs"
        d = jd / "W-20261226-000001-demo"
        d.mkdir(parents=True)
        (d / "status.json").write_text(json.dumps({"id": "W-20261226-000001-demo", "state": "running",
                                                   "loops": 4, "loops_total": 9}), encoding="utf-8")
        (d / "progress.md").write_text("Loops: 4/9 done.\n", encoding="utf-8")
        self.cfg["jobs_dir"] = str(jd)
        WS.scan(self.cfg, now=NOON)
        return d

    def test_jobdir_state_change_detected(self):
        d = self._jobdir()
        data = json.loads((d / "status.json").read_text(encoding="utf-8")); data["state"] = "blocked"
        (d / "status.json").write_text(json.dumps(data), encoding="utf-8")
        r = self.scan()
        self.assertTrue(r["changed"]); self.assertTrue(r["wake"])
        self.assertIn("jobdir:W-20261226-000001-demo:state", [x["path"] for x in r["signals"]])
        self.assertIn("blocked", r["summary"])

    def test_jobdir_loops_and_progress_detected(self):
        d = self._jobdir()
        data = json.loads((d / "status.json").read_text(encoding="utf-8")); data["loops"] = 5
        (d / "status.json").write_text(json.dumps(data), encoding="utf-8")
        (d / "progress.md").write_text("Loops: 5/9 done.\n", encoding="utf-8")
        r = self.scan()
        self.assertTrue(r["wake"]); self.assertIn("5/9", r["summary"])

    def test_results_real_orchestrator_header_format(self):
        head = "# Results for Hermes\n\n## W-20261226-014438-6a16e1: %s\nGoal: demo\n"
        self.results.write_text(head % "running (4/9)", encoding="utf-8")
        WS.scan(self.cfg, now=NOON)
        self.results.write_text(head % "done (9/9)", encoding="utf-8")
        r = self.scan()
        types = [x["type"] for x in r["signals"]]
        self.assertIn("job_done", types); self.assertIn("job_progress", types)
        self.assertEqual(r["signals"][0].get("job"), "W-20261226-014438-6a16e1")
        self.assertTrue(r["wake"]); self.assertIn("done", r["summary"])

    def test_quiet_new_real_header_running_stays_quiet(self):
        self.results.write_text(self.results.read_text(encoding="utf-8") + "\n## W-20261226-020000-newjob: running (0/3)\nGoal: demo\n", encoding="utf-8")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["changed"]); self.assertFalse(r["wake"]); self.assertEqual(r["reason"], "quiet_hours")

    def test_quiet_new_titled_running_section_stays_quiet(self):
        self.results.write_text(self.results.read_text(encoding="utf-8") + "\n## W-20261226-020002-job3: running (0/3) fix flaky test\n", encoding="utf-8")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["changed"]); self.assertFalse(r["wake"]); self.assertEqual(r["reason"], "quiet_hours")

    def test_quiet_section_title_edit_stays_quiet(self):
        self.edit(self.results, "## W-1: alpha", "## W-1: beta")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["changed"]); self.assertFalse(r["wake"]); self.assertEqual(r["reason"], "quiet_hours")

    def test_results_header_progress_with_title(self):
        h = "# Results for Hermes\n\n## W-20261226-014438-6a16e1: running (%s) fix flaky test\nGoal: demo\n"
        self.results.write_text(h % "4/9", encoding="utf-8")
        WS.scan(self.cfg, now=NOON)
        self.results.write_text(h % "5/9", encoding="utf-8")
        r = self.scan()
        types = [x["type"] for x in r["signals"]]
        self.assertIn("job_progress", types)
        self.assertEqual(r["signals"][0].get("job"), "W-20261226-014438-6a16e1")
        self.assertIn("5/9", r["summary"])

    def test_quiet_new_real_header_done_finishes(self):
        self.results.write_text(self.results.read_text(encoding="utf-8") + "\n## W-20261226-020001-job2: done (3/3)\nGoal: demo\n", encoding="utf-8")
        r = WS.scan(self.cfg, now=NIGHT)
        self.assertTrue(r["wake"]); self.assertEqual(r["exempt"], "finished_report")

    def test_fleet_updated_only_is_noise(self):
        self.edit(self.fleet, "Updated: 2026-12-26 12:00 PT", "Updated: 2026-12-26 12:05 PT")
        r = self.scan()
        self.assertFalse(r["changed"]); self.assertEqual(r["reason"], "no_change")

    def test_progress_md_without_status_json(self):
        jd = Path(self.t.name) / "jobs2"
        d = jd / "W-nostatus"
        d.mkdir(parents=True)
        (d / "progress.md").write_text("State: running\nLoops: 4/9 done.\n", encoding="utf-8")
        self.cfg["jobs_dir"] = str(jd)
        WS.scan(self.cfg, now=NOON)
        (d / "progress.md").write_text("State: blocked\nLoops: 5/9 done.\n", encoding="utf-8")
        r = self.scan()
        paths = [x["path"] for x in r["signals"]]
        self.assertIn("jobdir:W-nostatus:state_md", paths)
        self.assertIn("jobdir:W-nostatus:progress_md", paths)
        self.assertTrue(r["wake"]); self.assertIn("5/9", r["summary"])

    def test_engine_timer_uses_wake_signals_scan(self):
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "eng-timer.json"
        calls = []
        eng = E.WakeEngine(lambda p, m: calls.append(m) or True, cfg=self.cfg, note_module=WN, state_path=state)
        eng.prime(NOON)
        self.edit(self.results, "state: running", "state: blocked")
        res = eng.poll(NOON + 300)
        self.assertTrue(res.get("fired")); self.assertTrue(res.get("injected"))
        self.assertTrue(any("blocked" in str(c) for c in res.get("changes", [])))
        self.assertTrue(calls and all(m.get("hidden") is True for m in calls))

    def test_engine_quiet_raw_title_with_failed_word_stays_quiet(self):
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "engine-rawtitle.json"
        calls = []
        snap = {"manager_results": [{"title": "W-1: alpha"}], "latest_results": []}
        eng = E.WakeEngine(lambda p, m: calls.append(m) or True, cfg=self.cfg, note_module=WN,
                           snapshot_provider=lambda c: dict(snap), state_path=state)
        eng.prime(NOON)
        snap["manager_results"] = [{"title": "W-1: alpha"}, {"title": "W-2: retry failed tests"}]
        res = eng.poll(NIGHT)
        self.assertFalse(res.get("fired")); self.assertEqual(res.get("suppressed"), "quiet_hours")
        self.assertEqual(calls, [])

    def test_engine_nudge_wake_does_not_double_wake_timer(self):
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "engine-double.json"
        calls = []
        eng = E.WakeEngine(lambda p, m: calls.append(m) or True, cfg=self.cfg, note_module=WN, state_path=state)
        eng.prime(NOON)
        self.edit(self.results, "4/9", "5/9")
        eng.nudge("boss_message:d", "hi")
        self.assertTrue(eng.poll(NOON + 1).get("fired"))
        res = eng.poll(NOON + 301)
        self.assertFalse(res.get("fired")); self.assertEqual(res.get("suppressed"), "no_change")
        self.assertEqual(len(calls), 1)

    def test_engine_nudge_wake_folds_scan_change_into_prompt(self):
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "engine-nudge-scan.json"
        calls = []
        prompt_text = []
        flat = lambda c: {"manager_results": [], "latest_results": []}
        def sink(p, m):
            calls.append(m)
            prompt_text.append(p)
            return True
        eng = E.WakeEngine(sink, cfg=self.cfg, note_module=WN, state_path=state,
                           snapshot_provider=flat)
        eng.prime(NOON)
        self.edit(self.results, "4/9", "5/9")
        eng.nudge("boss_message:s", "hi")
        res = eng.poll(NOON + 1)
        self.assertTrue(res.get("fired"))
        self.assertTrue(any("5/9" in str(c) for c in res.get("changes", [])),
                        "the nudge wake must carry the scan milestone instead of discarding it")
        self.assertIn("5/9", prompt_text[-1], "the scan milestone must reach the prompt text")
        self.assertEqual(len(calls), 1)

    def test_engine_change_during_delivery_is_not_marked_seen(self):
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "engine-change-during.json"
        prompt_text = []
        flat = lambda c: {"manager_results": [], "latest_results": []}
        holder = {}
        def sink(p, m):
            prompt_text.append(p)
            # a newer progress lands while the prompt is being delivered (first delivery only)
            if "5/9" in self.results.read_text(encoding="utf-8"):
                self.edit(self.results, "5/9", "6/9")
            return True
        eng = E.WakeEngine(sink, cfg=self.cfg, note_module=WN, state_path=state,
                           snapshot_provider=flat)
        eng.prime(NOON)
        self.edit(self.results, "4/9", "5/9")
        eng.nudge("boss_message:d", "hi")
        res = eng.poll(NOON + 1)
        self.assertTrue(res.get("fired"))
        self.assertIn("5/9", prompt_text[-1])
        res2 = eng.poll(NOON + 605)
        self.assertTrue(res2 and res2.get("fired"), "6/9 must still be delivered, not marked seen: %r" % (res2,))
        self.assertTrue(any("6/9" in str(c) for c in res2.get("changes", [])), res2.get("changes"))

    def test_engine_quiet_hour_nudge_still_carries_milestone(self):
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "engine-quiet-nudge.json"
        prompt_text = []
        flat = lambda c: {"manager_results": [], "latest_results": []}
        def sink(p, m):
            prompt_text.append(p)
            return True
        eng = E.WakeEngine(sink, cfg=self.cfg, note_module=WN, state_path=state,
                           snapshot_provider=flat)
        eng.prime(NIGHT)
        self.edit(self.results, "4/9", "5/9")
        eng.nudge("boss_message:q", "hi")
        res = eng.poll(NIGHT + 1)
        self.assertTrue(res.get("fired"))
        self.assertTrue(any("5/9" in str(c) for c in res.get("changes", [])),
                        "a quiet-hour nudge wake must still include the milestone summary")
        self.assertIn("5/9", prompt_text[-1])

    def test_engine_nudge_wake_refused_delivery_retries_scan_milestone(self):
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "engine-nudge-refused.json"
        state_ok = {"ok": False}
        prompt_text = []
        flat = lambda c: {"manager_results": [], "latest_results": []}
        def sink(p, m):
            prompt_text.append(p)
            return state_ok["ok"]
        eng = E.WakeEngine(sink, cfg=self.cfg, note_module=WN, state_path=state,
                           snapshot_provider=flat)
        eng.prime(NOON)
        self.edit(self.results, "4/9", "5/9")
        eng.nudge("boss_message:f", "hi")
        res = eng.poll(NOON + 1)
        self.assertEqual(res.get("suppressed"), "delivery_failed")
        state_ok["ok"] = True
        res2 = eng.poll(NOON + 61)
        self.assertTrue(res2.get("fired"))
        self.assertIn("5/9", prompt_text[-1],
                      "a refused nudge delivery must retry with the scan milestone still pending")

    def test_raw_text_diff_lines_are_not_broken(self):
        import wake_engine as E
        for c in ("resultwatch.job:W-1:head: (absent) -> retry failed tests",
                  "manager_results: [] -> [title: failed]",
                  "nudges.results_head: a -> failed"):
            self.assertTrue(E._raw_text_line(c))
        self.assertFalse(E._raw_text_line("devices.devices.nuc2: on -> offline"))
        self.assertTrue(E._change_broken("devices.devices.nuc2: on -> offline"))

    def test_engine_timer_blocked_by_guard_keeps_change(self):
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "engine-guard.json"
        calls = []
        eng = E.WakeEngine(lambda p, m: calls.append(m) or True, cfg=self.cfg, note_module=WN, state_path=state)
        eng.prime(NOON)
        eng.nudge("boss_message:g", "hi")
        self.assertTrue(eng.poll(NOON + 1).get("fired"))
        self.assertEqual(len(calls), 1)
        self.edit(self.results, "4/9", "5/9")
        res = eng.poll(NOON + 120)  # 2-minute timer due, nudge window still holds for 1s
        self.assertFalse(res.get("fired")); self.assertEqual(res.get("suppressed"), "already_woke_this_window")
        self.assertEqual(res.get("retry_in_s"), 1.0)
        res2 = eng.poll(NOON + 121)  # retries the moment the window frees, not a full interval later
        self.assertTrue(res2.get("fired")); self.assertEqual(res2.get("reason"), "timer")
        self.assertEqual(len(calls), 2)

    def test_engine_quiet_broken_job_fires_hidden(self):
        d = self._jobdir()
        import wake_engine as E
        import wake_note as WN
        state = Path(self.t.name) / "engine-state.json"
        calls = []

        def sink(prompt, meta):
            calls.append(meta)
            return True

        eng = E.WakeEngine(sink, cfg=self.cfg, note_module=WN, state_path=state)
        eng.prime(NOON)
        data = json.loads((d / "status.json").read_text(encoding="utf-8")); data["state"] = "failed"
        (d / "status.json").write_text(json.dumps(data), encoding="utf-8")
        res = eng.poll(NIGHT)
        self.assertTrue(res.get("fired")); self.assertTrue(res.get("injected"))
        self.assertTrue(calls and all(m.get("hidden") is True for m in calls))
        self.assertIn("quiet_exemption:broken", res.get("changes", []))


if __name__ == "__main__":
    unittest.main()
