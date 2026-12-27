#!/usr/bin/env python3
"""Tests for the orchestrator lease lock and stale-lock recovery.

The lock is a JSON lease that the holder refreshes with a heartbeat. A waiter takes it
over when the owner pid is gone or the heartbeat is older than LOCK_STALE_S, so a stale
or held lock never blocks dispatch. A live, fresh holder is still respected.

Run from the repo root:
    python -m unittest tests.test_orchestrator_lock_recovery -v
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
ORCH_DIR = REPO / "orchestrator"
SRC = ORCH_DIR / "orchestrator.py"
STUBS = HERE / "stubs"


def _load():
    rg = types.ModuleType("review_gate")
    rr = types.ModuleType("review_runner")
    rg.load_settings = lambda p: {}
    rg.collect = lambda *a, **k: None
    rg.sticky = lambda plan: False
    rg.reason = lambda plan: ""
    rg.tick = lambda plan, cfg, slot_busy=False, refuse=None, start_review=None: "done"
    rg.filter_reports = lambda plan, reports, cfg, name: reports
    rg.result_tag = lambda plan, cfg: "result"
    rg.status_line = lambda plan: ""
    rr.busy = lambda d: False
    rr.unsupported = lambda rv: ""
    rr.launch = lambda od, pl, folders: None
    sys.modules.setdefault("review_gate", rg)
    sys.modules.setdefault("review_runner", rr)
    if str(ORCH_DIR) not in sys.path:
        sys.path.insert(0, str(ORCH_DIR))
    spec = importlib.util.spec_from_file_location("orchestrator_lock_under_test", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


orch = _load()

DECISION = {
    "reason": "one atomic piece with its independent check",
    "atomic": True,
    "subagents": [
        {"piece": "do the thing", "done_means": "thing verified", "kind": "coding",
         "phase": 1, "owns": ["thing.txt"]},
        {"piece": "check the thing with real tests", "done_means": "Verdict line",
         "kind": "review", "phase": 2, "needs": [1], "check": True, "owns": ["qa/check/"]},
    ],
}


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait(timeout=20)
    return p.pid


def lease_json(pid, heartbeat, token="old-token"):
    return json.dumps({"pid": pid, "host": os.environ.get("COMPUTERNAME", "host"),
                       "token": token, "started": heartbeat, "heartbeat": heartbeat})


class LeaseUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "orchestrator" / "orchestrator.lock"
        self.path.parent.mkdir(parents=True)
        self._old_hb = orch.LOCK_HEARTBEAT_S
        self._old_stale = orch.LOCK_STALE_S

    def tearDown(self):
        orch.LOCK_HEARTBEAT_S = self._old_hb
        orch.LOCK_STALE_S = self._old_stale
        self.tmp.cleanup()

    def test_lease_from_dead_pid_is_recovered(self):
        self.path.write_text(lease_json(dead_pid(), time.time() - 10), encoding="utf-8")
        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNotNone(lock)
        cur = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(cur["pid"], os.getpid())
        self.assertTrue(any("recovered stale orchestrator lock" in m for m in msgs), msgs)
        lock.close()
        self.assertFalse(self.path.exists())

    def test_live_holder_with_stale_heartbeat_is_recovered(self):
        # Owner pid is alive (this process) but its heartbeat is far older than the stale limit.
        self.path.write_text(lease_json(os.getpid(), time.time() - 3600), encoding="utf-8")
        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNotNone(lock)
        cur = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotEqual(cur["token"], "old-token")
        self.assertTrue(any("heartbeat is" in m for m in msgs), msgs)
        lock.close()

    def test_live_fresh_holder_is_respected(self):
        first = orch.acquire_lock(self.path)
        self.assertIsNotNone(first)
        try:
            second = orch.acquire_lock(self.path)
            self.assertIsNone(second)
            # The holder's record is untouched by the refused waiter.
            cur = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(cur["token"], first.token)
        finally:
            first.close()
        self.assertFalse(self.path.exists())
        third = orch.acquire_lock(self.path)
        self.assertIsNotNone(third)
        third.close()

    def test_legacy_empty_lock_file_recovers_when_old(self):
        self.path.write_text("", encoding="utf-8")
        old = time.time() - 3600
        os.utime(self.path, (old, old))
        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNotNone(lock)
        self.assertTrue(any("no owner record" in m for m in msgs), msgs)
        lock.close()

    def test_fresh_unreadable_lock_file_is_not_stolen(self):
        self.path.write_text("", encoding="utf-8")
        self.assertIsNone(orch.acquire_lock(self.path))

    def test_old_lock_file_held_open_by_legacy_process_is_recovered(self):
        # A hung old-version tick kept the empty lock file open without delete sharing, so an
        # atomic replace cannot touch it; the in-place fallback must still take the lease.
        with open(self.path, "a+", encoding="utf-8"):
            old = time.time() - 3600
            os.utime(self.path, (old, old))
            msgs = []
            lock = orch.acquire_lock(self.path, log=msgs.append)
            self.assertIsNotNone(lock)
            cur = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(cur["pid"], os.getpid())
            self.assertTrue(any("no owner record" in m for m in msgs), msgs)
            lock.close()

    def test_heartbeat_refreshes_while_held(self):
        orch.LOCK_HEARTBEAT_S = 0.05
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        try:
            before = json.loads(self.path.read_text(encoding="utf-8"))["heartbeat"]
            time.sleep(0.35)
            after = json.loads(self.path.read_text(encoding="utf-8"))["heartbeat"]
            self.assertGreater(after, before)
        finally:
            lock.close()

    def test_close_does_not_delete_a_successors_lease(self):
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        # Simulate another tick taking over the file after this holder went stale.
        successor = {"pid": os.getpid(), "host": os.environ.get("COMPUTERNAME", "host"),
                     "token": "successor-token", "started": time.time(), "heartbeat": time.time()}
        self.path.write_text(json.dumps(successor), encoding="utf-8")
        lock.close()
        self.assertTrue(self.path.exists())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["token"], "successor-token")


class DispatchRecoveryTests(unittest.TestCase):
    """End to end: a held lock is respected, then after the holder dies the next tick
    recovers the stale lease and dispatches the waiting handoff without any human step."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        td = Path(self.tmp.name)
        self.root = td / "root"
        self.od = self.root / "orchestrator"
        for d in ("inbox", "plans", "processed"):
            (self.od / d).mkdir(parents=True)
        self.procs = []
        (self.root / "device-router-status.json").write_text(json.dumps(
            {"at": "2026-12-26 15:00:00", "enabled": True,
             "devices": {"nuc2": "70% RAM, 0 jobs"}}), encoding="utf-8")
        (self.od / "inbox" / "W-lock-1.json").write_text(json.dumps(
            {"id": "W-lock-1", "to": "orchestrator", "goal": "prove lock recovery", "label": "lock-test"}),
            encoding="utf-8")
        self.manager_cmd = json.dumps([sys.executable, "-c", "import json; print(json.dumps(" + repr(DECISION) + "))"])

    def tearDown(self):
        for p in self.procs:
            try:
                p.kill()
                p.wait(timeout=5)
            except Exception:
                pass
            for stream in (p.stdout, p.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
        time.sleep(0.2)
        self.tmp.cleanup()

    def env(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUBS) + os.pathsep + str(ORCH_DIR)
        env["ORCH_LOCK_STALE_S"] = "0.6"
        env["ORCH_LOCK_HEARTBEAT_S"] = "0.1"
        return env

    def start_holder(self, lock_path):
        """A real second process taking the lease and holding it fresh (heartbeat on)."""
        script = Path(self.tmp.name) / "holder.py"
        script.write_text(
            "import sys, time\n"
            "sys.path.insert(0, r'%s')\n"
            "from orchestrator import acquire_lock\n"
            "lock = acquire_lock(sys.argv[1])\n"
            "print('READY' if lock else 'BUSY', flush=True)\n"
            "time.sleep(120)\n" % str(ORCH_DIR), encoding="utf-8")
        p = subprocess.Popen([sys.executable, str(script), str(lock_path)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env())
        self.procs.append(p)
        return p

    def tick(self):
        return subprocess.run(
            [sys.executable, str(SRC), "--root", str(self.root), "--manager-cmd", self.manager_cmd],
            capture_output=True, text=True, timeout=60, env=self.env(), cwd=str(self.tmp.name))

    def test_held_lock_then_stale_recovers_and_dispatches(self):
        lock_path = self.od / "orchestrator.lock"
        holder = self.start_holder(lock_path)
        line = holder.stdout.readline().strip()
        if line != "READY":
            holder.kill()
            _, err = holder.communicate(timeout=5)
            self.fail(f"holder did not take the lease: {err[:400]}")

        # While the holder is alive and refreshing its heartbeat, the tick is refused and nothing dispatches.
        r1 = self.tick()
        self.assertEqual(r1.returncode, 0, r1.stderr[-500:])
        self.assertIn("another orchestrator run holds the lock", r1.stdout + r1.stderr)
        self.assertFalse((self.od / "plans" / "W-lock-1.json").exists())
        self.assertEqual(list((self.root / "test-queue").glob("*.md")) if (self.root / "test-queue").exists() else [], [])

        # The holder dies without releasing: the lease file is left stale (owner pid gone).
        holder.kill()
        holder.wait(timeout=10)
        self.assertTrue(lock_path.exists(), "killed holder should leave the stale lock file behind")

        # The next tick recovers the stale lease and plans + dispatches the waiting handoff.
        t0 = time.monotonic()
        r2 = self.tick()
        took = time.monotonic() - t0
        self.assertEqual(r2.returncode, 0, r2.stderr[-500:])
        out = r2.stdout + r2.stderr
        self.assertIn("recovered stale orchestrator lock", out, out[-800:])
        self.assertNotIn("another orchestrator run holds the lock", out)
        self.assertLess(took, 30.0)
        plan_path = self.od / "plans" / "W-lock-1.json"
        self.assertTrue(plan_path.exists())
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(len(plan["briefs"]), 2)
        queued = [q.name for q in (self.root / "test-queue").glob("*.md")]
        self.assertEqual(len(queued), 1)

        # Keeps dispatching: the next handoff lands and a later tick takes the lease normally and dispatches it.
        (self.od / "inbox" / "W-lock-2.json").write_text(json.dumps(
            {"id": "W-lock-2", "to": "orchestrator", "goal": "keep dispatching", "label": "lock-test-2"}),
            encoding="utf-8")
        r3 = self.tick()
        self.assertEqual(r3.returncode, 0, r3.stderr[-500:])
        self.assertTrue((self.od / "plans" / "W-lock-2.json").exists())
        self.assertEqual(len(list((self.root / "test-queue").glob("*.md"))), 2)

    def test_live_holder_with_stale_heartbeat_recovers_and_dispatches(self):
        # A hung holder: pid is still alive, but nothing refreshes its heartbeat.
        lock_path = self.od / "orchestrator.lock"
        script = Path(self.tmp.name) / "hung.py"
        script.write_text(
            "import json, os, time\n"
            "json.dump({'pid': os.getpid(), 'host': os.environ.get('COMPUTERNAME', 'host'),\n"
            "           'token': 'hung', 'started': time.time() - 3600, 'heartbeat': time.time() - 3600},\n"
            "          open(r'%s', 'w'))\n"
            "print('READY', flush=True)\n"
            "time.sleep(120)\n" % str(lock_path), encoding="utf-8")
        hung = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=self.env())
        self.procs.append(hung)
        if hung.stdout.readline().strip() != "READY":
            hung.kill()
            _, err = hung.communicate(timeout=5)
            self.fail(f"hung holder did not write its lease: {err[:400]}")

        r = self.tick()
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("recovered stale orchestrator lock", r.stdout + r.stderr)
        self.assertTrue((self.od / "plans" / "W-lock-1.json").exists())
        self.assertEqual(len(list((self.root / "test-queue").glob("*.md"))), 1)


if __name__ == "__main__":
    unittest.main()
