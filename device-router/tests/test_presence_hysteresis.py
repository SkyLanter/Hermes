#!/usr/bin/env python3
"""Proof against device-router/dispatcher.py: a busy but healthy worker is not reported offline.

Bug: refresh_reports() popped self.reports[name] on the FIRST failed report() probe (a single slow
SSH poll on a loaded worker), so device-router-status.json and can_take() called a live worker
"offline" until the next tick. report() also parsed only the last stdout line and never retried.

Fixed behaviour tested here:
  1. One or two failed polls in a row keep the last good report online, marked held, while can_take
     returns (None, "settling") until a probe succeeds.
  2. offline_after_failed_polls (default 3) failures in a row mark the worker offline.
  3. A successful poll resets the failure counter and clears the held flag.
  4. The dashboard status line written by tick() shows RAM, not "offline", through a single blip.
  5. report() finds the JSON object even with noise lines on stdout and retries a fast failed attempt.
  6. A held snapshot keeps its real "at" and is never used to reconcile, requeue or relaunch jobs.
  7. The last good presence snapshot is persisted and restored as held across a restart, so the
     dashboard does not publish "offline" before offline_after_failed_polls failures in a row.
  8. A failed post-launch probe shares the refresh_reports failure handling: it counts toward the
     threshold and marks the device dead for mid-wait reads.

Run from repo root:
    python device-router/tests/test_presence_hysteresis.py
Stdlib unittest only; no network, no SSH, no real worker process.
"""
import copy
import importlib.util
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TMP0 = Path(tempfile.mkdtemp(prefix="ph_disp_"))
os.environ.setdefault("DEVICE_ROUTER_BASE", str(TMP0 / "base"))
os.environ.setdefault("DEVICE_ROUTER_SHARED", str(TMP0 / "shared"))
os.environ.setdefault("DEVICE_ROUTER_JOBS_LOCAL", str(TMP0 / "jobs"))


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("staged_dispatcher_presence", ROOT / "device-router" / "dispatcher.py")


def good_rep(ram=45.0):
    return {"at": time.time(), "ram": ram, "worker_alive": True, "jobs": {}, "pending": [], "host": "NUC2"}


class PresenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ph_case_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.orig = {}
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("slack", lambda c, text, job=None: None)
        self.patch("run", lambda cmd, timeout=40, inp=None: (-1, "", "stubbed"))
        self.addCleanup(self.restore)

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_d(self, cfg_devices=None):
        cfg = copy.deepcopy(disp.DEFAULT_CFG)
        cfg["devices"] = cfg_devices or {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        cfg["primary"] = "nuc2"
        cfg["balance_devices"] = ["nuc2"]
        cfg["difficulty_map"] = {"hard": ["nuc2"], "easy": ["nuc2"]}
        cfg["slack"] = dict(cfg["slack"], enabled=False)
        cfg["review"] = dict(cfg["review"], enabled=False)
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        d = disp.D.__new__(disp.D)
        d.jobs = {}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.report_fails = {}
        d.last_status_post = 0
        d.review = lambda c: None
        return d, cfg

    def sequence(self, seq):
        it = iter(seq)

        def fake_report(name, dev):
            val = next(it)
            return dict(val) if isinstance(val, dict) else val
        self.patch("report", fake_report)

    def test_01_single_failed_poll_keeps_worker_online_but_settling(self):
        self.sequence([good_rep(45), None, good_rep(44)])
        d, c = self.make_d()
        d.refresh_reports(c)
        self.assertIn("nuc2", d.reports)
        d.refresh_reports(c)
        self.assertIn("nuc2", d.reports, "one failed poll must not drop the last good report")
        rep = d.reports["nuc2"]
        self.assertTrue(rep.get("held"), "held snapshot must be marked held")
        ok, why = d.can_take(c, "nuc2")
        self.assertIsNone(ok, "worker stays online but is unconfirmed after a failed poll, got %r" % (why,))
        self.assertEqual(why, "settling")
        d.refresh_reports(c)          # fresh probe succeeds
        self.assertFalse(d.reports["nuc2"].get("held"))
        ok, why = d.can_take(c, "nuc2")
        self.assertTrue(ok, "fresh probe must clear settling, got %r" % (why,))

    def test_02_two_failed_polls_still_online_then_third_offline(self):
        self.sequence([good_rep(45), None, None, None])
        d, c = self.make_d()
        d.refresh_reports(c)
        d.refresh_reports(c)          # fail 1
        d.refresh_reports(c)          # fail 2
        self.assertIn("nuc2", d.reports, "two failed polls must still keep the worker online")
        d.refresh_reports(c)          # fail 3
        self.assertNotIn("nuc2", d.reports, "third failed poll in a row marks the worker offline")
        ok, why = d.can_take(c, "nuc2")
        self.assertFalse(ok)
        self.assertEqual(why, "offline")

    def test_03_success_resets_failure_counter(self):
        self.sequence([good_rep(45), None, None, good_rep(46), None, None])
        d, c = self.make_d()
        for _ in range(6):
            d.refresh_reports(c)
        self.assertIn("nuc2", d.reports, "failures must reset after a successful poll")
        self.assertEqual(d.reports["nuc2"]["ram"], 46)

    def test_04_status_line_shows_ram_through_single_blip(self):
        self.sequence([good_rep(45), None])
        d, c = self.make_d()
        d.review = lambda c: None
        self.patch("push_brief", lambda *a, **k: True)
        d.tick()                      # online: 45% RAM
        st = __import__("json").loads((self.tmp / "shared" / "device-router-status.json").read_text(encoding="utf-8"))
        self.assertIn("45", st["devices"]["nuc2"])
        self.assertNotIn("offline", st["devices"]["nuc2"])
        d.tick()                      # one failed poll: still shows the reading, not offline
        st = __import__("json").loads((self.tmp / "shared" / "device-router-status.json").read_text(encoding="utf-8"))
        self.assertNotIn("offline", st["devices"]["nuc2"],
                         "a single failed poll must not publish offline for a healthy worker")

    def test_05_report_parses_json_with_noise_and_retries_fast_fail(self):
        calls = []
        rep = {"ram": 51.0, "worker_alive": True, "jobs": {}, "pending": []}

        def fake_run(cmd, timeout=40, inp=None):
            calls.append(list(cmd))
            if len(calls) == 1:
                return (1, "", "ssh: connect failed")
            return (0, "WARNING: profile noise\n" + __import__("json").dumps(rep) + "\n", "")

        self.patch("run", fake_run)
        got = disp.report("nuc2", {"ssh": "nuc2"})
        self.assertIsNotNone(got, "fast failed attempt must be retried once")
        self.assertEqual(got["ram"], 51.0)
        self.assertEqual(len(calls), 2)


    def test_06_down_since_only_set_when_worker_marked_offline(self):
        self.sequence([good_rep(45), None, None, None, good_rep(47)])
        d, c = self.make_d()
        d.refresh_reports(c)          # good poll
        self.assertNotIn("nuc2", d.down_since)
        d.refresh_reports(c)          # fail 1: hysteresis hold, NOT down
        self.assertNotIn("nuc2", d.down_since, "first failed poll must not set down_since")
        self.assertIn("nuc2", d.reports)
        d.refresh_reports(c)          # fail 2: still not down
        self.assertNotIn("nuc2", d.down_since, "second failed poll must not set down_since")
        self.assertIn("nuc2", d.reports)
        d.refresh_reports(c)          # fail 3: offline, down_since starts now
        self.assertIn("nuc2", d.down_since, "down_since must be set in the same branch as reports.pop")
        self.assertNotIn("nuc2", d.reports)
        d.refresh_reports(c)          # success clears it
        self.assertNotIn("nuc2", d.down_since, "successful poll must pop down_since")
        self.assertIn("nuc2", d.reports)

    def test_07_report_fails_persisted_across_restart(self):
        self.sequence([good_rep(45), None, None])
        d, c = self.make_d()
        d.refresh_reports(c)          # good
        d.refresh_reports(c)          # fail 1
        d.refresh_reports(c)          # fail 2
        self.assertEqual(d.report_fails.get("nuc2"), 2)
        d.save()
        saved = __import__("json").loads(Path(disp.STATEF).read_text(encoding="utf-8"))
        self.assertEqual(saved.get("report_fails", {}).get("nuc2"), 2, "save() must persist report_fails")
        fresh = disp.D()              # real __init__ reads STATEF
        self.assertEqual(fresh.report_fails.get("nuc2"), 2,
                         "report_fails must be restored from STATEF in D.__init__")
        # A dead worker must not restart the count at 0: counter 2 + one more failed poll = offline.
        fresh.reports = {"nuc2": good_rep(45)}
        fresh.last_launch = {}
        fresh.last_status_post = 0
        self.sequence([None])
        fresh.refresh_reports(c)
        self.assertNotIn("nuc2", fresh.reports, "restored counter 2 + 1 fail must reach max_fails and pop the report")
        self.assertIn("nuc2", fresh.down_since)

    def test_08_trailing_json_log_line_is_not_taken_as_report(self):
        rep = {"ram": 57.0, "worker_alive": True, "jobs": {}, "pending": []}
        out = (__import__("json").dumps(rep) + "\n"
               + '{"level": "INFO", "msg": "worker loop done"}\n'
               + '{"ram": 12, "note": "log line missing worker_alive"}\n')
        self.patch("run", lambda cmd, timeout=40, inp=None: (0, out, ""))
        got = disp.report("nuc2", {"ssh": "nuc2"})
        self.assertIsNotNone(got)
        self.assertEqual(got["ram"], 57.0, "trailing JSON log lines must be skipped; report read is 57")
        self.assertTrue(got["worker_alive"])
        # Only non-report JSON objects on stdout -> no report, not a dict full of log keys.
        self.patch("run", lambda cmd, timeout=40, inp=None: (0, '{"level": "INFO"}\n{}\n', ""))
        self.assertIsNone(disp._report_once("nuc2", {"ssh": "nuc2"}, 5))

    def test_09_report_age_preserved_during_hysteresis_hold(self):
        old_at = time.time() - 30
        held_rep = {"at": old_at, "ram": 48.0, "worker_alive": True, "jobs": {}, "pending": []}
        self.sequence([None, good_rep(49)])
        d, c = self.make_d()
        d.reports = {"nuc2": dict(held_rep)}
        d.last_launch = {"nuc2": old_at + 5}   # launch happened AFTER the held RAM reading
        d.refresh_reports(c)                  # one failed poll: hysteresis hold
        self.assertIn("nuc2", d.reports)
        rep = d.reports["nuc2"]
        self.assertEqual(rep["at"], old_at, "held report 'at' must stay the real reading time")
        self.assertEqual(rep["reading_at"], old_at, "actual reading time must be preserved")
        self.assertTrue(rep.get("held"), "held snapshot must be marked held")
        ok, why = d.can_take(c, "nuc2")
        self.assertIsNone(ok, "RAM reading is older than the last launch; must keep settling, got %r" % (why,))
        self.assertEqual(why, "settling")
        d.refresh_reports(c)                  # next poll succeeds with a post-launch reading
        self.assertFalse(d.reports["nuc2"].get("held"), "fresh probe clears the held flag")
        ok, why = d.can_take(c, "nuc2")
        self.assertTrue(ok, "fresh post-launch reading must clear settling, got %r" % (why,))


    def test_10_failed_post_launch_probe_holds_report_instead_of_offline(self):
        d, c = self.make_d()
        old_at = time.time() - 10
        d.reports = {"nuc2": {"at": old_at, "reading_at": old_at, "ram": 40.0, "worker_alive": True,
                              "jobs": {}, "pending": []}}
        d.jobs = {"j0": {"id": "j0", "state": "queued", "queued_at": 1, "difficulty": "easy", "title": "t"}}

        def fake_launch(cfg, j, name):
            d.jobs["j0"]["state"] = "running"
            d.jobs["j0"]["device"] = name
            d.last_launch[name] = time.time()
            return True

        d.launch = fake_launch
        self.sequence([None])
        d._dispatch_one_at_a_time(c)
        self.assertIn("nuc2", d.reports,
                      "one failed probe right after launch must not drop the held report to offline")
        rep = d.reports["nuc2"]
        self.assertEqual(rep["at"], old_at, "post-launch hold must not rewrite 'at' to now")
        self.assertTrue(rep.get("held"), "post-launch hold must mark the report held")
        ok, why = d.can_take(c, "nuc2")
        self.assertIsNone(ok, "held pre-launch RAM reading must keep the device settling")
        self.assertEqual(why, "settling")

    def test_12_tick_failed_probe_never_requeues_or_relaunches_running_job(self):
        # Review finding 1: after a launch, a failed probe holds the pre-launch snapshot whose jobs
        # map does not list the new job. tick() must not reconcile from that stale snapshot, so the
        # running job stays running and is not requeued, and nothing is relaunched.
        d, c = self.make_d()
        old_at = time.time() - 600
        d.reports = {"nuc2": {"at": old_at, "ram": 40.0, "worker_alive": True,
                              "jobs": {}, "pending": []}}
        d.jobs = {"j1": {"id": "j1", "key": "j1__a1", "state": "running", "device": "nuc2",
                         "difficulty": "easy", "title": "t", "started": old_at + 2,
                         "counted_attempts": 1, "retries": 0, "history": [], "attempts": [],
                         "last_progress": old_at + 2, "review": False}}
        d.last_launch = {"nuc2": old_at + 1}   # launch happened AFTER the last good reading
        launches = []
        d.launch = lambda cfg, j, name: launches.append((j["id"], name)) or True
        self.sequence([None])                  # tick's refresh_reports poll fails
        d.tick()
        j = d.jobs["j1"]
        self.assertEqual(j["state"], "running", "held stale report must not requeue a running job")
        self.assertEqual(j.get("retries", 0), 0, "job must not be requeued")
        self.assertEqual([h["event"] for h in j["history"]], [], "no requeue/supersede history")
        self.assertEqual(launches, [], "job must not be relaunched")
        rep = d.reports["nuc2"]
        self.assertTrue(rep.get("held"), "hysteresis hold marks the report held")
        self.assertEqual(rep["at"], old_at, "held report 'at' stays the real reading time")
        ok, why = d.can_take(c, "nuc2")
        self.assertEqual((ok, why), (None, "settling"), "held/unconfirmed worker must not take new work")

    def test_11_tick_path_saves_report_fails_and_survives_restart(self):
        # Review note 2 follow-up: prove the RUNNING dispatcher persists report_fails after a failed
        # poll with nothing else changed. tick() ends with self.save() unconditionally, so each failed
        # tick must be visible to a fresh D() built from STATEF (simulated restart between ticks).
        # Review note 1 follow-up: the last good presence snapshot is persisted and restored as held,
        # so a restart does not lose it and the dashboard does not publish "offline" before the
        # three-poll threshold is reached.
        import json
        self.sequence([good_rep(45), None, None, None])
        d, c = self.make_d()
        d.tick()                      # good poll, saved
        good_at = d.reports["nuc2"]["at"]
        self.assertEqual(disp.D().report_fails.get("nuc2", 0), 0)
        d.tick()                      # failed poll 1: only report_fails changed in this tick
        fresh1 = disp.D()             # real __init__ from STATEF, no manual save()
        self.assertEqual(fresh1.report_fails.get("nuc2"), 1,
                         "tick() must persist report_fails=1 after one failed poll")
        self.assertIn("nuc2", fresh1.reports,
                      "restart must restore the last good presence snapshot instead of losing it")
        self.assertTrue(fresh1.reports["nuc2"].get("held"),
                        "restored presence snapshot must be marked held (unconfirmed)")
        self.assertEqual(fresh1.reports["nuc2"]["at"], good_at,
                         "restored snapshot must keep the real reading time")
        fresh1.review = lambda c: None
        fresh1.tick()                 # failed poll 2 on the rebuilt dispatcher
        st1 = json.loads((self.tmp / "shared" / "device-router-status.json").read_text(encoding="utf-8"))
        self.assertNotIn("offline", st1["devices"]["nuc2"],
                         "second failed poll after restart must not publish offline past the threshold")
        self.assertIn("45", st1["devices"]["nuc2"],
                      "dashboard must still show the restored held RAM reading after restart")
        fresh2 = disp.D()
        self.assertEqual(fresh2.report_fails.get("nuc2"), 2,
                         "tick() must persist report_fails=2 after the second failed poll")
        self.assertIn("nuc2", fresh2.reports,
                      "second restart must still restore the held snapshot before the threshold")
        self.assertNotIn("nuc2", fresh2.down_since, "two failed polls must not mark the worker down yet")
        fresh2.review = lambda c: None
        fresh2.tick()                 # failed poll 3 on a second rebuild reaches max_fails
        st2 = json.loads((self.tmp / "shared" / "device-router-status.json").read_text(encoding="utf-8"))
        self.assertIn("offline", st2["devices"]["nuc2"],
                      "third failed poll in a row must publish offline")
        fresh3 = disp.D()
        self.assertEqual(fresh3.report_fails.get("nuc2"), 3)
        self.assertIn("nuc2", fresh2.down_since,
                      "counter restored across two restarts must hit max_fails on the third failed tick")
        self.assertNotIn("nuc2", fresh2.reports, "third failed tick marks the worker offline")
        self.assertNotIn("nuc2", fresh3.reports,
                         "offline worker must not be restored from STATEF as a held snapshot")

    def test_13_post_launch_probe_failures_use_shared_threshold(self):
        # Review note 2: a failed post-launch probe must count toward offline_after_failed_polls and
        # mark the device dead for mid-wait reads, exactly like a failed refresh_reports poll. Three
        # consecutive failures starting with the post-launch probe mark the worker offline.
        d, c = self.make_d()
        old_at = time.time() - 10
        d.reports = {"nuc2": {"at": old_at, "reading_at": old_at, "ram": 40.0, "worker_alive": True,
                              "jobs": {}, "pending": []}}
        d.jobs = {"j0": {"id": "j0", "state": "queued", "queued_at": 1, "difficulty": "easy", "title": "t"}}

        def fake_launch(cfg, j, name):
            d.jobs["j0"]["state"] = "running"
            d.jobs["j0"]["device"] = name
            d.last_launch[name] = time.time()
            return True

        d.launch = fake_launch
        self.sequence([None, None, None])
        d._dispatch_one_at_a_time(c)          # post-launch probe fails: failure 1
        self.assertEqual(d.report_fails.get("nuc2"), 1,
                         "failed post-launch probe must increment report_fails")
        self.assertIn("nuc2", d.dead_polls,
                      "failed post-launch probe must mark the device dead for mid-wait reads")
        self.assertIn("nuc2", d.reports, "failure 1 of 3 must hold the snapshot, not go offline")
        self.assertTrue(d.reports["nuc2"].get("held"))
        self.assertNotIn("nuc2", d.down_since)
        d.refresh_reports(c)                  # failure 2
        self.assertEqual(d.report_fails.get("nuc2"), 2)
        self.assertIn("nuc2", d.reports, "failure 2 of 3 must still hold the snapshot")
        d.refresh_reports(c)                  # failure 3 reaches max_fails
        self.assertEqual(d.report_fails.get("nuc2"), 3)
        self.assertNotIn("nuc2", d.reports,
                         "third consecutive failure starting with a post-launch probe marks offline")
        self.assertIn("nuc2", d.down_since)


if __name__ == "__main__":
    shutil.rmtree(TMP0, ignore_errors=True)
    unittest.main(verbosity=2)