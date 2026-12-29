#!/usr/bin/env python3
"""Same-pass parallel dispatch proof for device-router/dispatcher.py (new standalone test file).

This file does NOT modify device-router/dispatcher.py or any existing test.

Run headless from the repo root (stdlib unittest only, no network, no SSH, temp folder only):
    python device-router/tests/test_same_pass_parallel_proof.py
Point it at another copy of the dispatcher:
    STAGED_DIR=<dir containing device-router/dispatcher.py> python device-router/tests/test_same_pass_parallel_proof.py

What is stubbed:
  * the SSH / remote launcher: dispatcher.push_brief is replaced by a fake that records every launch
    into ONE shared list (with the dispatcher pass number) and blocks on a barrier so true parallel
    launches are proven deterministically, not by wall-clock timing. dispatcher.run is replaced so any
    real ssh/scp/subprocess attempt is recorded and fails the test instead of touching the network.
  * per-device RAM: dispatcher.report returns scripted values and records every read per device.
  * config, Slack, review gate and all filesystem roots (temporary directory).

Case 1: 6 queued pieces on two remote (ssh) workers far below the 92% RAM gate all leave during ONE
        dispatcher pass (D.tick()), at least 3 of them concurrently (barrier proof), and no real
        ssh/scp command is attempted.
Case 2: a full worker (95% RAM, over the 92% gate) does not block the other worker's pieces in the
        same pass, and each worker's RAM is read at most once per pass for the batch decision
        (initial read plus one post-batch read for the worker that took pieces, never one read per
        launched piece).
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


disp = load_mod("staged_dispatcher_same_pass_parallel_proof", STAGED / "device-router" / "dispatcher.py")

REMOTE_WORKERS = {
    "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
    "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None},
}


def make_cfg(devices, **kw):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = devices
    names = list(devices)
    c["primary"] = names[0]
    c["balance_devices"] = names
    c["difficulty_map"] = {"hard": names, "easy": names}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    # Batch launch mode is the behavior under test. Production default (batch_launch false) stays
    # one-at-a-time and is covered by the existing dispatcher tests.
    c["batch_launch"] = True
    # No bounded wait loop between passes: one tick is one pass.
    c["dispatch_wait_s"] = 0
    c["dispatch_wait_max_s"] = 0
    c.update(kw)
    return c


def mkjob(jid, diff="hard", queued_at=None):
    return {"id": jid, "title": jid, "difficulty": diff, "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
            "game": jid, "history": [], "attempts": []}


class PassEnv:
    """One dispatcher pass with the remote launcher and RAM report stubbed and recorded."""

    def __init__(self, barrier_parties=0, barrier_timeout=5.0):
        self.tmp = Path(tempfile.mkdtemp(prefix="spp_disp_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.orig = {}
        self.pass_no = 0
        self.launches = []      # dicts: pass, device, key, at
        self.ram_reads = []     # dicts: pass, device, at
        self.ssh_cmds = []      # any call that would have gone to ssh/scp
        self.barrier = threading.Barrier(barrier_parties) if barrier_parties else None
        self.barrier_timeout = barrier_timeout
        self.barrier_broken = []
        self.lock = threading.Lock()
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
            with self.lock:
                self.ssh_cmds.append((self.pass_no, list(cmd) if isinstance(cmd, (list, tuple)) else [str(cmd)]))
            return -1, "", "stubbed: no real ssh in tests"

        def fake_report(name, dev):
            t = time.time()
            with self.lock:
                self.ram_reads.append({"pass": self.pass_no, "device": name, "at": t})
            return {"at": t, "ram": rams.get(name, 50), "worker_alive": True,
                    "jobs": {}, "pending": [], "hostname": name}

        def fake_push(name, dev, key, src):
            with self.lock:
                self.launches.append({"pass": self.pass_no, "device": name, "key": key, "at": time.time()})
            if self.barrier is not None:
                try:
                    self.barrier.wait(timeout=self.barrier_timeout)
                except threading.BrokenBarrierError:
                    with self.lock:
                        self.barrier_broken.append(key)
                    raise AssertionError("launches did not run concurrently in the same pass (barrier timeout)")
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


class TestSamePassParallelProof(unittest.TestCase):
    def make(self, cfg, jobs, rams, barrier_parties=0):
        env = PassEnv(barrier_parties=barrier_parties)
        self.addCleanup(env.restore)
        d = env.install(cfg, jobs, rams)
        return env, d

    def launches_in(self, env, pass_no=1):
        return [x for x in env.launches if x["pass"] == pass_no]

    # ---- 1. 3+ pieces leave in the SAME pass and run concurrently -------------------------------
    def test_01_three_or_more_pieces_leave_in_the_same_pass(self):
        cfg = make_cfg(REMOTE_WORKERS)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(6)]
        env, d = self.make(cfg, jobs, {"nuc2": 45, "nuc3": 40}, barrier_parties=3)
        env.one_pass()

        in_pass = self.launches_in(env, 1)
        self.assertEqual(env.barrier_broken, [], "every launch must overlap in the same pass (no barrier timeout)")
        self.assertGreaterEqual(len(in_pass), 3,
                                "3 or more pieces must leave in the SAME dispatcher pass, got %d" % len(in_pass))
        self.assertEqual(len(in_pass), 6,
                         "all 6 queued pieces fit under the 92%% gate and must leave in one pass, got %d" % len(in_pass))
        self.assertEqual(len(env.launches), 6, "every launch recorded during that single pass")
        self.assertEqual(set(x["device"] for x in in_pass), {"nuc2", "nuc3"},
                         "both healthy workers take pieces in the same pass")
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "running"]), 6)
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "queued"]), 0)
        self.assertEqual(env.ssh_cmds, [], "no real ssh/scp command may run in the test")

    # ---- 2. full worker does not block the other worker; RAM read once per worker per pass ----
    def test_02_full_worker_does_not_block_other_worker_and_ram_read_once_per_pass(self):
        cfg = make_cfg(REMOTE_WORKERS)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        env, d = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 45})  # nuc2 is over the 92% gate
        env.one_pass()

        in_pass = self.launches_in(env, 1)
        self.assertEqual(len(in_pass), 4, "the full worker must not block nuc3's pieces in the same pass")
        self.assertEqual({x["device"] for x in in_pass}, {"nuc3"})
        self.assertEqual(len([j for j in d.jobs.values() if j.get("device") == "nuc2"]), 0)

        reads = lambda dev: [r for r in env.ram_reads if r["device"] == dev and r["pass"] == 1]
        self.assertEqual(len(reads("nuc2")), 1,
                         "the full worker's RAM must be read once per pass, not re-probed per queued piece; got %d"
                         % len(reads("nuc2")))
        # nuc3 takes the batch: initial reading + one post-batch reading, never one read per piece.
        self.assertLessEqual(len(reads("nuc3")), 2,
                             "nuc3 RAM must be read once for the batch decision, not per launched piece; got %d"
                             % len(reads("nuc3")))
        self.assertGreaterEqual(len(reads("nuc3")), 1, "nuc3 RAM must be read at least once")
        self.assertEqual(env.ssh_cmds, [], "no real ssh/scp command may run in the test")


def main():
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)


if __name__ == "__main__":
    main()
