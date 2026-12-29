#!/usr/bin/env python3
"""Lock release and crash-leftover tests for orchestrator.lock (orchestrator/orchestrator.py).

Run: python -m unittest tests.test_orchestrator_lock_release -v

All locks are real OS locks. Proves:
- a lock left behind by a crashed (hard-killed) tick holder never blocks the next tick;
- a finished tick releases the lock so the next tick proceeds with no wait;
- release_lock() gives the lock back at once and is safe to call twice;
- a tick that runs while a short-lived holder has the lock waits for it, then plans and
  dispatches the waiting handoff (fails on the old exit-on-busy code, passes after the fix).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
STUBS = Path(__file__).resolve().parent / "planner_stubs"
ORCH = ORCH_DIR / "orchestrator.py"
for _p in (str(ORCH_DIR), str(STUBS)):
    if _p not in sys.path:
        sys.path.append(_p)

import orchestrator  # noqa: E402

DECISION = {"reason": "one atomic single-file change", "atomic": True,
            "subagents": [{"piece": "do the thing", "done_means": "thing verified",
                           "kind": "coding", "phase": 1, "owns": ["thing.txt"]},
                          {"piece": "check the thing with real tests", "done_means": "Verdict line",
                           "kind": "review", "phase": 2, "needs": [1], "check": True,
                           "owns": ["qa/check/"]}]}

# Owns the lock by writing the lease record (pid, host, token, time) and keeps it until exit.
# The orchestrator lock is a JSON lease, not an OS byte lock: a foreign holder just writes the
# lease file with its own live pid; a dead pid or an old heartbeat lets the next tick recover.
HOLDER_SLEEP = """
import json, os, socket, sys, time
lock, ready, hold_s = sys.argv[1], sys.argv[2], float(sys.argv[3])
info = {"pid": os.getpid(), "host": socket.gethostname(), "token": "external-holder",
        "started": time.time(), "heartbeat": time.time()}
tmp = lock + ".holder.tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(info))
os.replace(tmp, lock)
open(ready, "w").close()
end = time.monotonic() + hold_s
while time.monotonic() < end:
    time.sleep(0.02)
try:
    os.unlink(lock)
except OSError:
    pass
"""

# Same, but waits until hard-killed by the test (crash leftover: lease file left with a dead pid).
HOLDER_UNTIL_KILLED = """
import json, os, socket, sys, time
lock, ready = sys.argv[1], sys.argv[2]
info = {"pid": os.getpid(), "host": socket.gethostname(), "token": "external-holder",
        "started": time.time(), "heartbeat": time.time()}
tmp = lock + ".holder.tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(info))
os.replace(tmp, lock)
open(ready, "w").close()
while True:
    time.sleep(0.1)
"""


class LockReleaseCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="orch-lock-rel-"))
        self.root = self.tmp / "root"
        self.od = self.root / "orchestrator"
        for d in ("inbox", "plans", "processed"):
            (self.od / d).mkdir(parents=True)
        (self.od / "report-note.txt").write_text(str(self.tmp / "report.md"), encoding="utf-8")
        self.lock_path = self.od / "orchestrator.lock"
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            try:
                p.communicate(timeout=10)
            except Exception:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def wait_for(self, pred, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def drop_handoff(self, wid, goal):
        body = {"id": wid, "to": "orchestrator", "goal": goal, "label": "lock-rel", "kind": "coding"}
        tmp = self.od / "inbox" / (wid + ".json.tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, self.od / "inbox" / (wid + ".json"))

    def start_tick(self):
        code = ("import json; print(json.dumps(" + repr(DECISION) + "))")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUBS)
        env["ORCH_LOCK_STALE_S"] = "3600"  # live holder must be respected regardless of the default window
        p = subprocess.Popen([sys.executable, str(ORCH), "--root", str(self.root), "--manager-cmd",
                              json.dumps([sys.executable, "-c", code]), "--manager-timeout", "30"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.procs.append(p)
        return p

    def log_text(self):
        p = self.od / "orchestrator.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def lock_is_free(self):
        h = orchestrator.acquire_lock(self.lock_path)
        if h is None:
            return False
        h.close()
        return True


class CrashLeftoverTests(LockReleaseCase):
    def test_crashed_holder_lock_never_blocks_next_tick(self):
        ready = self.tmp / "ready"
        holder = subprocess.Popen([sys.executable, "-c", HOLDER_UNTIL_KILLED, str(self.lock_path), str(ready)],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.procs.append(holder)
        self.assertTrue(self.wait_for(ready.exists), "holder never took the lock")
        self.assertFalse(self.lock_is_free(), "holder never held the lock")
        holder.kill()  # hard terminate: no finally, no close, no unlock
        holder.wait(timeout=10)
        self.assertTrue(self.lock_is_free(), "crashed holder left the lock held")

        wid = "W-20261227-140000-c0ffee"
        self.drop_handoff(wid, "handoff waiting behind a crashed tick")
        tick = self.start_tick()
        _out, err = tick.communicate(timeout=30)
        self.assertEqual(tick.returncode, 0, err.decode("utf-8", "replace")[-800:])
        self.assertTrue((self.od / "processed" / (wid + ".json")).exists(), self.log_text()[-800:])
        self.assertEqual(len(list((self.od / "plans").glob("*.json"))), 1)
        self.assertNotIn("holds the lock", self.log_text())
        print("\n[proof] tick ran and processed the handoff after a hard-killed holder")

    def test_finished_tick_releases_lock_for_the_next_tick_immediately(self):
        wid1, wid2 = "W-20261227-140100-aaaa11", "W-20261227-140100-bbbb22"
        self.drop_handoff(wid1, "first handoff")
        tick1 = self.start_tick()
        _out, err = tick1.communicate(timeout=30)
        self.assertEqual(tick1.returncode, 0, err.decode("utf-8", "replace")[-800:])
        self.assertTrue((self.od / "processed" / (wid1 + ".json")).exists())
        self.assertTrue(self.lock_is_free(), "finished tick still holds the lock")

        self.drop_handoff(wid2, "second handoff")
        tick2 = self.start_tick()
        _out, err = tick2.communicate(timeout=30)
        self.assertEqual(tick2.returncode, 0, err.decode("utf-8", "replace")[-800:])
        self.assertTrue((self.od / "processed" / (wid2 + ".json")).exists(), self.log_text()[-800:])
        self.assertEqual(len(list((self.od / "plans").glob("*.json"))), 2)
        self.assertNotIn("lock busy", self.log_text())
        self.assertNotIn("holds the lock", self.log_text())
        print("\n[proof] second tick proceeded with no lock wait after the first tick finished")

    def test_release_lock_unlocks_now_and_is_idempotent(self):
        first = orchestrator.acquire_lock_wait(self.lock_path, timeout_s=1.0)
        self.assertIsNotNone(first)
        self.assertIsNone(orchestrator.acquire_lock(self.lock_path))
        orchestrator.release_lock(first)
        second = orchestrator.acquire_lock(self.lock_path)
        self.assertIsNotNone(second, "release_lock did not give the lock back")
        orchestrator.release_lock(first)  # double release is safe and must not drop the new holder
        self.assertIsNone(orchestrator.acquire_lock(self.lock_path), "double release dropped a live lock")
        orchestrator.release_lock(second)
        orchestrator.release_lock(None)
        self.assertTrue(self.lock_is_free())


class WaitingRegressionTests(LockReleaseCase):
    def test_waiting_tick_plans_handoff_after_short_holder_releases(self):
        ready = self.tmp / "ready"
        holder = subprocess.Popen([sys.executable, "-c", HOLDER_SLEEP, str(self.lock_path), str(ready), "1.5"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.procs.append(holder)
        self.assertTrue(self.wait_for(ready.exists), "holder never took the lock")
        wid = "W-20261227-140200-dddd33"
        self.drop_handoff(wid, "handoff arriving while another tick holds the lock")
        t0 = time.monotonic()
        tick = self.start_tick()
        _out, err = tick.communicate(timeout=45)
        elapsed = time.monotonic() - t0
        self.assertEqual(tick.returncode, 0, err.decode("utf-8", "replace")[-800:])
        self.assertTrue((self.od / "processed" / (wid + ".json")).exists(),
                        "tick exited on a busy lock instead of waiting: " + self.log_text()[-600:])
        self.assertTrue((self.od / "plans" / (wid + ".json")).exists())
        self.assertGreaterEqual(elapsed, 1.0)
        self.assertLess(elapsed, 30.0)
        print(f"\n[proof] tick waited {elapsed:.2f}s for the holder, then planned the handoff")


if __name__ == "__main__":
    unittest.main(verbosity=2)
