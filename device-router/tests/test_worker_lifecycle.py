#!/usr/bin/env python3
"""worker.py job lifecycle tests (child cleanup, RAM release, crash/hang state, crash-safe launch).

Run from the repo root:
    python device-router/tests/test_worker_lifecycle.py
Or override the copy under test:
    STAGED_DIR=<dir containing device-router/worker.py> python device-router/tests/test_worker_lifecycle.py

Stdlib unittest only. On non-Windows hosts the process-tree tests skip (Job Objects, taskkill and
PowerShell CIM are Windows-only); the state/poll logic tests still run.
Covers:
  A. child process tree dies when the job ends (grandchild spawned by the job, root already exited)
  B. RAM held by the job's child is released back to the OS after job end
  C. exact-path cleanup sweep never kills a sibling job whose key shares a prefix (job-1 vs job-10)
  D. adopted job end cleans leftover children and records cleanup/ram_at_end
  E. stale 'running' state left by a dead worker is reconciled to 'lost' on disk at startup
  F. launch failure (Popen error) returns the brief to the inbox instead of stranding it
  G. one failing job finalizer cannot kill the poll pass (other jobs still finalize)
  H. loop keeps running after a cycle raises
  I. 3-day cleanup never deletes a live job's state or folder
"""
import ctypes
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def find_worker():
    cands = [os.environ.get("STAGED_DIR", ""), str(HERE.parents[1]) if len(HERE.parents) > 1 else ""]
    for c in cands:
        if c and (Path(c) / "device-router" / "worker.py").exists():
            return Path(c) / "device-router" / "worker.py"
    raise RuntimeError("worker.py not found; checked: %r" % (cands,))


WORKER_PY = find_worker()
WIN = sys.platform == "win32"


class MEMSTAT(ctypes.Structure):
    _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong), ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


def avail_phys():
    m = MEMSTAT(); m.dwLength = ctypes.sizeof(MEMSTAT)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    return int(m.ullAvailPhys)


def wait_dead(pid, timeout=8.0):
    end = time.time() + timeout
    while time.time() < end:
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
        if not h:
            return True
        code = ctypes.c_ulong()
        ok = ctypes.windll.kernel32.GetExitCodeProcess(h, ctypes.byref(code))
        ctypes.windll.kernel32.CloseHandle(h)
        if ok and code.value != 259:
            return True
        time.sleep(0.1)
    return False


def kill_pid(pid):
    try:
        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True, timeout=10)
    except Exception:
        pass


class WorkerLifecycleBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="workerlife_"))
        spec = importlib.util.spec_from_file_location("worker_under_test", str(WORKER_PY))
        self.w = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.w)
        w = self.w
        w.BASE = self.tmp
        w.INBOX = self.tmp / "inbox"
        w.STATE = self.tmp / "state"
        w.WRITER = self.tmp / "writer"
        w.JOBS = self.tmp / "jobfolders"
        w.SHARED = self.tmp / "shared"
        w.LOG = self.tmp / "worker.log"
        w.CFG = self.tmp / "worker.json"
        for d in (w.INBOX, w.STATE, w.WRITER, w.JOBS, w.SHARED):
            d.mkdir(parents=True, exist_ok=True)
        w.scar_busy = lambda cfg: False
        w.brief_is_hard = lambda t: False
        w.touch_heartbeat = lambda *a, **k: None
        w.init_heartbeat = lambda *a, **k: None
        w.schedule_job_title = lambda *a, **k: None
        w.RUNNING.clear(); w.ADOPTED.clear(); w.RUNNING_META.clear(); w.JOB_HANDLES.clear()
        w._LAST_CLEAN = 0.0
        w._CFG_OK = None
        self.pids_to_kill = []
        self.procs = []
        self.cfg = {"hermes_cmd": [sys.executable], "hermes_home": str(self.tmp / "hh"),
                    "job_profile": "hermes-slave", "env": {}}

    def tearDown(self):
        for pid in self.pids_to_kill:
            kill_pid(pid)
        for p in self.procs:
            try:
                p.wait(timeout=5)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _write_script(self, name, body):
        d = self.tmp / "scripts"
        d.mkdir(parents=True, exist_ok=True)
        p = d / name
        p.write_text(body, encoding="utf-8")
        return p

    def _brief(self, key):
        b = self.w.INBOX / (key + ".md")
        b.write_text("title: lifecycle test\nkind: coding\n", encoding="utf-8")
        return b


class TestWindowsProcessLifecycle(WorkerLifecycleBase):
    @unittest.skipUnless(WIN, "Windows Job Objects and PowerShell CIM required")
    def test_a_child_tree_dies_after_job_end(self):
        w = self.w
        gpid_file = self.tmp / "grandchild.pid"
        fake = self._write_script("fake_job.py",
            "import subprocess, sys, time, pathlib\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "pathlib.Path(sys.argv[1]).write_text(str(p.pid))\n"
            "time.sleep(0.3)\n")
        w.build_hermes_cmd = lambda cfg, brief_text, d: [sys.executable, str(fake), str(gpid_file)]
        key = "wc-job-1"
        ok = w.start_job(key, self._brief(key), self.cfg)
        self.assertTrue(ok)
        p = w.RUNNING[key]
        end = time.time() + 10
        while p.poll() is None and time.time() < end:
            time.sleep(0.05)
        self.assertEqual(p.poll(), 0)
        gpid = int(gpid_file.read_text())
        self.pids_to_kill.append(gpid)
        self.assertTrue(w.pid_alive(gpid), "grandchild must be alive before cleanup")
        w.finalize_running_job(key, 0)
        self.assertTrue(wait_dead(gpid), "grandchild must be dead after job end")
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "done")
        self.assertTrue(st.get("cleanup", {}).get("job_object"))
        self.assertIsInstance(st.get("ram_at_end"), float)

    @unittest.skipUnless(WIN, "Windows Job Objects required")
    def test_b_ram_released_after_job_end(self):
        w = self.w
        gpid_file = self.tmp / "ramchild.pid"
        ready = self.tmp / "ramchild.ready"
        child = self._write_script("ram_child.py",
            "import sys, time, pathlib\n"
            "a = bytearray(128 * 1024 * 1024)\n"
            "for i in range(0, len(a), 4096):\n"
            "    a[i] = 1\n"
            "pathlib.Path(sys.argv[2]).write_text('r')\n"
            "time.sleep(120)\n")
        fake = self._write_script("ram_job.py",
            "import subprocess, sys, time, pathlib\n"
            "p = subprocess.Popen([sys.executable, sys.argv[2], 'x', sys.argv[3]])\n"
            "pathlib.Path(sys.argv[1]).write_text(str(p.pid))\n"
            "time.sleep(0.5)\n")
        w.build_hermes_cmd = lambda cfg, brief_text, d: [sys.executable, str(fake), str(gpid_file), str(child), str(ready)]
        key = "wc-ram-1"
        self.assertTrue(w.start_job(key, self._brief(key), self.cfg))
        p = w.RUNNING[key]
        end = time.time() + 15
        while not ready.exists() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(ready.exists(), "ram child never became ready")
        gpid = int(gpid_file.read_text())
        self.pids_to_kill.append(gpid)
        while p.poll() is None and time.time() < end:
            time.sleep(0.05)
        low = avail_phys()
        w.finalize_running_job(key, 0)
        self.assertTrue(wait_dead(gpid), "ram child must be dead after job end")
        recovered = 0
        end = time.time() + 10
        while time.time() < end:
            recovered = avail_phys() - low
            if recovered >= 64 * 1024 * 1024:
                break
            time.sleep(0.2)
        self.assertGreaterEqual(recovered, 64 * 1024 * 1024,
                                "RAM held by the child was not released (recovered %d bytes)" % recovered)

    @unittest.skipUnless(WIN, "Windows Job Objects required")
    def test_j_held_job_still_cleans_children(self):
        w = self.w
        gpid_file = self.tmp / "heldchild.pid"
        fake = self._write_script("held_job.py",
            "import subprocess, sys, time, pathlib\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "pathlib.Path(sys.argv[1]).write_text(str(p.pid))\n"
            "time.sleep(0.3)\n"
            "sys.exit(1)\n")
        w.build_hermes_cmd = lambda cfg, brief_text, d: [sys.executable, str(fake), str(gpid_file)]
        key = "wc-held-1"
        self.assertTrue(w.start_job(key, self._brief(key), self.cfg))
        w.save_json(w.STATE / (key + ".json"), dict(w.load_json(w.STATE / (key + ".json"), {}), state="held"))
        w._b5_hold_after_reject = lambda k, st: False
        p = w.RUNNING[key]
        end = time.time() + 10
        while p.poll() is None and time.time() < end:
            time.sleep(0.05)
        gpid = int(gpid_file.read_text())
        self.pids_to_kill.append(gpid)
        self.assertTrue(w.pid_alive(gpid))
        w.finalize_running_job(key, 1)
        self.assertTrue(wait_dead(gpid), "held job cleanup must kill leftover children")
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "held")
        self.assertTrue(st.get("cleanup", {}).get("job_object"))
        self.assertNotIn(key, w.RUNNING)

    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_c_sweep_never_kills_sibling_prefix_key(self):
        w = self.w
        sib_dir = w.JOBS / "wc-job-10" / "work"
        sib_dir.mkdir(parents=True, exist_ok=True)
        sib = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(sib_dir)])
        self.procs.append(sib)
        self.pids_to_kill.append(sib.pid)
        time.sleep(0.4)
        self.assertEqual(w.reap_job_python("wc-job-1"), 0, "sweep for wc-job-1 must not match wc-job-10")
        self.assertTrue(w.pid_alive(sib.pid), "sibling job wc-job-10 was killed by wc-job-1 cleanup")
        # the exact folder sweep for the real owner key does kill it
        n = w.reap_job_python("wc-job-10")
        self.assertGreaterEqual(n, 1)
        self.assertTrue(wait_dead(sib.pid))

    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_d_adopted_job_end_cleans_children_and_records(self):
        w = self.w
        key = "wc-adopt-1"
        job_work = w.JOBS / key / "work"
        job_work.mkdir(parents=True, exist_ok=True)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(job_work)])
        self.procs.append(child)
        self.pids_to_kill.append(child.pid)
        time.sleep(0.4)
        w.save_json(w.STATE / (key + ".json"), {"state": "running", "pid": 999999, "started": time.time() - 30})
        w.ADOPTED[key] = 999999
        w.poll_adopted()
        self.assertTrue(wait_dead(child.pid), "adopted job end must sweep leftover children")
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "done")
        self.assertTrue(st.get("adopted"))
        self.assertGreaterEqual(st.get("cleanup", {}).get("swept", 0), 1)
        self.assertNotIn(key, w.ADOPTED)

    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_e_stale_running_state_reconciled_to_lost(self):
        w = self.w
        key = "wc-lost-1"
        job_work = w.JOBS / key / "work"
        job_work.mkdir(parents=True, exist_ok=True)
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(job_work)])
        self.procs.append(child)
        self.pids_to_kill.append(child.pid)
        time.sleep(0.4)
        w.save_json(w.STATE / (key + ".json"), {"state": "running", "pid": 888888, "started": time.time() - 300,
                                                "worker_pid": 424242})
        fixed = w.reconcile_dead_states()
        self.assertIn(key, fixed)
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "lost")
        self.assertTrue(st.get("ended"))
        self.assertTrue(wait_dead(child.pid), "stale job's leftover child must be swept")
        rep = w.report()
        self.assertEqual(rep["jobs"][key]["state"], "lost")


class TestLifecycleLogic(WorkerLifecycleBase):
    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_rebuild_reap_retries_after_powershell_timeout(self):
        """Repro for the NUC3 RAM leak class: a CIM sweep that hits the timeout must retry
        once (not return 0 quietly) and each attempt must allow at least 60 s."""
        w = self.w
        calls = []

        class FakeResult:
            stdout = "2\n"
            stderr = ""
            returncode = 0

        def fake_run(argv, **kw):
            calls.append(kw.get("timeout"))
            if len(calls) == 1:
                raise subprocess.TimeoutExpired(argv, kw.get("timeout"))
            return FakeResult()

        orig = w.subprocess.run
        w.subprocess.run = fake_run
        try:
            n = w.reap_job_python("wc-slow-1")
        finally:
            w.subprocess.run = orig
        self.assertEqual(len(calls), 2,
                         "a timed-out CIM sweep must retry once, saw %d attempt(s)" % len(calls))
        self.assertEqual(n, 2, "retry result must be returned, got %r" % (n,))
        self.assertTrue(all(t is not None and t >= 60 for t in calls),
                        "sweep timeout must be at least 60s on Windows, got %r" % (calls,))

    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_rebuild_reap_bounded_after_all_timeouts(self):
        """When every attempt times out the sweep returns 0 after exactly one retry,
        it must not loop forever and must not pretend success."""
        w = self.w
        calls = []

        def fake_run(argv, **kw):
            calls.append(kw.get("timeout"))
            raise subprocess.TimeoutExpired(argv, kw.get("timeout"))

        orig = w.subprocess.run
        w.subprocess.run = fake_run
        try:
            n = w.reap_job_python("wc-slow-2")
        finally:
            w.subprocess.run = orig
        self.assertEqual(n, 0)
        self.assertEqual(len(calls), 2, "must try twice (initial + one retry), saw %d" % len(calls))
    def test_k_spawn_job_process_survives_restricted_parent_job(self):
        w = self.w
        proc = w.spawn_job_process([sys.executable, "-c", "print(42)"], str(self.tmp), dict(os.environ), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, _ = proc.communicate(timeout=20)
        self.assertEqual(proc.returncode, 0)
        self.assertIn(b"42", out)

    def test_f_launch_failure_returns_brief_to_inbox(self):
        w = self.w
        key = "wc-fail-1"
        b = self._brief(key)
        w.build_hermes_cmd = lambda cfg, brief_text, d: [str(self.tmp / "does-not-exist.exe")]
        self.assertFalse(w.start_job(key, b, self.cfg))
        self.assertTrue(b.exists(), "brief must be back in the inbox after a launch failure")
        self.assertFalse((w.JOBS / key / "brief.md").exists(), "brief must not be stranded in the job folder")
        self.assertFalse((w.STATE / (key + ".json")).exists())

    def test_g_poll_running_isolates_finalizer_errors(self):
        w = self.w
        class FakeP:
            def __init__(self, rc): self.rc = rc
            def poll(self): return self.rc
        w.RUNNING["bad"] = FakeP(0)
        w.RUNNING["good"] = FakeP(0)
        called = []
        def fake_finalize(key, rc):
            called.append(key)
            if key == "bad":
                raise RuntimeError("boom")
        w.finalize_running_job = fake_finalize
        w.poll_running()  # must not raise
        self.assertEqual(sorted(called), ["bad", "good"])

    def test_h_loop_survives_cycle_error(self):
        w = self.w
        calls = {"n": 0}
        def fake_cycle():
            calls["n"] += 1
            raise RuntimeError("cycle boom")
        real_sleep = time.sleep
        def fake_sleep(_s):
            if calls["n"] >= 2:
                raise StopIteration("stop test loop")
            real_sleep(0.01)
        w.run_cycle = fake_cycle
        err = []
        def runner():
            try:
                w.loop()
            except StopIteration:
                pass
            except Exception as e:
                err.append(e)
        real_loop_sleep = w.time.sleep
        w.time.sleep = fake_sleep
        try:
            t = threading.Thread(target=runner)
            t.start(); t.join(10)
        finally:
            w.time.sleep = real_loop_sleep
        self.assertFalse(t.is_alive())
        self.assertEqual(err, [])
        self.assertGreaterEqual(calls["n"], 2)

    def test_i_cleanup_old_skips_live_jobs(self):
        w = self.w
        live = "wc-live-1"; old = "wc-old-1"
        for k in (live, old):
            (w.JOBS / k).mkdir(parents=True, exist_ok=True)
            sf = w.STATE / (k + ".json")
            w.save_json(sf, {"state": "done", "ended": time.time() - 10 * 86400})
            os.utime(sf, (time.time() - 4 * 86400, time.time() - 4 * 86400))
        w.RUNNING[live] = object()
        w._LAST_CLEAN = 0.0
        w.cleanup_old_job_folders()
        self.assertTrue((w.STATE / (live + ".json")).exists(), "live job state must not be deleted")
        self.assertTrue((w.JOBS / live).exists(), "live job folder must not be deleted")
        self.assertFalse((w.STATE / (old + ".json")).exists(), "old finished job state should be cleaned")
        self.assertFalse((w.JOBS / old).exists(), "old finished job folder should be cleaned")


if __name__ == "__main__":
    unittest.main(verbosity=2)
