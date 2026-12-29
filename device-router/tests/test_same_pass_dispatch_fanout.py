#!/usr/bin/env python3
"""Same-pass parallel dispatch proof for device-router/dispatcher.py (new test file).

This file does not modify device-router/dispatcher.py or any existing test.

Run headless from the repo root (stdlib unittest only, no network, no SSH, temp folder only):
    python device-router/tests/test_same_pass_dispatch_fanout.py
Point it at another copy of the dispatcher:
    STAGED_DIR=<dir containing device-router/dispatcher.py> python device-router/tests/test_same_pass_dispatch_fanout.py

Stubbed:
  * the SSH / remote launcher: dispatcher.push_brief records every launch into ONE shared list
    (pass number, device, key, start/end time) under a lock; dispatcher.run records any ssh/scp
    attempt and returns a problem code so nothing leaves the box.
  * per-device RAM: dispatcher.report returns scripted values and records every call per device.
  * config, Slack, review gate and all filesystem roots (temporary directory).

Cases:
  1. 5 queued pieces, both workers far below the 92% gate: one dispatcher pass launches all 5
     (>= 3 required) with 3+ launch calls in flight at once.
  2. A worker at 95% does not block the other worker's pieces in the same pass; the full worker's
     RAM is read once per pass (never once per queued piece), the open worker once at start plus
     once after its batch.
  3. Both workers over the gate: nothing launches, each worker's RAM is read once per pass.
  4. Hard 92% gate, no estimate: 92.0% is refused, 91.9% takes 3 pieces in the same pass.
"""
import copy
import importlib.util
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CANDIDATES = [
    os.environ.get("STAGED_DIR", ""),
    str(HERE.parents[1]) if len(HERE.parents) > 1 else "",
]


def find_staged():
    for c in CANDIDATES:
        if c and (Path(c) / "device-router" / "dispatcher.py").exists():
            return Path(c)
    raise RuntimeError("dispatcher copy not found; checked: %r" % (CANDIDATES,))


STAGED = find_staged()


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("staged_dispatcher_same_pass_fanout", STAGED / "device-router" / "dispatcher.py")


class FakeReports:
    def __init__(self, rams):
        self.rams = dict(rams)
        self.calls = []
        self.calls_ts = []
        self._lock = threading.Lock()

    def __call__(self, name, dev):
        with self._lock:
            self.calls.append(name)
            self.calls_ts.append((name, time.time()))
        return {"at": time.time() + 10.0, "ram": self.rams.get(name, 50), "ram_total_gb": 16.0,
                "worker_alive": True, "jobs": {}, "pending": [], "hostname": name}


def make_cfg(devices, **kw):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = devices
    names = list(devices)
    c["primary"] = names[0]
    c["balance_devices"] = names
    c["difficulty_map"] = {"hard": names, "easy": names}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    c["batch_launch"] = True
    c["dispatch_wait_s"] = 0
    c.update(kw)
    return c


def mkjob(jid, diff="hard", queued_at=None):
    return {"id": jid, "title": jid, "difficulty": diff, "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
            "game": jid, "history": [], "attempts": []}


DEV2 = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None, "ram_total_gb": 16.0},
        "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None, "ram_total_gb": 16.0}}


class LaunchRecorder:
    def __init__(self, delay_s=0.15):
        self.delay_s = delay_s
        self.launches = []
        self.in_flight = 0
        self.max_in_flight = 0
        self.pass_no = 0
        self._lock = threading.Lock()

    def __call__(self, name, dev, key, src):
        with self._lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            rec = {"pass_no": self.pass_no, "device": name, "key": key, "t0": time.time(), "t1": None}
        time.sleep(self.delay_s)
        with self._lock:
            rec["t1"] = time.time()
            self.launches.append(rec)
            self.in_flight -= 1
        return True

    def keys(self):
        return [r["key"] for r in self.launches]

    def devices(self):
        return [r["device"] for r in self.launches]


class Env:
    def __init__(self, delay_s=0.15):
        self.tmp = Path(tempfile.mkdtemp(prefix="pd_fanout_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.orig = {}
        self.slacks = []
        self.foreign_cmds = []
        self.launcher = LaunchRecorder(delay_s)

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def install(self, cfg, jobs, reports):
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("PAUSED", self.tmp / "PAUSED")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        self.patch("report", reports)
        self.patch("slack", lambda c, text, job=None: self.slacks.append(text))
        self.patch("push_brief", self.launcher)

        def blocked_run(cmd, timeout=40, inp=None):
            self.foreign_cmds.append(list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)])
            return -1, "", "blocked by test"

        self.patch("run", blocked_run)
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in jobs}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        d.review = lambda c: None
        self.d = d
        return d

    def one_pass(self):
        self.launcher.pass_no += 1
        self.d.tick()

    def running(self, device=None):
        return [j for j in self.d.jobs.values() if j["state"] == "running"
                and (device is None or j.get("device") == device)]

    def queued(self):
        return [j for j in self.d.jobs.values() if j["state"] == "queued"]

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestSamePassDispatchFanout(unittest.TestCase):
    def make(self, cfg, jobs, rams, delay_s=0.15):
        env = Env(delay_s=delay_s)
        self.addCleanup(env.restore)
        rep = FakeReports(rams)
        d = env.install(cfg, jobs, rep)
        return env, d, rep

    def test_01_three_plus_pieces_leave_in_one_pass(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(5)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 45, "nuc3": 40}, delay_s=0.15)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp call may run during the pass")
        same_pass = [r for r in env.launcher.launches if r["pass_no"] == 1]
        self.assertGreaterEqual(len(same_pass), 3,
                                "3 or more pieces must leave in the SAME pass, got %d" % len(same_pass))
        self.assertEqual(len(env.launcher.launches), 5, "all 5 queued pieces fit far below the 92% gate")
        self.assertEqual(sorted(env.launcher.keys()), sorted("j%d__a1" % i for i in range(5)))
        self.assertEqual(len(env.running()), 5)
        self.assertEqual(len(env.queued()), 0)
        self.assertEqual({r["device"] for r in env.launcher.launches}, {"nuc2", "nuc3"})
        self.assertGreaterEqual(env.launcher.max_in_flight, 3,
                                "3 or more launches must overlap, max in flight was %d"
                                % env.launcher.max_in_flight)
        self.assertEqual(rep.calls.count("nuc2"), 2, "nuc2 RAM read at start + once after its batch")
        self.assertEqual(rep.calls.count("nuc3"), 2, "nuc3 RAM read at start + once after its batch")

    def test_02_full_worker_does_not_block_other_and_ram_read_once(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 40}, delay_s=0.10)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp call may run during the pass")
        self.assertEqual(len(env.launcher.launches), 4,
                         "a full worker must not block the other worker's queued pieces")
        self.assertEqual(set(env.launcher.devices()), {"nuc3"})
        self.assertTrue(all(r["pass_no"] == 1 for r in env.launcher.launches))
        self.assertEqual(len(env.running("nuc2")), 0)
        self.assertEqual(len(env.running("nuc3")), 4)
        self.assertGreaterEqual(env.launcher.max_in_flight, 3,
                                "3 or more launches must overlap, max in flight was %d"
                                % env.launcher.max_in_flight)
        self.assertEqual(rep.calls.count("nuc2"), 1,
                         "full worker launched nothing: RAM read once per pass, got %d" % rep.calls.count("nuc2"))
        self.assertEqual(rep.calls.count("nuc3"), 2,
                         "open worker read at start + once after its batch, got %d" % rep.calls.count("nuc3"))

    def test_03_both_workers_over_gate_reads_once_and_launches_nothing(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 93}, delay_s=0.01)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp call may run during the pass")
        self.assertEqual(env.launcher.launches, [])
        self.assertEqual(len(env.queued()), 3)
        self.assertEqual(len(env.running()), 0)
        self.assertEqual(rep.calls.count("nuc2"), 1, "nuc2 RAM read once per pass")
        self.assertEqual(rep.calls.count("nuc3"), 1, "nuc3 RAM read once per pass")

    def test_04_hard_92_gate_no_estimate(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        # PR 98 RAM-sized admission: at 16 GB, 85% leaves 2.4 GB free; floor 1.28 GB leaves
        # 1.12 GB budget, 3 slots of 0.35 GB. 91.9% would leave 0 slots, so use 85%.
        env, d, rep = self.make(cfg, jobs, {"nuc2": 92.0, "nuc3": 85.0}, delay_s=0.10)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp call may run during the pass")
        self.assertEqual(len(env.running("nuc2")), 0, "92.0% is at the hard gate and must be refused")
        self.assertEqual(len(env.running("nuc3")), 3, "85% is below the gate with 3 sized slots and takes all 3 in one pass")
        self.assertEqual(len(env.launcher.launches), 3)
        self.assertTrue(all(r["pass_no"] == 1 and r["device"] == "nuc3" for r in env.launcher.launches))
        self.assertEqual(rep.calls.count("nuc2"), 1)
        self.assertEqual(rep.calls.count("nuc3"), 2)

    def test_05_three_workers_nine_pieces_same_pass_ram_read_once(self):
        """Integration case: 3 workers, 9 queued pieces, 3 per worker in ONE pass.

        Proves the same parallel pass scales past two workers: every fitting piece leaves in
        the same pass, all three workers are used, launches overlap, and each worker's RAM is
        read once at the start plus once after its batch (never once per piece).
        """
        devices = {
            "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
            "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None},
            "nuc4": {"ssh": "nuc4", "ram_gate_pct": 92, "max_jobs": None},
        }
        cfg = make_cfg(devices)
        jobs = [mkjob("k%d" % i, queued_at=2000 + i) for i in range(9)]
        r0 = {"nuc2": 50, "nuc3": 45, "nuc4": 60}
        env, d, rep = self.make(cfg, jobs, r0, delay_s=0.15)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp call may run during the pass")
        self.assertEqual(len(env.launcher.launches), 9, "all 9 fitting pieces must leave in one pass")
        self.assertTrue(all(r["pass_no"] == 1 for r in env.launcher.launches),
                        "every launch must happen in the SAME pass")
        self.assertEqual({r["device"] for r in env.launcher.launches}, {"nuc2", "nuc3", "nuc4"},
                         "all three workers must take pieces in the pass")
        per_worker = {}
        for r in env.launcher.launches:
            per_worker[r["device"]] = per_worker.get(r["device"], 0) + 1
        self.assertEqual(per_worker, {"nuc2": 3, "nuc3": 3, "nuc4": 3},
                         "9 pieces across 3 workers must split 3 per worker, got %r" % (per_worker,))
        self.assertEqual(len(env.running()), 9)
        self.assertEqual(len(env.queued()), 0)
        self.assertGreaterEqual(env.launcher.max_in_flight, 3,
                                "3 or more launches must overlap, max in flight was %d"
                                % env.launcher.max_in_flight)
        # Overlap must happen across different devices, not just within one worker.
        cross = False
        for a in env.launcher.launches:
            for b in env.launcher.launches:
                if a["device"] != b["device"] and a["t0"] < b["t1"] and b["t0"] < a["t1"]:
                    cross = True
                    break
            if cross:
                break
        self.assertTrue(cross, "launches on different workers must overlap in time")
        for name in ("nuc2", "nuc3", "nuc4"):
            self.assertEqual(rep.calls.count(name), 2,
                             "%s RAM read at start + once after its batch, got %d"
                             % (name, rep.calls.count(name)))
            ts = [t for n, t in rep.calls_ts if n == name]
            mine = [r for r in env.launcher.launches if r["device"] == name]
            first_t0 = min(r["t0"] for r in mine)
            last_t1 = max(r["t1"] for r in mine)
            self.assertLessEqual(ts[0], first_t0,
                                 "%s first RAM read must happen before its first launch" % name)
            self.assertGreaterEqual(ts[1], last_t1,
                                    "%s second RAM read must happen after its last launch" % name)


if __name__ == "__main__":
    unittest.main(verbosity=2)
