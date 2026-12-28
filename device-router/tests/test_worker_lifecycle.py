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
  L. a running job tree survives the worker process exiting and is adopted by the next worker
  M. sweep spares another job's process whose command line mentions this job's folder
  N. one brief that fails to launch does not block the next good brief in the same cycle
  O. a brief that keeps failing to launch gets a failed state and is set aside (not deleted)
  P. finalize keeps the key in RUNNING when the state save fails
  Q. the PowerShell CIM sweep fallback follows the same owner-scoped rules
  R. an adopted job whose root exits before cleanup still has its orphaned child swept (recorded tree)
  S. an unexpected start_job exception is counted per key and does not shelve the brief on try 1
  T. an unexpected start_job exception repeated to the limit writes a failed state and sets aside
  U. a brief-specific ValueError from start_job is counted per key, never CONFIG-FAIL queue block
  V. a job_profile refusal (ProfileRefused) still blocks the whole queue (CONFIG-FAIL)
  W. ram_pct works on non-Windows hosts (no unconditional ctypes.windll)
  X. a swarm-input HOLD stays queued, is never counted, and does not block later briefs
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

    def _spawn_orphan_tree(self, name):
        """Start a root python process that spawns a long-lived child and exits. Returns (root_pid, child_pid);
        the child stays alive and its ParentProcessId still points at the dead root."""
        pidfile = self.tmp / (name + ".childpid")
        scr = self._write_script(name + ".py",
            "import subprocess, sys, time, pathlib\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "pathlib.Path(sys.argv[1]).write_text(str(p.pid))\n"
            "time.sleep(0.2)\n")
        root = subprocess.Popen([sys.executable, str(scr), str(pidfile)])
        self.procs.append(root)
        root.wait(timeout=20)
        end = time.time() + 10
        while not pidfile.exists() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(pidfile.exists(), "orphan tree child pid file missing")
        child = int(pidfile.read_text())
        self.pids_to_kill.append(child)
        return root.pid, child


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
        # the spawned process is the recorded root (live running state) of its own job wc-job-10
        w.save_json(w.STATE / "wc-job-10.json", {"state": "running", "pid": sib.pid, "started": time.time()})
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
        root_pid, child = self._spawn_orphan_tree("adopt_spawner")
        self.assertTrue(w.pid_alive(child))
        w.save_json(w.STATE / (key + ".json"), {"state": "running", "pid": root_pid, "started": time.time() - 30})
        w.ADOPTED[key] = root_pid
        w.poll_adopted()
        self.assertTrue(wait_dead(child), "adopted job end must sweep leftover children")
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "done")
        self.assertTrue(st.get("adopted"))
        self.assertGreaterEqual(st.get("cleanup", {}).get("swept", 0), 1)
        self.assertNotIn(key, w.ADOPTED)

    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_e_stale_running_state_reconciled_to_lost(self):
        w = self.w
        key = "wc-lost-1"
        root_pid, child = self._spawn_orphan_tree("lost_spawner")
        self.assertTrue(w.pid_alive(child))
        w.save_json(w.STATE / (key + ".json"), {"state": "running", "pid": root_pid, "started": time.time() - 300,
                                                "worker_pid": 424242})
        fixed = w.reconcile_dead_states()
        self.assertIn(key, fixed)
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "lost")
        self.assertTrue(st.get("ended"))
        self.assertTrue(wait_dead(child), "stale job's leftover child must be swept")
        rep = w.report()
        self.assertEqual(rep["jobs"][key]["state"], "lost")

    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_m_sweep_spares_other_job_whose_command_line_mentions_folder(self):
        w = self.w
        own = "wc-own-1"
        other = "wc-other-1"
        own_work = w.JOBS / own / "work"
        own_work.mkdir(parents=True, exist_ok=True)
        # another job's process carries this job's folder path in its arguments (its brief mentions it)
        oth = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(own_work) + "\\"])
        self.procs.append(oth)
        self.pids_to_kill.append(oth.pid)
        w.save_json(w.STATE / (other + ".json"), {"state": "running", "pid": oth.pid, "started": time.time()})
        w.RUNNING[other] = oth
        time.sleep(0.4)
        self.assertEqual(w.reap_job_python(own), 0, "argument mention alone must not match a process")
        self.assertTrue(w.pid_alive(oth.pid), "other running job must not be killed by this job's sweep")
        # even with no live state file, a bare command-line mention is not ownership
        (w.STATE / (other + ".json")).unlink()
        w.RUNNING.pop(other, None)
        self.assertEqual(w.reap_job_python(own), 0)
        self.assertTrue(w.pid_alive(oth.pid))

    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_q_powershell_fallback_sweep_is_owner_scoped(self):
        w = self.w
        w.psutil = None  # force the PowerShell CIM fallback
        key = "wc-ps-1"
        other = "wc-ps-other-1"
        own_work = w.JOBS / key / "work"
        own_work.mkdir(parents=True, exist_ok=True)
        root_pid, child = self._spawn_orphan_tree("ps_spawner")
        self.assertTrue(w.pid_alive(child))
        w.save_json(w.STATE / (key + ".json"), {"state": "running", "pid": root_pid, "started": time.time()})
        oth = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)", str(own_work) + "\\"])
        self.procs.append(oth)
        self.pids_to_kill.append(oth.pid)
        w.save_json(w.STATE / (other + ".json"), {"state": "running", "pid": oth.pid, "started": time.time()})
        time.sleep(0.4)
        n = w.reap_job_python(key)
        self.assertGreaterEqual(n, 1)
        self.assertTrue(wait_dead(child), "PowerShell fallback must kill this job's orphan child")
        self.assertTrue(w.pid_alive(oth.pid), "PowerShell fallback must spare another running job")

    @unittest.skipUnless(WIN, "Windows PowerShell CIM sweep required")
    def test_r_adopted_job_orphan_swept_after_root_exits(self):
        w = self.w
        key = "wc-adopt-orphan-1"
        childpid_file = self.tmp / "adopt_orphan.childpid"
        hold_scr = self._write_script("adopt_orphan_root.py",
            "import subprocess, sys, time, pathlib\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "pathlib.Path(sys.argv[1]).write_text(str(p.pid))\n"
            "time.sleep(120)\n")
        root = subprocess.Popen([sys.executable, str(hold_scr), str(childpid_file)])
        self.procs.append(root)
        end = time.time() + 15
        while not childpid_file.exists() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(childpid_file.exists(), "orphan root never wrote child pid")
        child = int(childpid_file.read_text())
        self.pids_to_kill.extend([root.pid, child])
        w.save_json(w.STATE / (key + ".json"), {"state": "running", "pid": root.pid, "started": time.time() - 30})
        adopted = w.adopt_running_jobs()
        self.assertIn(key, adopted)
        st = w.load_json(w.STATE / (key + ".json"), {})
        recorded = {int(x[0]) for x in st.get("tree", [])}
        self.assertIn(child, recorded, "adopted job must record its live descendants (pid + creation time)")
        # the root exits on its own BEFORE cleanup; the child (system python outside the job folder,
        # no folder path in its command line) is an orphan with a dead parent
        kill_pid(root.pid)
        self.assertTrue(wait_dead(root.pid))
        self.assertTrue(w.pid_alive(child), "child must still be alive before its job is finalized")
        w.poll_adopted()
        self.assertTrue(wait_dead(child), "orphaned child of an adopted job must be swept via the recorded tree")
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "done")
        self.assertGreaterEqual(st.get("cleanup", {}).get("swept", 0), 1)
        self.assertNotIn(key, w.ADOPTED)

    @unittest.skipUnless(WIN, "Windows Job Objects and PowerShell CIM required")
    def test_l_job_survives_worker_exit_and_is_adopted(self):
        w = self.w
        key = "wc-survive-1"
        sleep_scr = self._write_script("survive_sleep.py",
            "import subprocess, sys, time, pathlib\n"
            "g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])\n"
            "pathlib.Path(sys.argv[1]).write_text(str(__import__('os').getpid()) + ' ' + str(g.pid))\n"
            "time.sleep(120)\n")
        pidfile = self.tmp / "survive.pids"
        wcfg = dict(self.cfg)
        (self.tmp / "worker.json").write_text(json.dumps(wcfg), encoding="utf-8")
        launcher = self._write_script("worker_child.py",
            "import importlib.util, json, os, sys\n"
            "from pathlib import Path\n"
            "worker_py, base, jobs, key, target, pidfile = sys.argv[1:7]\n"
            "spec = importlib.util.spec_from_file_location('wchild', worker_py)\n"
            "w = importlib.util.module_from_spec(spec); spec.loader.exec_module(w)\n"
            "w.BASE = Path(base); w.INBOX = w.BASE / 'inbox'; w.STATE = w.BASE / 'state'\n"
            "w.WRITER = w.BASE / 'writer'; w.JOBS = Path(jobs); w.SHARED = w.BASE / 'shared'\n"
            "w.LOG = w.BASE / 'worker.log'; w.CFG = w.BASE / 'worker.json'\n"
            "for d in (w.INBOX, w.STATE, w.WRITER, w.JOBS, w.SHARED): d.mkdir(parents=True, exist_ok=True)\n"
            "w.scar_busy = lambda cfg: False; w.brief_is_hard = lambda t: False\n"
            "w.touch_heartbeat = lambda *a, **k: None; w.init_heartbeat = lambda *a, **k: None\n"
            "w.schedule_job_title = lambda *a, **k: None\n"
            "w.build_hermes_cmd = lambda cfg, text, d: [sys.executable, target, pidfile]\n"
            "b = w.INBOX / (key + '.md'); b.write_text('title: survive\\nkind: coding\\n')\n"
            "cfg = {'hermes_cmd': [sys.executable], 'hermes_home': str(w.BASE / 'hh'),\n"
            "       'job_profile': 'hermes-slave', 'env': {}}\n"
            "ok = w.start_job(key, b, cfg)\n"
            "print('STARTED', ok, flush=True)\n"
            "os._exit(0)\n")
        r = subprocess.run([sys.executable, str(launcher), str(WORKER_PY), str(self.tmp), str(w.JOBS),
                            key, str(sleep_scr), str(pidfile)], capture_output=True, text=True, timeout=90)
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("STARTED True", r.stdout)
        end = time.time() + 10
        while not pidfile.exists() and time.time() < end:
            time.sleep(0.05)
        self.assertTrue(pidfile.exists(), "job never wrote its pid")
        job_pid, grand_pid = (int(x) for x in pidfile.read_text().split())
        self.pids_to_kill.extend([job_pid, grand_pid])
        time.sleep(0.5)
        self.assertTrue(w.pid_alive(job_pid), "job process died when the worker process exited (kill-on-close?)")
        self.assertTrue(w.pid_alive(grand_pid), "job grandchild died when the worker process exited")
        adopted = w.adopt_running_jobs()
        self.assertIn(key, adopted)
        self.assertEqual(w.ADOPTED.get(key), job_pid)
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "running")
        # explicit termination at normal job end still kills the whole tree
        w.JOB_HANDLES.clear()
        w.ADOPTED.pop(key, None)
        w.RUNNING.clear()
        w.cleanup_job_processes(key, job_pid, sweep=True)
        self.assertTrue(wait_dead(job_pid), "explicit cleanup must kill the surviving job root")
        self.assertTrue(wait_dead(grand_pid), "explicit cleanup must kill the surviving job child")


class TestLifecycleLogic(WorkerLifecycleBase):
    @unittest.skipUnless(WIN, "Windows Job Objects required")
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


    def test_n_per_brief_launch_failure_does_not_block_next_brief(self):
        w = self.w
        (w.CFG).write_text(json.dumps(self.cfg), encoding="utf-8")
        bad_key, good_key = "wc-badbrief-1", "wc-goodbrief-1"
        bad = self._brief(bad_key)
        os.utime(bad, (time.time() - 20, time.time() - 20))
        good = self._brief(good_key)
        w.build_hermes_cmd = (lambda cfg, text, d: [str(self.tmp / "nope-missing.exe")] if d.name == bad_key
                              else [sys.executable, "-c", "import time; time.sleep(30)"])
        w.run_cycle()
        self.assertIn(good_key, w.RUNNING, "a second good brief must still start after one brief fails to launch")
        self.assertTrue(bad.exists(), "failed brief stays in the inbox while attempts remain")
        self.assertEqual(w.LAUNCH_ATTEMPTS.get(bad_key), 1)
        p = w.RUNNING.pop(good_key)
        p.kill()
        try:
            p.wait(timeout=5)
        except Exception:
            pass

    def test_o_brief_set_aside_after_max_launch_attempts(self):
        w = self.w
        (w.CFG).write_text(json.dumps(self.cfg), encoding="utf-8")
        key = "wc-badbrief-2"
        bad = self._brief(key)
        w.build_hermes_cmd = lambda cfg, text, d: [str(self.tmp / "nope-missing.exe")]
        for i in range(w.LAUNCH_FAIL_MAX):
            w.run_cycle()
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "failed")
        self.assertFalse(bad.exists(), "brief must be moved out of the inbox after max attempts")
        aside = w.INBOX / "set-aside" / (key + ".md")
        self.assertTrue(aside.exists(), "brief must be set aside, never deleted")
        self.assertNotIn(key, w.LAUNCH_ATTEMPTS)

    def test_s_start_job_exception_counted_once_keeps_brief_in_inbox(self):
        w = self.w
        (w.CFG).write_text(json.dumps(self.cfg), encoding="utf-8")
        bad_key, good_key = "wc-startexc-1", "wc-startexc-good-1"
        bad = self._brief(bad_key)
        os.utime(bad, (time.time() - 20, time.time() - 20))
        good = self._brief(good_key)
        real_start = w.start_job
        state = {"raised": 0}
        def flaky_start_job(key, b, cfg):
            if key == bad_key:
                state["raised"] += 1
                raise RuntimeError("transient locked file")
            return real_start(key, b, cfg)
        w.start_job = flaky_start_job
        w.build_hermes_cmd = lambda cfg, text, d: [sys.executable, "-c", "import time; time.sleep(30)"]
        w.run_cycle()
        self.assertEqual(state["raised"], 1)
        self.assertTrue(bad.exists(), "brief must stay in the inbox after one unexpected start_job error")
        self.assertEqual(w.LAUNCH_ATTEMPTS.get(bad_key), 1)
        self.assertFalse((w.STATE / (bad_key + ".json")).exists(),
                         "no failed state may be written before the attempt limit")
        self.assertIn(good_key, w.RUNNING, "the next good brief must still start in the same cycle")
        p = w.RUNNING.pop(good_key)
        p.kill()
        try:
            p.wait(timeout=5)
        except Exception:
            pass

    def test_t_start_job_exception_set_aside_at_limit(self):
        w = self.w
        (w.CFG).write_text(json.dumps(self.cfg), encoding="utf-8")
        key = "wc-startexc-2"
        bad = self._brief(key)
        def always_raise(k, b, cfg):
            raise RuntimeError("persistent locked file")
        w.start_job = always_raise
        for i in range(w.LAUNCH_FAIL_MAX - 1):
            w.run_cycle()
            self.assertTrue(bad.exists(), "brief must stay in the inbox before the limit")
            self.assertFalse((w.STATE / (key + ".json")).exists())
        w.run_cycle()
        st = w.load_json(w.STATE / (key + ".json"), {})
        self.assertEqual(st.get("state"), "failed")
        self.assertFalse(bad.exists(), "brief must leave the inbox at the limit")
        self.assertTrue((w.INBOX / "set-aside" / (key + ".md")).exists(), "brief must be set aside, never deleted")
        self.assertNotIn(key, w.LAUNCH_ATTEMPTS)

    def test_u_brief_specific_valueerror_does_not_block_queue(self):
        w = self.w
        (w.CFG).write_text(json.dumps(self.cfg), encoding="utf-8")
        bad_key, good_key = "wc-valerr-1", "wc-valerr-good-1"
        bad = self._brief(bad_key)
        os.utime(bad, (time.time() - 20, time.time() - 20))
        good = self._brief(good_key)
        real_start = w.start_job
        def value_err_start(key, b, cfg):
            if key == bad_key:
                raise ValueError("provider_pin.json is refused: nebius is never allowed")
            return real_start(key, b, cfg)
        w.start_job = value_err_start
        w.build_hermes_cmd = lambda cfg, text, d: [sys.executable, "-c", "import time; time.sleep(30)"]
        w.run_cycle()
        self.assertTrue(bad.exists(), "bad brief stays queued after a brief-specific ValueError")
        self.assertEqual(w.LAUNCH_ATTEMPTS.get(bad_key), 1)
        self.assertFalse((w.STATE / (bad_key + ".json")).exists(),
                         "no failed state before the attempt limit")
        self.assertIn(good_key, w.RUNNING,
                      "a brief-specific ValueError must not block the next good brief")
        p = w.RUNNING.pop(good_key)
        p.kill()
        try:
            p.wait(timeout=5)
        except Exception:
            pass

    def test_v_profile_refusal_still_blocks_the_whole_queue(self):
        w = self.w
        bad_cfg = dict(self.cfg, job_profile="")
        (w.CFG).write_text(json.dumps(bad_cfg), encoding="utf-8")
        key = "wc-profref-1"
        b = self._brief(key)
        w.build_hermes_cmd = lambda cfg, text, d: [sys.executable, "-c", "import time; time.sleep(30)"]
        w.run_cycle()
        self.assertTrue(b.exists(), "brief must stay queued when job_profile is refused")
        self.assertFalse(w.RUNNING, "no job may start when job_profile is refused")

    def test_w_ram_pct_works_without_ctypes_windll(self):
        w = self.w
        v = w.ram_pct()
        self.assertIsInstance(v, float)
        self.assertGreaterEqual(v, 0.0)
        self.assertLessEqual(v, 100.0)
        old = w.os.name
        try:
            w.os.name = "posix"  # forces the non-Windows branch even on a Windows test host
            v2 = w.ram_pct()
        finally:
            w.os.name = old
        self.assertIsInstance(v2, float)
        self.assertGreaterEqual(v2, 0.0)
        self.assertLessEqual(v2, 100.0)

    def test_x_swarm_input_hold_keeps_brief_queued_and_next_brief_starts(self):
        w = self.w
        (w.CFG).write_text(json.dumps(self.cfg), encoding="utf-8")
        bad_key, good_key = "wc-swarmhold-1", "wc-swarmhold-good-1"
        bad = self._brief(bad_key)
        os.utime(bad, (time.time() - 20, time.time() - 20))
        good = self._brief(good_key)
        real_start = w.start_job
        def hold_start(key, b, cfg):
            if key == bad_key:
                raise w.SwarmInputHold("swarm input verification required but sidecar missing; holding the job")
            return real_start(key, b, cfg)
        w.start_job = hold_start
        w.build_hermes_cmd = lambda cfg, text, d: [sys.executable, "-c", "import time; time.sleep(30)"]
        w.run_cycle()
        self.assertTrue(bad.exists(), "held brief must stay queued")
        self.assertIsNone(w.LAUNCH_ATTEMPTS.get(bad_key), "a HOLD must never be counted as a launch failure")
        self.assertIn(good_key, w.RUNNING, "later briefs may still start while one brief is on HOLD")
        p = w.RUNNING.pop(good_key)
        p.kill()
        try:
            p.wait(timeout=5)
        except Exception:
            pass

    def test_p_finalize_keeps_running_key_when_state_save_fails(self):
        w = self.w
        key = "wc-savefail-1"
        w.save_json(w.STATE / (key + ".json"), {"state": "running", "pid": 12345, "started": time.time()})
        class FakeP:
            def poll(self): return 0
        w.RUNNING[key] = FakeP()
        w.cleanup_job_processes = lambda *a, **k: {"job_object": False, "swept": 0}
        w.finish_swarm_io = lambda *a, **k: None
        real_save = w.save_json
        def bad_save(p, data):
            raise OSError("disk full")
        w.save_json = bad_save
        with self.assertRaises(OSError):
            w.finalize_running_job(key, 0)
        self.assertIn(key, w.RUNNING, "key must stay in RUNNING while the state save has failed")
        w.save_json = real_save
        w.finalize_running_job(key, 0)
        self.assertNotIn(key, w.RUNNING)
        self.assertEqual(w.load_json(w.STATE / (key + ".json"), {}).get("state"), "done")


if __name__ == "__main__":
    unittest.main(verbosity=2)
