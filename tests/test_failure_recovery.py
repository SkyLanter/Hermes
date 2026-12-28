#!/usr/bin/env python3
"""Failure-injection tests for automatic failure recovery (orchestrator + dispatcher).

Run from the repo root:
    python tests/test_failure_recovery.py

Covers the required failure injections:
  A. blocked piece: orchestrator auto-requeues an infra-failed piece with bounded retry and
     writes a clear terminal failure record when the retry cap is reached; a blocked plan
     relaunches on a transient note up to a cap, then gets one terminal failure record.
  B. orphaned queued piece: dispatcher adopts a queued job dir missing from its state and
     routes it in the same tick.
  C. stale lock: a claim/lock whose holder pid is dead is cleared, a live holder is kept, and
     the orchestrator tick clears stale claims before taking its lock.
  D. timed-out piece: dispatcher kills and requeues a timed-out running job, and writes a
     terminal failure record once the attempt cap is reached.
  E. failed launch: dispatcher reroutes a failed push to another worker; when every worker
     fails, launch retries stop at the cap with a clear terminal failure report (no spin).
"""
import copy
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))


def _stub(name, attrs):
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    sys.modules[name] = mod
    return mod


if "review_gate" not in sys.modules:
    _stub("review_gate", {
        "load_settings": lambda p: {"enabled": False, "reviewers": []},
        "collect": lambda *a, **k: None,
        "sticky": lambda plan: False,
        "reason": lambda plan: "",
        "tick": lambda *a, **k: "running",
        "filter_reports": lambda plan, reports, cfg, name=None: reports,
    })
if "review_runner" not in sys.modules:
    _stub("review_runner", {
        "busy": lambda p: False,
        "unsupported": lambda *a, **k: None,
        "launch": lambda *a, **k: None,
    })

import orchestrator as O  # noqa: E402
import recovery  # noqa: E402
import workflow_auto as W  # noqa: E402


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("dispatcher_recovery_tests", ROOT / "device-router" / "dispatcher.py")

PASS_RESULT = "Verdict: PASS\nreal checks ran\n"


# --------------------------------------------------------------------------- orchestrator helpers
class OrchHarness:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rec_orch_"))
        self.root = self.tmp / "root"
        self.od = self.root / "orchestrator"
        (self.od / "plans").mkdir(parents=True)
        (self.od / "inbox").mkdir()
        (self.od / "processed").mkdir()
        self.queue = self.root / "test-queue"
        self.results = self.root / "test-results"
        self.queue.mkdir()
        self.results.mkdir()
        self.logs = []

    def log(self, m):
        self.logs.append(str(m))

    def brief(self, stem, phase=1):
        return {"piece": "piece " + stem, "done_means": "proof in result.md", "kind": "coding",
                "phase": phase, "stem": stem, "queued": False}

    def write_plan(self, briefs, wid="W-TEST-REC", state="running"):
        plan = {"work_id": wid, "goal": "recovery failure injection", "state": state,
                "count": len(briefs), "briefs": briefs, "decided_at": O.now_s()}
        O.save_plan(self.root, plan)
        return plan

    def read_plan(self, wid="W-TEST-REC"):
        return O.read_json(self.od / "plans" / (wid + ".json"))

    def add_result(self, stem, state, result=None):
        d = self.results / ("20261226-000000-" + stem)
        d.mkdir(parents=True, exist_ok=True)
        (d / "status.json").write_text(json.dumps({"state": state, "device": "nuc3"}), encoding="utf-8")
        if result is not None:
            (d / "result.md").write_text(result, encoding="utf-8")
        (d / "brief.md").write_text("Verdict: PASS required\n", encoding="utf-8")
        return d

    def advance(self):
        O.advance(self.root, self.queue, self.results, self.log)

    def cleanup(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


# --------------------------------------------------------------------------- dispatcher helpers
def make_devices():
    return {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
            "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}


def make_cfg(**kw):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = make_devices()
    c["primary"] = "nuc2"
    c["balance_devices"] = ["nuc2", "nuc3"]
    c["difficulty_map"] = {"hard": ["nuc2", "nuc3"], "easy": ["nuc2", "nuc3"]}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    c["dispatch_wait_s"] = 0
    c["dispatch_wait_max_s"] = 0
    c["dead_confirm_s"] = 0
    c.update(kw)
    return c


def write_job(shared, jid, state="queued", **extra):
    d = shared / jid
    d.mkdir(parents=True, exist_ok=True)
    (d / "brief.md").write_text("# job " + jid + "\n\ndifficulty: hard\n", encoding="utf-8")
    st = {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
          "state": state, "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
          "stage": "coding", "queued_at": time.time() - 60, "game": jid, "history": [], "attempts": []}
    st.update(extra)
    (d / "status.json").write_text(json.dumps(st, indent=1), encoding="utf-8")
    return d


class DispEnv:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="rec_disp_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.pushes = []
        self.kills = []
        self.slacks = []
        self.orig = {}
        self.now = time.time()

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def install(self, cfg, jobs=None, push_ok=True):
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("PAUSED", self.tmp / "PAUSED")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        self.patch("slack", lambda c, text, job=None: self.slacks.append(text))

        def fake_report(name, dev):
            return {"at": time.time() + 5, "ram": 40, "worker_alive": True, "jobs": {}, "pending": [],
                    "hostname": name}

        self.patch("report", fake_report)

        def fake_push(name, dev, key, src):
            self.pushes.append((name, key))
            if callable(push_ok):
                return bool(push_ok(name, key))
            return bool(push_ok)

        self.patch("push_brief", fake_push)

        def fake_kill(dev, pid):
            self.kills.append((dev.get("ssh") or dev.get("name"), pid))
            return True

        self.patch("kill_pid", fake_kill)
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in (jobs or [])}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        d.dead_pending = {}
        d.selfreview_wait = {}
        d.review = lambda c: None
        self.d = d
        return d

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


# --------------------------------------------------------------------------- A. blocked piece
class TestBlockedPieceRecovery(unittest.TestCase):
    def setUp(self):
        self.h = OrchHarness()
        self._orig_now = O._now
        self.now = 1000.0
        O._now = lambda: self.now
        (self.h.od / "retry-config.json").write_text(
            json.dumps({"max_retries": 2, "base_delay_s": 1, "max_delay_s": 1}), encoding="utf-8")

    def tearDown(self):
        O._now = self._orig_now
        self.h.cleanup()

    def test_infra_failed_piece_requeues_then_terminal_at_cap(self):
        s1, s2 = "o-bbbbbbbbbbbb-p1s1", "o-bbbbbbbbbbbb-p1s2"
        self.h.write_plan([self.h.brief(s1), self.h.brief(s2)])
        self.h.add_result(s1, "failed", None)      # blocked piece: worker died, no result
        self.h.add_result(s2, "done", PASS_RESULT)
        self.h.advance()
        plan = self.h.read_plan()
        self.assertEqual(plan["state"], "running", "infra-failed piece is auto-retried, plan not blocked")
        self.assertEqual(plan["briefs"][0]["stem"], s1 + "r1")
        self.assertEqual(plan["briefs"][0]["retry_count"], 1)
        self.assertNotIn("terminal_failure", plan)

        self.now += 5
        self.h.advance()
        self.assertTrue((self.h.queue / (s1 + "r1.md")).exists(), "retried brief must reach the queue")

        # second failure: last allowed retry
        self.h.add_result(s1 + "r1", "failed", None)
        self.h.advance()
        plan = self.h.read_plan()
        self.assertEqual(plan["briefs"][0]["stem"], s1 + "r2")
        self.assertEqual(plan["briefs"][0]["retry_count"], 2)

        # third failure: cap reached, bounded terminal report, no r3
        self.h.add_result(s1 + "r2", "failed", None)
        self.h.advance()
        plan = self.h.read_plan()
        self.assertEqual(plan["state"], "blocked")
        self.assertEqual(plan["briefs"][0]["stem"], s1 + "r2", "no retry past the cap")
        self.assertIn("terminal_failure", plan)
        tf = plan["terminal_failure"]
        self.assertEqual(tf["kind"], "piece-retries")
        self.assertEqual(tf["attempts"], 2)
        self.assertIn("retry cap (2) reached", tf["reason"])
        self.assertTrue(any("RECOVERY terminal failure" in m for m in self.h.logs))
        # advancing again never schedules another retry
        self.h.advance()
        self.assertEqual(self.h.read_plan()["briefs"][0]["stem"], s1 + "r2")

    def test_multiple_terminal_failures_keep_history_and_persist_each_branch(self):
        s1, s2 = "o-cccccccccccc-p1s1", "o-cccccccccccc-p1s2"
        self.h.write_plan([dict(self.h.brief(s1), retry_count=2),
                           dict(self.h.brief(s2), retry_count=2)])
        self.h.add_result(s1, "failed", None)
        self.h.add_result(s2, "failed", None)
        real_save = O.save_plan
        snapshots = []

        def counting_save(root, plan, *a, **k):
            snapshots.append((len(plan.get("terminal_failures") or []),
                              [r["stem"] for r in plan.get("terminal_failures") or []],
                              (plan.get("terminal_failure") or {}).get("stem")))
            return real_save(root, plan, *a, **k)

        O.save_plan = counting_save
        try:
            self.h.advance()
        finally:
            O.save_plan = real_save
        plan = self.h.read_plan()
        self.assertEqual([r["stem"] for r in plan["terminal_failures"]], [s1, s2],
                         "every piece terminal failure stays in the plan history")
        self.assertEqual(plan["terminal_failure"]["stem"], s1,
                         "the first piece's terminal failure summary is not overwritten")
        self.assertIn("retry cap (2) reached", plan["terminal_failure"]["reason"])
        # A save_plan call happens inside each terminal-failure branch (2) plus the tick save (1).
        self.assertGreaterEqual(len(snapshots), 3, "plan is saved right inside each terminal branch")
        self.assertEqual([s[0] for s in snapshots[:3]], [1, 2, 2],
                         "first branch saved after piece 1, second after piece 2")
        self.assertEqual([s[2] for s in snapshots[:3]], [s1, s1, s1],
                         "summary saved is the first piece's on every save")

    def test_relaunch_save_failure_is_logged_and_flagged(self):
        reports = []

        def bad_save(wid, plan):
            raise OSError("disk full")

        class Ops:
            def relaunch(self, wid, plan):
                pass

            def get_plan(self, wid):
                return {"state": "blocked"}

        plan = {"work_id": "W-BLK-FAIL", "state": "blocked", "note": "worker timed out"}
        st = {"relaunches": {"W-BLK-FAIL": {"count": W.RELAUNCH_LIMIT, "at": 0}}}
        self.assertEqual(
            W.relaunch_blocked([plan], st, Ops().relaunch, Ops().get_plan, 1000.0,
                               save_plan=bad_save, report=reports.append), [])
        self.assertIn("terminal_failure", plan)
        self.assertTrue(plan.get("terminal_failure_persist_failed"),
                        "a failed persist leaves a visible flag on the plan")
        self.assertIn("OSError: disk full", plan.get("terminal_failure_persist_error", ""))
        self.assertTrue(any("save_plan ERROR" in r and "W-BLK-FAIL" in r and "disk full" in r
                            for r in reports), "save failure is logged, not swallowed")

    def test_blocked_plan_relaunch_is_bounded_and_reports_terminal(self):
        class Ops:
            def __init__(self):
                self.calls, self.saved = [], {}

            def relaunch(self, wid, plan):
                self.calls.append(wid)

            def get_plan(self, wid):
                return {"state": "running"}

            def save_plan(self, wid, plan):
                self.saved[wid] = copy.deepcopy(plan)

        ops, st = Ops(), {}
        plan = {"work_id": "W-BLK", "state": "blocked", "note": "worker timed out"}
        now = 100.0
        self.assertEqual(W.relaunch_blocked([plan], st, ops.relaunch, ops.get_plan, now,
                                            save_plan=ops.save_plan), ["W-BLK"])
        now += W.RELAUNCH_COOLDOWN_S + 1
        self.assertEqual(W.relaunch_blocked([plan], st, ops.relaunch, ops.get_plan, now,
                                            save_plan=ops.save_plan), ["W-BLK"])
        now += W.RELAUNCH_COOLDOWN_S + 1
        self.assertEqual(W.relaunch_blocked([plan], st, ops.relaunch, ops.get_plan, now,
                                            save_plan=ops.save_plan), [], "relaunch limit stops retries")
        self.assertIn("terminal_failure", plan)
        self.assertEqual(plan["terminal_failure"]["kind"], "plan-relaunch")
        self.assertIn("relaunch limit (2) reached", plan["terminal_failure"]["reason"])
        self.assertIn("W-BLK", ops.saved, "terminal failure record is persisted")
        self.assertEqual(len(ops.calls), 2)


# --------------------------------------------------------------------------- B. orphaned queued
class TestOrphanQueuedRecovery(unittest.TestCase):
    def test_orphan_queued_piece_adopted_and_routed(self):
        env = DispEnv()
        self.addCleanup(env.restore)
        d = env.install(make_cfg())
        jid = "20261227-010000-o-orphan0001-p1s1"
        write_job(env.tmp / "shared", jid, state="queued")
        self.assertEqual(d.jobs, {})
        d.tick()
        self.assertIn(jid, d.jobs)
        j = d.jobs[jid]
        self.assertEqual(j["state"], "running")
        self.assertIn(j["device"], ("nuc2", "nuc3"))
        self.assertEqual(env.pushes, [(j["device"], jid + "__a1")])
        self.assertTrue(any(h.get("event") == "adopted-orphan" for h in j["history"]))


# --------------------------------------------------------------------------- C. stale lock
class TestStaleLockRecovery(unittest.TestCase):
    def test_stale_claim_and_pid_lock_cleared_live_kept(self):
        tmp = Path(tempfile.mkdtemp(prefix="rec_lock_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        dead, live = 999991, 424242
        (tmp / "old.json.claim").write_text(f"{dead} 1700000000\n", encoding="utf-8")
        (tmp / "live.json.claim").write_text(f"{live} 1700000000\n", encoding="utf-8")
        (tmp / "dead.pid").write_text(json.dumps({"pid": dead}), encoding="utf-8")
        (tmp / "live.lock").write_text(json.dumps({"pid": live}), encoding="utf-8")
        (tmp / "orchestrator.lock").write_text("", encoding="utf-8")
        cleared = recovery.clear_stale_locks(tmp, pid_alive_fn=lambda p: int(p) == live)
        names = sorted(p.name for p in cleared)
        self.assertEqual(names, ["dead.pid", "old.json.claim"])
        self.assertTrue((tmp / "live.json.claim").exists(), "live holder claim is never cleared")
        self.assertTrue((tmp / "live.lock").exists(), "live holder lock is never cleared")
        self.assertTrue((tmp / "orchestrator.lock").exists(), "empty OS byte lock file is left alone")

    def test_old_unreadable_claim_is_stale(self):
        tmp = Path(tempfile.mkdtemp(prefix="rec_lock2_"))
        self.addCleanup(lambda: shutil.rmtree(tmp, ignore_errors=True))
        p = tmp / "unknown.json.claim"
        p.write_text("not-a-pid\n", encoding="utf-8")
        old = time.time() - recovery.CLAIM_STALE_S - 60
        os.utime(p, (old, old))
        self.assertTrue(recovery.is_stale_lock(p, pid_alive_fn=lambda p: True))
        cleared = recovery.clear_stale_locks(tmp, pid_alive_fn=lambda p: True)
        self.assertEqual([x.name for x in cleared], ["unknown.json.claim"])

    def test_orchestrator_tick_clears_stale_claim_before_processing(self):
        h = OrchHarness()
        self.addCleanup(h.cleanup)
        inbox = h.od / "inbox" / "W-STALE.json"
        inbox.write_text(json.dumps({"id": "W-STALE", "goal": "x", "parts": []}), encoding="utf-8")
        stale = h.od / "inbox" / "W-STALE.json.claim"
        stale.write_text("999999 1700000000", encoding="utf-8")
        orig_rl, orig_ht = O.review_loop_hook.tick, O.hyper_wire.host_tick
        O.review_loop_hook.tick = lambda *a, **k: None
        O.hyper_wire.host_tick = lambda *a, **k: None
        try:
            rc = O.tick_once(h.root, manager_cmd=[sys.executable, "-c", "pass"], log=h.log)
        finally:
            O.review_loop_hook.tick = orig_rl
            O.hyper_wire.host_tick = orig_ht
        self.assertEqual(rc, 0)
        self.assertFalse(stale.exists(), "tick must clear the stale claim left by a dead holder")
        self.assertTrue(any("RECOVERY cleared stale lock" in m for m in h.logs))
        # the same inbox file can now be claimed
        claim = O.claim_inbox_file(inbox)
        self.assertIsNotNone(claim)
        if claim is not None:
            claim.unlink(missing_ok=True)


# --------------------------------------------------------------------------- D. timed-out piece
class TestTimedOutPieceRecovery(unittest.TestCase):
    def _setup(self, counted):
        env = DispEnv()
        self.addCleanup(env.restore)
        j = {"id": "j-timeout", "title": "timeout job", "difficulty": "hard", "review": False,
             "notify": False, "state": "running", "attempt": 1, "counted_attempts": counted,
             "retries": 0, "review_loops": 0, "stage": "coding", "queued_at": time.time() - 1000,
             "game": "j", "device": "nuc2", "key": "j-timeout__a1",
             "started": time.time() - 600, "last_progress": time.time(), "history": [], "attempts": []}
        cfg = make_cfg(job_timeout_min=1, max_attempts=2, stall_flag_min=999, stall_kill_min=999)
        d = env.install(cfg, [j])
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 40, "worker_alive": True,
                             "jobs": {"j-timeout__a1": {"state": "running", "pid": 4321,
                                                        "last_activity": time.time()}}, "pending": []}
        return env, d, cfg, j

    def test_timeout_kills_and_requeues_then_terminal_at_cap(self):
        env, d, cfg, j = self._setup(counted=1)
        d.collect(cfg)
        self.assertEqual(env.kills, [("nuc2", 4321)], "timed-out worker pid is killed")
        self.assertEqual(j["state"], "queued", "timed-out piece is auto-requeued while under cap")
        self.assertNotIn("terminal_failure", j)
        self.assertTrue(any(h.get("event") == "timeout" for h in j["history"]))
        self.assertEqual(j["attempts"][-1]["state"], "timed-out")
        self.assertTrue(any("TIMEOUT j-timeout" in line for line in env_log(env).splitlines()))

        # second timeout at the attempt cap: bounded terminal report, no requeue
        j.update(state="running", device="nuc2", key="j-timeout__a2", counted_attempts=2,
                 started=time.time() - 600)
        d.reports["nuc2"]["jobs"] = {"j-timeout__a2": {"state": "running", "pid": 4322,
                                                       "last_activity": time.time()}}
        d.collect(cfg)
        self.assertEqual(j["state"], "failed")
        self.assertEqual(j["terminal_failure"]["kind"], "attempts")
        self.assertIn("timeout", j["terminal_failure"]["reason"])
        self.assertIn("max attempts (2) reached", j["terminal_failure"]["reason"])
        self.assertEqual(j["attempts"][-1]["state"], "timed-out")
        self.assertTrue(any("TERMINAL-FAILURE j-timeout" in line for line in env_log(env).splitlines()))


def env_log(env):
    p = env.tmp / "base" / "dispatcher.log"
    return p.read_text(encoding="utf-8") if p.exists() else ""


# --------------------------------------------------------------------------- D2. stuck/stalled piece
class TestStuckPieceRecovery(unittest.TestCase):
    def test_stalled_piece_killed_and_requeued(self):
        env = DispEnv()
        self.addCleanup(env.restore)
        j = {"id": "j-stuck", "title": "stuck job", "difficulty": "hard", "review": False,
             "notify": False, "state": "running", "attempt": 1, "counted_attempts": 1,
             "retries": 0, "review_loops": 0, "stage": "coding", "queued_at": time.time() - 1000,
             "game": "j", "device": "nuc2", "key": "j-stuck__a1",
             "started": time.time() - 100, "last_progress": time.time(), "history": [], "attempts": [],
             "stall_sec": 1, "stall_kill_sec": 2}
        cfg = make_cfg(max_attempts=3)
        d = env.install(cfg, [j])
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 40, "worker_alive": True,
                             "jobs": {"j-stuck__a1": {"state": "running", "pid": 5555,
                                                      "last_activity": time.time() - 60}},
                             "pending": []}
        d.collect(cfg)
        self.assertEqual(env.kills, [("nuc2", 5555)], "stalled pid is killed")
        self.assertEqual(j["state"], "queued", "stalled piece is requeued")
        self.assertTrue(any(h.get("event") == "stalled" for h in j["history"]))
        self.assertEqual(j["attempts"][-1]["state"], "stalled")


# --------------------------------------------------------------------------- E. failed launch
class TestFailedLaunchRecovery(unittest.TestCase):
    def test_failed_launch_reroutes_to_other_worker(self):
        env = DispEnv()
        self.addCleanup(env.restore)
        jid = "j-reroute"
        j = {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
             "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
             "stage": "coding", "queued_at": time.time() - 60, "game": jid, "history": [], "attempts": []}
        d = env.install(make_cfg(max_launch_retries=3, launch_retry_cooldown_s=0), [j],
                        push_ok=lambda name, key: name != "nuc2")
        write_job(env.tmp / "shared", jid, state="queued")
        d.tick()
        self.assertEqual(j["state"], "running", "rerouted launch succeeds on the other worker")
        self.assertEqual(j["device"], "nuc3")
        self.assertEqual([p[0] for p in env.pushes], ["nuc2", "nuc3"], "nuc2 failed then rerouted to nuc3")
        self.assertEqual(j["launch_failures"], 0, "successful launch clears earlier launch failures")
        self.assertEqual(j["launch_failed_devices"], [], "successful launch clears failed device list")
        self.assertEqual(j["launch_retry_at"], 0, "successful launch clears launch retry cooldown")
        self.assertNotIn("terminal_failure", j)
        self.assertEqual(j["counted_attempts"], 1, "only the successful launch is counted as an attempt")
        events = [h.get("event") for h in j["history"]]
        self.assertIn("launch-failed", events)
        self.assertIn("start", events)

    def test_all_workers_fail_stops_at_cap_with_terminal_report(self):
        env = DispEnv()
        self.addCleanup(env.restore)
        jid = "j-launch-cap"
        j = {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
             "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
             "stage": "coding", "queued_at": time.time() - 60, "game": jid, "history": [], "attempts": []}
        d = env.install(make_cfg(max_launch_retries=2, launch_retry_cooldown_s=0), [j], push_ok=False)
        write_job(env.tmp / "shared", jid, state="queued")
        d.tick()
        self.assertEqual(j["state"], "failed", "bounded retry stops the launch loop")
        self.assertEqual(j["terminal_failure"]["kind"], "launch")
        self.assertEqual(j["terminal_failure"]["tries"], 2)
        self.assertIn("launch failed", j["terminal_failure"]["reason"])
        self.assertEqual(len(env.pushes), 2, "one attempt per worker, then terminal")
        self.assertTrue(any("TERMINAL-FAILURE " + jid in line for line in env_log(env).splitlines()))
        d.tick()
        self.assertEqual(len(env.pushes), 2, "terminal failure never spins on the next tick")

    def test_failed_launch_respects_cooldown_then_retries(self):
        env = DispEnv()
        self.addCleanup(env.restore)
        jid = "j-launch-cool"
        j = {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
             "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
             "stage": "coding", "queued_at": time.time() - 60, "game": jid, "history": [], "attempts": []}
        d = env.install(make_cfg(max_launch_retries=4, launch_retry_cooldown_s=120), [j], push_ok=False)
        write_job(env.tmp / "shared", jid, state="queued")
        d.tick()
        self.assertEqual(j["state"], "queued")
        self.assertEqual(len(env.pushes), 2, "both workers tried once this tick")
        self.assertNotIn("terminal_failure", j)
        d.tick()
        self.assertEqual(len(env.pushes), 2, "cooldown blocks an immediate retry")
        j["launch_retry_at"] = time.time() - 1
        d.tick()
        self.assertEqual(len(env.pushes), 4, "retry resumes after the cooldown")


# --------------------------------------------------------------------------- F. review fixes for PR #82
class TestDispatcherReviewFixes(unittest.TestCase):
    def _job(self, jid):
        return {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
                "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
                "stage": "coding", "queued_at": time.time() - 60, "game": jid, "history": [], "attempts": []}

    def test_successful_launch_clears_failures_so_old_blips_do_not_accumulate(self):
        env = DispEnv()
        self.addCleanup(env.restore)
        jid = "j-cleared"
        j = self._job(jid)
        j.update({"launch_failures": 2, "launch_failed_devices": ["nuc2"], "launch_retry_at": time.time() + 999})
        cfg = make_cfg(max_launch_retries=3, launch_retry_cooldown_s=0)
        d = env.install(cfg, [j], push_ok=True)
        write_job(env.tmp / "shared", jid)
        prep = d._prepare_launch(cfg, j, "nuc3")
        d._commit_launch(cfg, j, "nuc3", prep, notify=False)
        self.assertEqual(j["launch_failures"], 0)
        self.assertEqual(j["launch_failed_devices"], [])
        self.assertEqual(j["launch_retry_at"], 0)
        # Two later unrelated push blips must not hit the cap of 3 from the stale count of 2.
        self.assertTrue(d.record_launch_failure(cfg, j, "nuc2", "push failed"))
        self.assertTrue(d.record_launch_failure(cfg, j, "nuc2", "push failed"))
        self.assertNotIn("terminal_failure", j)
        self.assertEqual(j["launch_failures"], 2)
        # A successful launch after those blips resets everything again.
        prep2 = d._prepare_launch(cfg, j, "nuc3")
        d._commit_launch(cfg, j, "nuc3", prep2, notify=False)
        self.assertEqual(j["launch_failures"], 0)
        self.assertEqual(j["launch_failed_devices"], [])
        self.assertEqual(j["launch_retry_at"], 0)

    def test_terminal_failure_without_matching_attempt_does_not_add_bogus_attempt(self):
        env = DispEnv()
        self.addCleanup(env.restore)
        jid = "j-no-attempt"
        j = self._job(jid)
        j["attempts"] = [{"key": jid + "__a1", "state": "running", "attempt": 1}]
        j["key"] = None  # launch-cap path: the job never ran, so no attempt matches key None
        cfg = make_cfg(max_launch_retries=1, launch_retry_cooldown_s=0)
        d = env.install(cfg, [j], push_ok=False)
        write_job(env.tmp / "shared", jid)
        d._set_terminal_failure(cfg, j, "launch failed", "launch", {"tries": 1})
        self.assertEqual(j["state"], "failed")
        self.assertEqual(j["terminal_failure"]["kind"], "launch")
        self.assertEqual(len(j["attempts"]), 1, "no bogus attempt appended for key None")
        self.assertEqual(j["attempts"][0]["state"], "running", "unrelated attempt left untouched")
        self.assertTrue(any(h.get("event") == "terminal-failure" for h in j["history"]))
        # With a matching attempt the existing mark_attempt behaviour still applies.
        j2 = self._job(jid + "b")
        j2["key"] = jid + "b__a1"
        j2["attempts"] = [{"key": j2["key"], "state": "timed-out", "attempt": 1}]
        d._set_terminal_failure(cfg, j2, "timed out", "attempts", {"tries": 1})
        self.assertEqual(j2["attempts"][0]["state"], "timed-out", "matching timed-out attempt state kept")

    def test_prepare_launch_is_side_effect_free_and_failed_push_does_not_skip_numbering(self):
        env = DispEnv()
        self.addCleanup(env.restore)
        jid = "j-prep"
        j = self._job(jid)
        j["attempt"] = 1
        j["counted_attempts"] = 1
        j["key"] = jid + "__a1"
        j["attempts"] = [{"key": jid + "__a1", "state": "failed", "attempt": 1}]
        j["history"] = [{"t": 1.0, "event": "requeue", "why": "test"}]
        cfg = make_cfg(max_launch_retries=5, launch_retry_cooldown_s=0)
        d = env.install(cfg, [j], push_ok=lambda name, key: name == "nuc3")
        write_job(env.tmp / "shared", jid, state="queued")
        before = copy.deepcopy({k: j.get(k) for k in ("attempt", "key", "state", "attempts", "history", "counted_attempts")})
        prep = d._prepare_launch(cfg, j, "nuc2")
        self.assertEqual(prep["attempt"], 2)
        self.assertEqual(prep["key"], jid + "__a2")
        self.assertEqual({k: j.get(k) for k in before}, before, "_prepare_launch must not mutate the job")
        self.assertEqual(env.kills, [], "_prepare_launch must not kill anything")
        # Push fails on nuc2: the job stays untouched and the reroute computes the same key.
        self.assertFalse(d.launch(cfg, j, "nuc2"))
        self.assertEqual(j["key"], jid + "__a1")
        self.assertEqual(j["attempt"], 1)
        self.assertEqual(len(j["attempts"]), 1)
        self.assertFalse(any(h.get("event") == "superseded" for h in j["history"]))
        self.assertEqual(env.pushes[-1], ("nuc2", jid + "__a2"))
        self.assertTrue(d.launch(cfg, j, "nuc3"))
        self.assertEqual(env.pushes[-1], ("nuc3", jid + "__a2"), "reroute reuses attempt/key numbering")
        self.assertEqual(j["key"], jid + "__a2")
        self.assertEqual(j["attempt"], 2)
        self.assertEqual(j["state"], "running")
        self.assertEqual(sum(1 for h in j["history"] if h.get("event") == "superseded"), 1)
        self.assertEqual([a["key"] for a in j["attempts"]], [jid + "__a1", jid + "__a2"])
        self.assertEqual(j["attempts"][0]["state"], "superseded")


if __name__ == "__main__":
    unittest.main(verbosity=2)
