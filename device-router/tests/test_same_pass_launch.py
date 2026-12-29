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
  3. With no room anywhere, nothing launches and the RAM re-checks stay bounded by the documented
     wait loop (never one probe per queued piece).
Stdlib unittest only; no network, no SSH, no real paths written.
"""
import copy
import importlib.util
import math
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

    # ---- 3. no room anywhere: nothing launches, RAM re-checks stay bounded -----------------------
    def test_03_no_room_launches_nothing_and_ram_rechecks_are_bounded(self):
        # dispatch_ready() intentionally re-reads RAM in a bounded wait loop (DISPATCH_WAIT_S up to
        # DISPATCH_WAIT_MAX_S) so the next piece leaves the moment room opens; test_53 in
        # test_parallel_dispatch.py proves that wait loop launches once RAM drops. With no room
        # anywhere nothing may launch, and the re-reads must stay bounded by that wait loop,
        # never one RAM probe per queued piece.
        wait_s, wait_max = 0.05, 0.2
        cfg = make_cfg(REMOTE_WORKERS, dispatch_wait_s=wait_s, dispatch_wait_max_s=wait_max)
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(25)]
        env, d = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 93})
        # Clock-controlled so the assertion is deterministic (no wall-clock jitter on a busy host):
        # each wait sleep advances the clock by wait_s and the loop stops exactly at wait_max.
        clock = {"now": 1000.0}
        real_monotonic, real_sleep = time.monotonic, time.sleep

        def fake_monotonic():
            return clock["now"]

        def fake_sleep(sec):
            clock["now"] += sec

        self.addCleanup(setattr, time, "monotonic", real_monotonic)
        self.addCleanup(setattr, time, "sleep", real_sleep)
        time.monotonic, time.sleep = fake_monotonic, fake_sleep
        t0 = time.monotonic()
        env.one_pass()
        elapsed = time.monotonic() - t0

        self.assertEqual(self.launches_in(env, 1), [], "workers at or over 92%% RAM must get no piece")
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "queued"]), 25)
        # initial read + at most one re-read per wait step, plus slack for timer jitter
        max_reads = 1 + int(math.ceil(wait_max / wait_s)) + 2
        for dev in ("nuc2", "nuc3"):
            reads = [r for r in env.ram_reads if r["device"] == dev and r["pass"] == 1]
            self.assertGreaterEqual(len(reads), 1, "%s RAM must be read at least once" % dev)
            self.assertLessEqual(len(reads), max_reads,
                                 "%s RAM re-reads must stay inside the bounded wait loop (<= %d); got %d"
                                 % (dev, max_reads, len(reads)))
            self.assertLess(len(reads), 25,
                            "%s RAM must not be re-probed once per queued piece; got %d" % (dev, len(reads)))
        self.assertLessEqual(elapsed, wait_max + 1e-6, "a no-room pass must end at the wait cap (%.2fs)" % elapsed)
        self.assertEqual(len([r for r in env.ram_reads if r["device"] == "nuc2" and r["pass"] == 1]),
                         5, "1 initial pass + 4 wait refreshes with a 0.05 s step to the 0.2 s cap = 5 reads")

    # ---- 4. 92% gate is still a hard ceiling and no estimate is used ----------------------------
    def test_04_gate_92_hard_ceiling_and_ram_sized_admission(self):
        cfg = make_cfg(REMOTE_WORKERS)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        # nuc2 at 92.0% is refused by the hard gate; nuc3 at 70% has 4.8 GB free (10 slots), so all 3 fit.
        env, d = self.make(cfg, jobs, {"nuc2": 92.0, "nuc3": 70.0})
        env.one_pass()

        in_pass = self.launches_in(env, 1)
        self.assertTrue(all(x["device"] == "nuc3" for x in in_pass), "92.0% must refuse, 70% may launch")
        self.assertEqual(len(in_pass), 3, "nuc3 stays below 92% and takes all 3 in the same pass")
        self.assertEqual(len([j for j in d.jobs.values() if j.get("device") == "nuc2"]), 0)


def main():
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)


if __name__ == "__main__":
    main()
