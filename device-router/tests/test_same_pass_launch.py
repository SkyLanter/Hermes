#!/usr/bin/env python3
"""Proof against device-router/dispatcher.py: one dispatcher pass launches every queued piece that fits.

New standalone test file (does not modify device-router/dispatcher.py or any existing test).
Run from the repo root:
    python device-router/tests/test_same_pass_launch.py
Or point it at another copy of the dispatcher:
    STAGED_DIR=<dir containing device-router/dispatcher.py> python device-router/tests/test_same_pass_launch.py

What it stubs:
  * the SSH / remote launcher (push_brief -> fake that records each launch in one shared list; run -> records
    any command and fails the test rather than touching the network),
  * per-device RAM (report -> scripted values; every call is recorded),
  * cfg, slack, review, all filesystem roots (temp dir).
Then it calls ONE dispatcher pass (D.tick()) and checks:
  1. 3 or more queued pieces all leave during that single pass (launches recorded with the pass number).
  2. A worker at or above the 92% RAM gate does not block the other worker's pieces, and the full worker's
     RAM is read once per pass (never re-probed once per queued piece).
  3. With no room anywhere, nothing launches and each worker's RAM is read once per pass.
Stdlib unittest only; no network, no SSH, no real paths written.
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
CANDIDATES = [
    os.environ.get("STAGED_DIR", ""),
    str(HERE.parents[1]) if len(HERE.parents) > 1 else "",   # repo root: <staged>/device-router/dispatcher.py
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


disp = load_mod("staged_dispatcher_same_pass", STAGED / "device-router" / "dispatcher.py")


def make_cfg(devices, **kw):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = devices
    names = list(devices)
    c["primary"] = names[0]
    c["balance_devices"] = names
    c["difficulty_map"] = {"hard": names, "easy": names}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    c.update(kw)
    return c


def mkjob(jid, diff="hard", queued_at=None):
    return {"id": jid, "title": jid, "difficulty": diff, "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
            "game": jid, "history": [], "attempts": []}


# Remote workers: NOT local, so every launch goes through the SSH/scp launcher path and must be stubbed.
REMOTE_WORKERS = {
    "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
    "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None},
}


class PassEnv:
    """One dispatcher pass with the remote launcher and RAM report stubbed and recorded."""

    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="sp_disp_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.orig = {}
        self.pass_no = 0
        self.launches = []      # dicts: pass, device, key, at
        self.ram_reads = []     # dicts: pass, device, at
        self.ssh_cmds = []      # any call that would have gone to ssh/scp
        self.d = None

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def install(self, cfg, jobs, rams):
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        self.patch("slack", lambda c, text, job=None: None)

        def fake_run(cmd, timeout=40, inp=None):
            # Stub every ssh/scp/local subprocess: record it and fail instead of touching the network.
            self.ssh_cmds.append((self.pass_no, list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)]))
            return -1, "", "stubbed: no real ssh in tests"

        def fake_report(name, dev):
            t = time.time()
            self.ram_reads.append({"pass": self.pass_no, "device": name, "at": t})
            return {"at": t, "ram": rams.get(name, 50), "worker_alive": True,
                    "jobs": {}, "pending": [], "hostname": name}

        def fake_push(name, dev, key, src):
            self.launches.append({"pass": self.pass_no, "device": name, "key": key, "at": time.time()})
            return True

        self.patch("run", fake_run)
        self.patch("report", fake_report)
        self.patch("push_brief", fake_push)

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
        """Run exactly one dispatcher pass and tag everything it does with pass number 1."""
        self.pass_no = 1
        try:
            self.d.tick()
        finally:
            self.pass_no = 0

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestSamePassLaunch(unittest.TestCase):
    def make(self, cfg, jobs, rams):
        env = PassEnv()
        self.addCleanup(env.restore)
        d = env.install(cfg, jobs, rams)
        return env, d

    def launches_in(self, env, pass_no=1):
        return [x for x in env.launches if x["pass"] == pass_no]

    # ---- 1. 3+ pieces leave in the SAME single pass ------------------------------------------------
    def test_01_three_or_more_pieces_launch_in_the_same_pass(self):
        cfg = make_cfg(REMOTE_WORKERS)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(5)]
        env, d = self.make(cfg, jobs, {"nuc2": 45, "nuc3": 40})
        t0 = time.time()
        env.one_pass()
        elapsed = time.time() - t0

        in_pass = self.launches_in(env, 1)
        self.assertGreaterEqual(len(in_pass), 3,
                                "3 or more pieces must leave in the SAME dispatcher pass, got %d" % len(in_pass))
        self.assertEqual(len(in_pass), 5, "all 5 queued pieces fit under the 92%% gate and must leave in one pass")
        self.assertEqual(len(env.launches), 5, "every launch recorded during that single pass")
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "running"]), 5)
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "queued"]), 0)
        self.assertEqual(set(x["device"] for x in in_pass), {"nuc2", "nuc3"},
                         "both healthy workers take pieces in the same pass")
        self.assertEqual(env.ssh_cmds, [], "no real SSH command may run in the test")
        self.assertLess(elapsed, 10.0, "a single pass of stubbed launches must not wait on SSH")

    # ---- 2. a full worker does not block the other worker, RAM read once per pass ----------------
    def test_02_full_worker_does_not_block_other_worker_and_is_read_once_per_pass(self):
        cfg = make_cfg(REMOTE_WORKERS)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        env, d = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 45})  # nuc2 is over the 92% gate
        env.one_pass()

        in_pass = self.launches_in(env, 1)
        self.assertEqual(len(in_pass), 4, "the full worker must not block nuc3's pieces in the same pass")
        self.assertEqual({x["device"] for x in in_pass}, {"nuc3"})
        self.assertEqual(len([j for j in d.jobs.values() if j.get("device") == "nuc2"]), 0)
        nuc2_reads = [r for r in env.ram_reads if r["device"] == "nuc2" and r["pass"] == 1]
        self.assertEqual(len(nuc2_reads), 1,
                         "the full worker's RAM is read once per pass, not re-probed per queued piece; got %d"
                         % len(nuc2_reads))

    # ---- 3. no room anywhere: nothing launches, each worker read once -------------------------
    def test_03_no_room_launches_nothing_and_reads_each_worker_once(self):
        # The bounded wait loop (dispatch_wait_s / dispatch_wait_max_s) intentionally re-reads live RAM
        # while queued work waits for room, so its read count depends on wall-clock time. Disable the
        # wait here to isolate the single-pass contract: one RAM read per worker per pass, nothing
        # launched when every worker is over the 92% gate. It runs again with the wait on in test_05.
        cfg = make_cfg(REMOTE_WORKERS, dispatch_wait_s=0, dispatch_wait_max_s=0)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 93})
        env.one_pass()

        self.assertEqual(self.launches_in(env, 1), [], "workers at or over 92%% RAM must get no piece")
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "queued"]), 3)
        for dev in ("nuc2", "nuc3"):
            reads = [r for r in env.ram_reads if r["device"] == dev and r["pass"] == 1]
            self.assertEqual(len(reads), 1, "%s RAM must be read once in the pass, got %d" % (dev, len(reads)))

    # ---- 5. with the bounded wait enabled, full workers re-read RAM and still launch nothing ------
    def test_05_wait_loop_reenables_reads_and_never_launches_over_gate(self):
        # Deterministic version of the wait path: the only time source the loop compares is
        # time.monotonic, so a fake clock advances past dispatch_wait_max_s after a fixed number of
        # sleeps. Expected reads: 1 first pass + 1 refresh per wait iteration (each refresh reads
        # both workers), and the loop stops at the deadline with nothing launched.
        cfg = make_cfg(REMOTE_WORKERS, dispatch_wait_s=0.25, dispatch_wait_max_s=5.0)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 93})
        clock = {"now": 1000.0}
        sleeps = []

        def fake_monotonic():
            return clock["now"]

        def fake_sleep(sec):
            sleeps.append(sec)
            clock["now"] += 1.0   # each wait step jumps past the 5 s cap in a few sleeps

        self.addCleanup(setattr, time, "monotonic", time.monotonic)
        self.addCleanup(setattr, time, "sleep", time.sleep)
        time.monotonic = fake_monotonic
        time.sleep = fake_sleep
        env.one_pass()
        self.assertEqual(self.launches_in(env, 1), [], "over-gate workers must get no piece during the wait loop")
        self.assertEqual(len(sleeps), 5, "the 5 s cap at wait_s 0.25 with a 1 s clock jump is 5 waits")
        for dev in ("nuc2", "nuc3"):
            reads = [r for r in env.ram_reads if r["device"] == dev and r["pass"] == 1]
            self.assertEqual(len(reads), 6, "1 initial pass + 5 wait refreshes = 6 reads of %s, got %d" % (dev, len(reads)))

    # ---- 4. 92% gate is still a hard ceiling and no estimate is used ----------------------------
    def test_04_gate_92_hard_ceiling_and_no_ram_estimate(self):
        cfg = make_cfg(REMOTE_WORKERS)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d = self.make(cfg, jobs, {"nuc2": 92.0, "nuc3": 91.9})
        env.one_pass()

        in_pass = self.launches_in(env, 1)
        self.assertTrue(all(x["device"] == "nuc3" for x in in_pass), "92.0% must refuse, 91.9% may launch")
        self.assertEqual(len(in_pass), 3, "nuc3 stays below 92% and takes all 3 in the same pass")
        self.assertEqual(len([j for j in d.jobs.values() if j.get("device") == "nuc2"]), 0)


def main():
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)


if __name__ == "__main__":
    main()
