#!/usr/bin/env python3
"""Real Windows held-open legacy lock tests (no mocks on the held-open path).

A legacy orchestrator tick kept the old empty lock file open without delete sharing
(Windows opens files with FILE_SHARE_READ|FILE_SHARE_WRITE and no FILE_SHARE_DELETE).
While that handle exists, os.rename/os.replace on the lock file fail with PermissionError
but an in-place write still succeeds. This is the exact failure the lease lock exists to
survive, and it cannot be produced on POSIX, where rename over an open file succeeds.

Each test starts a REAL child process that holds the lock file open, checks that the
rename/replace really fails on this host, then drives acquire_lock recovery and the
in-place heartbeat end to end.

Run from the repo root (Windows):
    python -m unittest tests.test_windows_lock_recovery_real -v
"""
import importlib.util
import json
import os
import socket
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

WINDOWS = os.name == "nt"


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
    spec = importlib.util.spec_from_file_location("orchestrator_windows_real_under_test", SRC)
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


def read_lease(path, tries=100):
    """Read a live lease file. The heartbeat rewrites it by rename, so retry the brief gap."""
    for _ in range(tries):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            time.sleep(0.01)
    raise AssertionError(f"lease file never readable: {path}")


class RealWindowsHelpers(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.td = Path(self.tmp.name)
        self.path = self.td / "orchestrator" / "orchestrator.lock"
        self.path.parent.mkdir(parents=True)
        self.procs = []
        self.child_pids = []
        self._old_hb = orch.LOCK_HEARTBEAT_S
        self._old_stale = orch.LOCK_STALE_S

    def tearDown(self):
        orch.LOCK_HEARTBEAT_S = self._old_hb
        orch.LOCK_STALE_S = self._old_stale
        for p in self.procs:
            try:
                p.kill()
                p.wait(timeout=10)
            except Exception:
                pass
            for stream in (p.stdout, p.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
        for pid in self.child_pids:
            subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        time.sleep(0.2)
        self.tmp.cleanup()

    def start_legacy_holder(self, lock_path: Path, age_s: float = 3600):
        """A real legacy tick: creates the old empty lock file and keeps it open without delete sharing.

        Plain Python open() on Windows uses FILE_SHARE_READ|FILE_SHARE_WRITE and no
        FILE_SHARE_DELETE, so rename/replace of the file fails while this child is alive.
        """
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text("", encoding="utf-8")
        old = time.time() - age_s
        os.utime(lock_path, (old, old))
        script = self.td / f"legacy_holder_{len(self.procs)}.py"
        script.write_text(
            "import sys, time\n"
            "fh = open(sys.argv[1], 'a')\n"
            "print('READY', flush=True)\n"
            "time.sleep(120)\n", encoding="utf-8")
        p = subprocess.Popen([sys.executable, str(script), str(lock_path)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        line = p.stdout.readline().strip()
        if line != "READY":
            _, err = p.communicate(timeout=5)
            self.fail(f"legacy holder did not open the lock: {err[:400]}")
        return p

    def assert_rename_blocked(self, lock_path: Path):
        """Proves the real OS condition: this host refuses to rename the held-open lock file."""
        probe = self.td / f"rename_probe_{time.time_ns()}"
        try:
            os.rename(str(lock_path), str(probe))
        except OSError as e:
            self.assertIsInstance(e, PermissionError)
            return
        # Rename went through: the held-open condition is not real on this host, so the test is void.
        os.rename(str(probe), str(lock_path))
        self.fail("rename of the lock file succeeded: the legacy holder does not hold it without delete sharing")

    def start_live_legacy_byte_lock_holder(self, lock_path: Path, age_s: float = 3600):
        """A LIVE old-version tick: old empty lock file, byte 0 locked with msvcrt, handle open."""
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text("", encoding="utf-8")
        old = time.time() - age_s
        os.utime(lock_path, (old, old))
        script = self.td / f"legacy_bytelock_{len(self.procs)}.py"
        script.write_text(
            "import msvcrt, sys, time\n"
            "fh = open(sys.argv[1], 'a+')\n"
            "fh.seek(0)\n"
            "msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)\n"
            "print('READY', flush=True)\n"
            "time.sleep(120)\n", encoding="utf-8")
        p = subprocess.Popen([sys.executable, str(script), str(lock_path)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        line = p.stdout.readline().strip()
        if line != "READY":
            _, err = p.communicate(timeout=5)
            self.fail(f"live byte-lock holder did not lock the lock: {err[:400]}")
        return p

    def start_dead_legacy_owner_with_inherited_handle(self, lock_path: Path, age_s: float = 3600):
        """The real stale case: the old tick took the byte lock and a child inherited the open handle.

        The locking parent process exits (byte lock is released), while the child keeps the file
        open without delete sharing, so rename/replace stays blocked and only an in-place write
        can recover the lock.
        """
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        lock_path.write_text("", encoding="utf-8")
        old = time.time() - age_s
        os.utime(lock_path, (old, old))
        ready = self.td / f"inherited_ready_{len(self.procs)}"
        script = self.td / f"legacy_parent_{len(self.procs)}.py"
        script.write_text(r'''
import msvcrt, os, subprocess, sys, time
lock, ready = sys.argv[1], sys.argv[2]
fh = open(lock, "r+b")
fh.seek(0)
msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
child_code = "import os, sys, time; f=open(sys.argv[1], 'r+b'); open(sys.argv[2], 'w').write(str(os.getpid())); time.sleep(120)"
subprocess.Popen([sys.executable, "-c", child_code, lock, ready])
deadline = time.time() + 10
while (not os.path.exists(ready) or not open(ready).read().strip()) and time.time() < deadline:
    time.sleep(0.02)
os._exit(0 if os.path.exists(ready) and open(ready).read().strip() else 3)
''', encoding="utf-8")
        parent = subprocess.Popen([sys.executable, str(script), str(lock_path), str(ready)])
        self.procs.append(parent)
        try:
            rc = parent.wait(timeout=15)
        except subprocess.TimeoutExpired:
            parent.kill()
            self.fail("legacy parent did not finish")
        if rc != 0:
            self.fail(f"legacy parent failed rc={rc}")
        if not ready.exists():
            self.fail("inherited handle child did not open the lock")
        try:
            self.child_pids.append(int(ready.read_text(encoding="utf-8").strip()))
        except (OSError, ValueError):
            self.fail("inherited handle child did not record its pid")


@unittest.skipUnless(WINDOWS, "real Windows no-delete-sharing lock behavior only")
class RealHeldOpenLegacyLockTests(RealWindowsHelpers):
    def test_real_held_open_legacy_lock_recovers_and_in_place_heartbeat_advances(self):
        orch.LOCK_HEARTBEAT_S = 0.05
        orch.LOCK_STALE_S = 0.4
        holder = self.start_legacy_holder(self.path)
        self.assert_rename_blocked(self.path)

        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNotNone(lock, "the stale held-open legacy lock must be recovered")
        try:
            first = read_lease(self.path)
            self.assertEqual(first["pid"], os.getpid())
            self.assertEqual(first["token"], lock.token)
            self.assertTrue(any("no owner record" in m for m in msgs), msgs)
            self.assertTrue(any("recovered stale orchestrator lock" in m for m in msgs), msgs)

            # The legacy handle is still alive, so the rename path is really blocked right now.
            self.assertIsNone(holder.poll(), "legacy holder exited too early")
            self.assert_rename_blocked(self.path)

            # The heartbeat runs end to end past the stale limit, only in place.
            time.sleep(0.8)
            second = read_lease(self.path)
            self.assertEqual(second["token"], lock.token)
            self.assertGreater(second["heartbeat"], first["heartbeat"] + 0.3)
            self.assertFalse(lock.lost, "the in-place heartbeat must not mark the recovered lease lost")
            self.assertTrue(lock._thread.is_alive())

            # Still fresh: a second waiter must be refused while the in-place heartbeat runs.
            self.assertIsNone(orch.acquire_lock(self.path))

            # Release cannot remove a file still held without delete sharing; the record stays.
            lock.close()
            self.assertTrue(self.path.exists())
            self.assertEqual(read_lease(self.path)["token"], lock.token)
        finally:
            if lock._thread.is_alive():
                lock.close()

        # Once the legacy process is gone, the next tick recovers the leftover record via rename.
        holder.kill()
        holder.wait(timeout=10)
        time.sleep(orch.LOCK_STALE_S + 0.2)
        msgs2 = []
        lock2 = orch.acquire_lock(self.path, log=msgs2.append)
        self.assertIsNotNone(lock2, "a leftover record must be recovered once the legacy holder is gone")
        self.assertTrue(any("recovered stale orchestrator lock" in m for m in msgs2), msgs2)
        lock2.close()
        self.assertFalse(self.path.exists(), "release must remove the lease when no legacy handle is left")

    def test_heartbeat_keeps_advancing_through_several_intervals_in_place(self):
        orch.LOCK_HEARTBEAT_S = 0.05
        orch.LOCK_STALE_S = 0.4
        self.start_legacy_holder(self.path)
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        try:
            beats = [read_lease(self.path)["heartbeat"]]
            deadline = time.monotonic() + 1.2
            while time.monotonic() < deadline:
                time.sleep(0.1)
                cur = read_lease(self.path)
                self.assertEqual(cur["token"], lock.token)
                if cur["heartbeat"] > beats[-1]:
                    beats.append(cur["heartbeat"])
            self.assertGreaterEqual(len(beats), 4, f"expected repeated in-place beats, saw {beats}")
            self.assertEqual(beats, sorted(beats))
            self.assertFalse(lock.lost)
            self.assertTrue(lock._thread.is_alive())
        finally:
            lock.close()


@unittest.skipUnless(WINDOWS, "real Windows no-delete-sharing lock behavior only")
class RealHeldOpenTickEndToEndTests(RealWindowsHelpers):
    """Full orchestrator tick while a real legacy process holds the old lock file open."""

    def setUp(self):
        super().setUp()
        self.root = self.td / "root"
        self.od = self.root / "orchestrator"
        for d in ("inbox", "plans", "processed"):
            (self.od / d).mkdir(parents=True)
        (self.root / "device-router-status.json").write_text(json.dumps(
            {"at": "2026-12-26 15:00:00", "enabled": True,
             "devices": {"nuc2": "70% RAM, 0 jobs"}}), encoding="utf-8")
        (self.od / "inbox" / "W-lock-1.json").write_text(json.dumps(
            {"id": "W-lock-1", "to": "orchestrator", "goal": "prove windows lock recovery",
             "label": "lock-test"}), encoding="utf-8")
        self.lock_path = self.od / "orchestrator.lock"
        # A slow manager decision so the tick stays running long enough for real heartbeats.
        self.manager_cmd = json.dumps([
            sys.executable, "-c",
            "import json, time; time.sleep(1.5); print(json.dumps(" + repr(DECISION) + "))"])

    def env(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUBS) + os.pathsep + str(ORCH_DIR)
        env["ORCH_LOCK_STALE_S"] = "0.6"
        env["ORCH_LOCK_HEARTBEAT_S"] = "0.1"
        return env

    def test_tick_recovers_held_open_legacy_lock_and_beats_in_place(self):
        self.start_legacy_holder(self.lock_path)
        self.assert_rename_blocked(self.lock_path)

        tick = subprocess.Popen(
            [sys.executable, str(SRC), "--root", str(self.root), "--manager-cmd", self.manager_cmd],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=self.env(),
            cwd=str(self.td))
        self.procs.append(tick)

        # While the tick runs, read the lease file it recovered in place and watch the heartbeat move.
        token = None
        beats = []
        deadline = time.monotonic() + 12.0
        while tick.poll() is None and time.monotonic() < deadline:
            try:
                cur = json.loads(self.lock_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cur = None
            if isinstance(cur, dict) and cur.get("pid") == tick.pid and cur.get("token"):
                if token is None:
                    token = cur["token"]
                if cur.get("token") == token and (not beats or cur["heartbeat"] > beats[-1]):
                    beats.append(cur["heartbeat"])
            time.sleep(0.05)

        out, err = tick.communicate(timeout=60)
        combined = out + err
        self.assertEqual(tick.returncode, 0, combined[-800:])
        self.assertIn("recovered stale orchestrator lock", combined)
        self.assertIn("no owner record", combined)
        self.assertNotIn("another orchestrator run holds the lock", combined)
        self.assertIsNotNone(token, f"tick never wrote its lease: {combined[-800:]}")
        self.assertGreaterEqual(len(beats), 3, f"heartbeat did not advance in place during the tick: {beats}")
        self.assertEqual(beats, sorted(beats))

        # The tick recovered the lock and dispatched the waiting handoff.
        plan_path = self.od / "plans" / "W-lock-1.json"
        self.assertTrue(plan_path.exists())
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(len(plan["briefs"]), 2)
        queued = [q.name for q in (self.root / "test-queue").glob("*.md")]
        self.assertEqual(len(queued), 1)

        # The lease record is still there with the tick's token (release could not rename a held-open file).
        left = read_lease(self.lock_path)
        self.assertEqual(left["token"], token)
        self.assertEqual(left["pid"], tick.pid)

        # Once the legacy holder is gone, a following tick takes the lease cleanly and dispatches again.
        for p in self.procs:
            if p is not tick:
                p.kill()
                p.wait(timeout=10)
        time.sleep(0.8)
        (self.od / "inbox" / "W-lock-2.json").write_text(json.dumps(
            {"id": "W-lock-2", "to": "orchestrator", "goal": "keep dispatching",
             "label": "lock-test-2"}), encoding="utf-8")
        r2 = subprocess.run(
            [sys.executable, str(SRC), "--root", str(self.root), "--manager-cmd",
             json.dumps([sys.executable, "-c", "import json; print(json.dumps(" + repr(DECISION) + "))"])],
            capture_output=True, text=True, timeout=60, env=self.env(), cwd=str(self.td))
        self.assertEqual(r2.returncode, 0, (r2.stdout + r2.stderr)[-800:])
        self.assertIn("recovered stale orchestrator lock", r2.stdout + r2.stderr)
        self.assertTrue((self.od / "plans" / "W-lock-2.json").exists())
        self.assertEqual(len(list((self.root / "test-queue").glob("*.md"))), 2)


    def test_live_legacy_byte_lock_holder_is_respected_and_not_stolen(self):
        orch.LOCK_STALE_S = 0.4
        holder = self.start_live_legacy_byte_lock_holder(self.path)
        self.assertIsNone(holder.poll(), "live byte-lock holder exited too early")
        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNone(lock, "a live old-version byte-lock holder must be respected, not stolen")
        self.assertTrue(any("byte-locked" in m for m in msgs), msgs)
        self.assertEqual(self.path.stat().st_size, 0,
                         "the live legacy holder's lock file must not be modified")
        self.assert_rename_blocked(self.path)

    def test_dead_legacy_byte_lock_owner_with_inherited_handle_recovers_in_place(self):
        orch.LOCK_HEARTBEAT_S = 0.05
        orch.LOCK_STALE_S = 0.4
        self.start_dead_legacy_owner_with_inherited_handle(self.path)
        # The old process is dead (byte lock released) but the inherited handle still blocks rename.
        self.assert_rename_blocked(self.path)
        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNotNone(lock, "a dead legacy owner with an inherited open handle must be recovered")
        try:
            first = read_lease(self.path)
            self.assertEqual(first["token"], lock.token)
            self.assertTrue(any("recovered stale orchestrator lock" in m for m in msgs), msgs)
            time.sleep(0.8)  # several heartbeats, all in place while rename is still blocked
            self.assert_rename_blocked(self.path)
            second = read_lease(self.path)
            self.assertGreater(second["heartbeat"], first["heartbeat"])
            self.assertEqual(second["token"], lock.token)
            self.assertFalse(lock.lost)
        finally:
            lock.close()

if __name__ == "__main__":
    unittest.main()
