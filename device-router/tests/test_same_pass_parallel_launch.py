#!/usr/bin/env python3
"""Same-pass parallel launch proof for device-router/dispatcher.py.

New standalone test file. It does NOT edit device-router/dispatcher.py or any existing test.

Run from the repo root (headless, stdlib unittest only, no network, no SSH, temp folder only; note that
importing dispatcher.py runs its own top-level path setup, same as the existing dispatcher tests):
    python device-router/tests/test_same_pass_parallel_launch.py
Point it at another copy of the dispatcher:
    STAGED_DIR=<dir containing device-router/dispatcher.py> python device-router/tests/test_same_pass_parallel_launch.py

What is stubbed:
  * the SSH / remote launcher (dispatcher.push_brief -> fake that records every launch into ONE shared
    list under a lock, with the dispatcher pass number, start and end time, and the live in-flight count;
    dispatcher.run -> records any ssh/scp/subprocess attempt and returns failure so nothing leaves the box),
  * per-device RAM (dispatcher.report -> scripted values, every call recorded per device),
  * config, Slack, review gate and all filesystem roots (temporary directory).

Then it calls ONE dispatcher pass (D.tick()) with config batch_launch=true (the dispatcher's default
one-at-a-time mode is covered by other tests) and asserts:
  1. 3+ queued pieces all leave in that single pass, on two remote (ssh) workers far below the 92% RAM gate,
     with at least 3 launch calls in flight at once (parallel, not one SSH launch after another).
  2. A worker at 95% RAM (over the gate) does not block the other worker's pieces in the same pass, and
     each worker's RAM is read once at pass start plus one fresh reading after its batch, never once per
     launched piece.
  3. No room anywhere: nothing launches, each worker's RAM is read once per pass, jobs stay queued, and no
     real ssh/scp command is attempted.
  4. Hard 92% gate with no estimate: 92.0% is refused and 80% (below the gate with RAM-sized room) takes 3
     pieces in the same pass; 91.9% is under the gate but refused by the 1.2 GB reserve / 92% headroom floor;
     the next pass re-reads swapped values and routes the new piece to the other worker, and no real
     ssh/scp command is attempted in either pass.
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
    str(HERE.parents[1]) if len(HERE.parents) > 1 else "",  # repo root -> <root>/device-router/dispatcher.py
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


disp = load_mod("staged_dispatcher_same_pass_parallel", STAGED / "device-router" / "dispatcher.py")


class FakeReports:
    """Scripted worker --report. Records every RAM read per device (thread safe)."""

    def __init__(self, rams):
        self.rams = dict(rams)
        self.calls = []
        self._lock = threading.Lock()

    def __call__(self, name, dev):
        with self._lock:
            self.calls.append(name)
        return {"at": time.time() + 10.0, "ram": self.rams.get(name, 50), "ram_total_gb": 16.0, "worker_alive": True,
                "jobs": {}, "pending": [], "hostname": name}


def make_cfg(devices, **kw):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = devices
    for _d in c["devices"].values():
        if isinstance(_d, dict):
            _d.setdefault("ram_total_gb", 16.0)
    names = list(devices)
    c["primary"] = names[0]
    c["balance_devices"] = names
    c["difficulty_map"] = {"hard": names, "easy": names}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    # Batch launch mode: this file proves the same-pass parallel batch launch. Default mode (batch_launch
    # false) dispatches one piece at a time and is covered by the other dispatcher tests.
    c["batch_launch"] = True
    # No bounded wait loop between passes: one tick must not re-read RAM repeatedly when no worker has room
    # (the wait loop is documented behavior and is tested elsewhere).
    c["dispatch_wait_s"] = 0
    c.update(kw)
    return c


def mkjob(jid, diff="hard", queued_at=None):
    return {"id": jid, "title": jid, "difficulty": diff, "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
            "game": jid, "history": [], "attempts": []}


# Remote (ssh) workers, like production: no local: True devices, so every launch must use the SSH push
# path (stubbed here). This also stays valid if local devices are refused for dispatch.
DEV2 = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
        "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}


class LaunchRecorder:
    """Fake remote launcher: one shared list of launches + live in-flight counter."""

    def __init__(self, delay_s=0.15):
        self.delay_s = delay_s
        self.launches = []       # dicts: pass_no, device, key, t0, t1
        self.in_flight = 0
        self.max_in_flight = 0
        self.pass_no = 0
        self._lock = threading.Lock()

    def __call__(self, name, dev, key, src):
        with self._lock:
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            rec = {"pass_no": self.pass_no, "device": name, "key": key, "t0": time.time(), "t1": None}
        # Simulated SSH push/launch latency: overlapping calls overlap here too.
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
        self.tmp = Path(tempfile.mkdtemp(prefix="pd_samepass_"))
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
            # Any real ssh/scp/subprocess call from the dispatcher fails the test instead of leaving the box.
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


class TestSamePassParallelLaunch(unittest.TestCase):
    def make(self, cfg, jobs, rams, delay_s=0.15):
        env = Env(delay_s=delay_s)
        self.addCleanup(env.restore)
        rep = FakeReports(rams)
        d = env.install(cfg, jobs, rep)
        return env, d, rep

    def test_01_three_plus_pieces_leave_in_one_pass_concurrently(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(5)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 45, "nuc3": 40}, delay_s=0.15)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp/subprocess call may run during the pass")
        same_pass = [r for r in env.launcher.launches if r["pass_no"] == 1]
        self.assertGreaterEqual(len(same_pass), 3,
                                "3 or more pieces must leave in the SAME dispatcher pass, got %d" % len(same_pass))
        self.assertEqual(len(env.launcher.launches), 5, "all 5 queued pieces fit far below the 92%% gate")
        self.assertEqual(sorted(env.launcher.keys()),
                         sorted("j%d__a1" % i for i in range(5)),
                         "every queued piece was launched exactly once in that pass")
        self.assertEqual(len(env.running()), 5)
        self.assertEqual(len(env.queued()), 0)
        self.assertEqual({r["device"] for r in env.launcher.launches}, {"nuc2", "nuc3"},
                         "both low-RAM workers take pieces in the pass")
        self.assertEqual(rep.calls.count("nuc2"), 2,
                         "nuc2 RAM read once at pass start + once after its batch, got %d" % rep.calls.count("nuc2"))
        self.assertEqual(rep.calls.count("nuc3"), 2,
                         "nuc3 RAM read once at pass start + once after its batch, got %d" % rep.calls.count("nuc3"))
        self.assertGreaterEqual(env.launcher.max_in_flight, 3,
                                "3 or more launches must be in flight at once (parallel), max in flight was %d"
                                % env.launcher.max_in_flight)

    def test_02_full_worker_does_not_block_other_worker_and_ram_read_once_per_pass(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 40}, delay_s=0.10)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp/subprocess call may run during the pass")
        self.assertEqual(len(env.launcher.launches), 4,
                         "a full worker must not block the other worker's queued pieces")
        self.assertEqual(set(env.launcher.devices()), {"nuc3"},
                         "nuc2 at 95%% is over the 92%% gate; all 4 launch on nuc3")
        self.assertTrue(all(r["pass_no"] == 1 for r in env.launcher.launches),
                        "all 4 pieces leave in the SAME pass")
        self.assertEqual(len(env.running("nuc2")), 0)
        self.assertEqual(len(env.running("nuc3")), 4)
        self.assertEqual(rep.calls.count("nuc2"), 1,
                         "nuc2 launched nothing, so its RAM is read once at pass start, got %d"
                         % rep.calls.count("nuc2"))
        self.assertEqual(rep.calls.count("nuc3"), 2,
                         "nuc3 RAM read once at pass start + once after its batch, got %d" % rep.calls.count("nuc3"))
        self.assertGreaterEqual(env.launcher.max_in_flight, 3,
                                "the 4 launches on the open worker must overlap (3+ at once), max in flight was %d"
                                % env.launcher.max_in_flight)

    def test_03_no_room_anywhere_reads_ram_once_and_launches_nothing(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 93}, delay_s=0.01)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp/subprocess call may run during the pass")
        self.assertEqual(env.launcher.launches, [], "nothing may launch when both workers are over the gate")
        self.assertEqual(len(env.queued()), 3, "all 3 pieces stay queued")
        self.assertEqual(len(env.running()), 0)
        self.assertEqual(rep.calls.count("nuc2"), 1, "nuc2 RAM read once per pass")
        self.assertEqual(rep.calls.count("nuc3"), 1, "nuc3 RAM read once per pass")

    def test_04_hard_92_gate_no_estimate_boundary(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 92.0, "nuc3": 80.0}, delay_s=0.10)

        env.one_pass()

        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp/subprocess call may run during pass 1")
        self.assertEqual(len(env.running("nuc2")), 0, "92.0% is at the hard gate and must be refused")
        self.assertEqual(len(env.running("nuc3")), 3, "80% is below the gate with RAM-sized room and takes all 3")
        self.assertEqual(len(env.launcher.launches), 3)
        self.assertTrue(all(r["pass_no"] == 1 and r["device"] == "nuc3" for r in env.launcher.launches),
                        "all 3 pieces launch on nuc3 in the same pass")
        self.assertEqual(rep.calls.count("nuc2"), 1,
                         "nuc2 launched nothing, so its RAM is read once at pass start, got %d"
                         % rep.calls.count("nuc2"))
        self.assertEqual(rep.calls.count("nuc3"), 2,
                         "nuc3 RAM read once at pass start + once after its batch, got %d" % rep.calls.count("nuc3"))
        # 91.9% is under the 92% gate but a 16 GB box has 1.296 GB free there, less than the 1.28 GB floor
        # plus one 0.35 GB job, so RAM-sized admission refuses it (the 1.2 GB reserve is kept).
        d.reports["nuc2"] = {"worker_alive": True, "ram": 91.9, "ram_total_gb": 16.0, "at": time.time() + 10}
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok, why)
        # Next pass re-reads RAM: swap the readings (nuc2 80.0%, nuc3 92.0%) and the new piece goes to nuc2.
        rep.rams["nuc2"] = 80.0
        rep.rams["nuc3"] = 92.0
        d.jobs["j_extra"] = mkjob("j_extra", queued_at=2000)
        env.one_pass()
        self.assertEqual(env.foreign_cmds, [], "no real ssh/scp/subprocess call may run during pass 2")
        self.assertEqual(len(env.launcher.launches), 4, "the gate re-reads real RAM each pass (no estimate)")
        self.assertEqual(env.launcher.launches[-1]["device"], "nuc2")
        self.assertEqual(env.launcher.launches[-1]["pass_no"], 2)
        self.assertEqual(len(env.running("nuc3")), 3, "nuc3 at 92.0% takes nothing more")
        self.assertEqual(rep.calls.count("nuc2"), 3,
                         "nuc2 read at pass 2 start + once after its batch on top of pass 1, got %d"
                         % rep.calls.count("nuc2"))
        self.assertEqual(rep.calls.count("nuc3"), 3,
                         "nuc3 read once more at pass 2 start, nothing launched there, got %d"
                         % rep.calls.count("nuc3"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
