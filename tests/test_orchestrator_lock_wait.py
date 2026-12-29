#!/usr/bin/env python3
"""Tests for the bounded wait on orchestrator.lock (orchestrator/orchestrator.py).

Run: python -m unittest tests.test_orchestrator_lock_wait -v

All locks are real OS byte locks (msvcrt on Windows, fcntl elsewhere). Proves:
- a tick that finds the lock busy waits, then plans and dispatches the waiting handoff in
  under 60 s, and only after the holder released;
- a lock held past the wait budget is never taken over: the wait gives up at the deadline;
- one holder at a time: a second acquire gets nothing until the first handle closes.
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
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
STUBS = Path(__file__).resolve().parent / "planner_stubs"
ORCH = ORCH_DIR / "orchestrator.py"
for _p in (str(ORCH_DIR), str(STUBS)):
    if _p not in sys.path:
        sys.path.append(_p)

import orchestrator  # noqa: E402

# Holds the lock as a lease record (pid, host, token, time) until the release file appears.
# The orchestrator lock is a JSON lease, not an OS byte lock: a foreign holder writes the
# lease file with its own live pid; a dead pid or an old heartbeat lets the next tick recover.
HOLDER = """
import json, os, socket, sys, time
lock, ready, release = sys.argv[1:4]
info = {"pid": os.getpid(), "host": socket.gethostname(), "token": "external-holder",
        "started": time.time(), "heartbeat": time.time()}
tmp = lock + ".holder.tmp"
with open(tmp, "w", encoding="utf-8") as fh:
    fh.write(json.dumps(info))
os.replace(tmp, lock)
open(ready, "w").close()
end = time.monotonic() + 30
while not os.path.exists(release) and time.monotonic() < end:
    time.sleep(0.02)
try:
    os.unlink(lock)
except OSError:
    pass
"""

DECISION = {"reason": "one atomic single-file change", "atomic": True,
            "subagents": [{"piece": "do the thing", "done_means": "thing verified",
                           "kind": "coding", "phase": 1, "owns": ["thing.txt"]},
                          {"piece": "check the thing with real tests", "done_means": "Verdict line",
                           "kind": "review", "phase": 2, "needs": [1], "check": True,
                           "owns": ["qa/check/"]}]}

WID = "W-20261227-120000-c3d4e5"


class LockCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="orch-lock-"))
        self.root = self.tmp / "root"
        self.od = self.root / "orchestrator"
        for d in ("inbox", "plans", "processed"):
            (self.od / d).mkdir(parents=True)
        # keep any report line inside the temp dir, never in the real vault note
        (self.od / "report-note.txt").write_text(str(self.tmp / "report.md"), encoding="utf-8")
        self.lock_path = self.od / "orchestrator.lock"
        self.release = self.tmp / "release"
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.communicate(timeout=10)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def wait_for(self, pred, timeout=15.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def start_holder(self):
        ready = self.tmp / "ready"
        p = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.lock_path), str(ready), str(self.release)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.procs.append(p)
        self.assertTrue(self.wait_for(ready.exists), "holder never took the lock")
        return p

    def release_holder(self, holder):
        self.release.touch()
        holder.wait(timeout=10)

    def drop_handoff(self):
        body = {"id": WID, "to": "orchestrator", "goal": "lock wait goal", "label": "lock-wait", "kind": "coding"}
        tmp = self.od / "inbox" / (WID + ".json.tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, self.od / "inbox" / (WID + ".json"))

    def log_text(self):
        p = self.od / "orchestrator.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""


class WaitingTickTests(LockCase):
    def test_waiting_tick_plans_and_dispatches_handoff_after_holder_releases(self):
        holder = self.start_holder()
        self.drop_handoff()
        # The stub manager runs inside the tick's lock and records whether the holder had let go.
        seen = self.tmp / "manager-saw-release"
        code = ("import os, json; "
                f"open({str(seen)!r}, 'w').write(str(os.path.exists({str(self.release)!r}))); "
                "print(json.dumps(" + repr(DECISION) + "))")
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUBS)
        env["ORCH_LOCK_STALE_S"] = "3600"  # live holder must be respected regardless of the default window
        t0 = time.monotonic()
        tick = subprocess.Popen([sys.executable, str(ORCH), "--root", str(self.root), "--manager-cmd",
                                 json.dumps([sys.executable, "-c", code]), "--manager-timeout", "30"],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env)
        self.procs.append(tick)
        self.assertTrue(self.wait_for(lambda: "lock busy" in self.log_text()), self.log_text())
        time.sleep(2.0)
        plan_file = self.od / "plans" / (WID + ".json")
        self.assertIsNone(tick.poll(), "the tick exited on a busy lock instead of waiting")
        self.assertFalse(plan_file.exists(), "the tick planned while another process held the lock")
        self.release_holder(holder)
        _out, err = tick.communicate(timeout=30)
        elapsed = time.monotonic() - t0

        self.assertEqual(tick.returncode, 0, err.decode("utf-8", "replace")[-800:])
        self.assertLess(elapsed, 60.0)
        self.assertGreaterEqual(elapsed, 2.0)
        self.assertEqual(seen.read_text(), "True", "the lock was taken before the holder released it")
        self.assertIn("lock acquired after waiting", self.log_text())
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        self.assertEqual(plan["count"], 2)
        self.assertTrue((self.root / "test-queue" / (plan["briefs"][0]["stem"] + ".md")).exists())
        self.assertTrue((self.od / "processed" / (WID + ".json")).exists())
        print(f"\n[proof] handoff planned and dispatched {elapsed:.2f}s after the waiting tick started")


class DeadlineTests(LockCase):
    def test_default_wait_budget_is_under_a_minute(self):
        self.assertEqual(orchestrator.LOCK_WAIT_S, 55.0)

    def test_gives_up_at_the_deadline_without_stealing_the_lock(self):
        holder = self.start_holder()
        lines = []
        t0 = time.monotonic()
        got = orchestrator.acquire_lock_wait(self.lock_path, timeout_s=1.0, poll_s=0.05, log=lines.append)
        elapsed = time.monotonic() - t0
        self.assertIsNone(got)
        self.assertGreaterEqual(elapsed, 0.9)
        self.assertLess(elapsed, 5.0)
        self.assertEqual(len(lines), 2, lines)  # one on entry, one on give up, none per poll
        self.assertIsNone(holder.poll())
        self.assertIsNone(orchestrator.acquire_lock(self.lock_path), "the holder lost its lock")

    def test_tick_once_leaves_the_handoff_to_a_holder_that_outlasts_the_wait(self):
        self.start_holder()
        self.drop_handoff()
        lines = []
        with mock.patch.object(orchestrator, "LOCK_WAIT_S", 0.5):
            rc = orchestrator.tick_once(self.root, manager_cmd=["never-run"], log=lines.append)
        self.assertEqual(rc, 0)
        self.assertIn("holds the lock after waiting", lines[-1])
        self.assertTrue((self.od / "inbox" / (WID + ".json")).exists())
        self.assertEqual(list((self.od / "plans").glob("*.json")), [])


class SingleHolderTests(LockCase):
    def test_second_caller_gets_the_lock_only_after_the_first_closes(self):
        first = orchestrator.acquire_lock_wait(self.lock_path, timeout_s=1.0)
        self.assertIsNotNone(first)
        try:
            self.assertIsNone(orchestrator.acquire_lock_wait(self.lock_path, timeout_s=0.1, poll_s=0.02))
        finally:
            first.close()
        second = orchestrator.acquire_lock_wait(self.lock_path, timeout_s=0.1)
        self.assertIsNotNone(second)
        second.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
