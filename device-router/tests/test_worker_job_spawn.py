#!/usr/bin/env python3
'''Tests for device-router/worker_job_spawn.py (worker gateway breakaway fix).

Run from the repo root:
    python device-router/tests/test_worker_job_spawn.py -v

On Windows the probes create a real job object WITHOUT JOB_OBJECT_LIMIT_BREAKAWAY_OK
(the state the worker's Hermes CLI child lands in under Task Scheduler) and prove:
  1. the legacy worker spawn flags (CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP |
     CREATE_BREAKAWAY_FROM_JOB) fail with WinError 5: this is the exact
     "windows_breakaway_unavailable" failure, and it reproduces before the fix;
  2. spawn_job_child() puts the child in a job that sets BREAKAWAY_OK and the child
     can then spawn with the Hermes gateway detach flags (also CREATE_BREAKAWAY_FROM_JOB)
     successfully: passes after the fix.

Non-Windows hosts skip the Win32 job-object probes; constant and passthrough tests run.
'''
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "device-router"))

import worker_job_spawn as wjs  # noqa: E402

WIN = sys.platform == "win32"

NO_BREAKAWAY_JOB_PRELUDE = r'''
import ctypes, ctypes.wintypes as w


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", w.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", w.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", w.DWORD),
                ("SchedulingClass", w.DWORD)]


class _Io(ctypes.Structure):
    _fields_ = [("Counters", ctypes.c_ulonglong * 6)]


class _Ext(ctypes.Structure):
    _fields_ = [("Basic", _Basic), ("Io", _Io), ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def make_no_breakaway_job():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = w.HANDLE
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, w.LPCWSTR]
    k.CreateJobObjectW.restype = w.HANDLE
    k.SetInformationJobObject.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.SetInformationJobObject.restype = ctypes.c_int
    k.AssignProcessToJobObject.argtypes = [w.HANDLE, w.HANDLE]
    k.AssignProcessToJobObject.restype = ctypes.c_int
    job = k.CreateJobObjectW(None, None)
    lim = _Ext()
    lim.Basic.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE only: no BREAKAWAY_OK
    if not k.SetInformationJobObject(job, 9, ctypes.byref(lim), ctypes.sizeof(lim)):
        raise SystemExit("SetInformationJobObject failed: %d" % ctypes.get_last_error())
    if not k.AssignProcessToJobObject(job, k.GetCurrentProcess()):
        raise SystemExit("AssignProcessToJobObject failed: %d" % ctypes.get_last_error())
    return job


def own_job_flags():
    k = ctypes.windll.kernel32
    e = _Ext()
    if not k.QueryInformationJobObject(None, 9, ctypes.byref(e), ctypes.sizeof(e), None):
        return None
    return int(e.Basic.LimitFlags)
'''

LEGACY_PROBE = NO_BREAKAWAY_JOB_PRELUDE + r'''
import json, subprocess, sys
make_no_breakaway_job()
out = {"job_flags": own_job_flags()}
try:
    p = subprocess.Popen([sys.executable, "-c", "print(1)"],
                         creationflags=0x08000000 | 0x00000200 | 0x01000000,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    p.wait()
    out["legacy"] = "spawned"
except OSError as exc:
    out["legacy"] = "error"
    out["winerror"] = getattr(exc, "winerror", None)
try:
    p = subprocess.Popen([sys.executable, "-c", "print(1)"],
                         creationflags=0x08000000 | 0x00000200,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    p.wait()
    out["plain"] = "spawned"
except OSError as exc:
    out["plain"] = "error"
print(json.dumps(out))
'''

GRANDCHILD_PROBE = r'''
import json, subprocess, sys
sys.path.insert(0, sys.argv[1])
import worker_job_spawn as wjs
out = {"job_flags": wjs.job_limit_flags()}
try:
    p = subprocess.Popen([sys.executable, "-c", "print(1)"],
                         creationflags=wjs.GATEWAY_DETACH_FLAGS,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    p.wait()
    out["breakaway"] = "spawned"
except OSError as exc:
    out["breakaway"] = "error"
    out["winerror"] = getattr(exc, "winerror", None)
print(json.dumps(out))
'''

FIXED_PROBE = NO_BREAKAWAY_JOB_PRELUDE + r'''
import json, subprocess, sys
sys.path.insert(0, sys.argv[1])
import worker_job_spawn as wjs
make_no_breakaway_job()
proc = wjs.spawn_job_child([sys.executable, "-c", sys.argv[2], sys.argv[1]],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL)
so, se = proc.communicate(timeout=60)
print(json.dumps({"parent_job_flags": own_job_flags(), "rc": proc.returncode,
                  "grandchild": json.loads(so.decode("utf-8", "replace").strip().splitlines()[-1]),
                  "stderr": se.decode("utf-8", "replace")[-400:]}))
'''


def run_probe(script, *extra):
    res = subprocess.run([sys.executable, "-c", script, str(REPO / "device-router"), *extra],
                         capture_output=True, text=True, timeout=120)
    if res.returncode != 0:
        raise AssertionError("probe failed rc=%s stderr=%s" % (res.returncode, res.stderr[-1200:]))
    return json.loads(res.stdout.strip().splitlines()[-1])


class Constants(unittest.TestCase):
    def test_flags_match_win32_and_worker(self):
        self.assertEqual(wjs.CREATE_SUSPENDED, 0x4)
        self.assertEqual(wjs.CREATE_NEW_PROCESS_GROUP, 0x200)
        self.assertEqual(wjs.CREATE_NO_WINDOW, 0x08000000)
        self.assertEqual(wjs.CREATE_BREAKAWAY_FROM_JOB, 0x01000000)
        self.assertEqual(wjs.JOB_OBJECT_LIMIT_BREAKAWAY_OK, 0x0800)
        self.assertEqual(wjs.WORKER_JOB_FLAGS, 0x08000000 | 0x200)
        self.assertEqual(wjs.GATEWAY_DETACH_FLAGS, 0x08000000 | 0x200 | 0x01000000)
        self.assertFalse(wjs.WORKER_JOB_FLAGS & wjs.CREATE_BREAKAWAY_FROM_JOB)


class PosixPassthrough(unittest.TestCase):
    @unittest.skipIf(WIN, "POSIX branch only")
    def test_spawn_job_child_is_plain_popen_off_windows(self):
        proc = wjs.spawn_job_child([sys.executable, "-c", "print('ok')"],
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out, _ = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(out.decode().strip(), "ok")


class WindowsReproduction(unittest.TestCase):
    @unittest.skipUnless(WIN, "Windows job objects only")
    def test_legacy_worker_breakaway_flags_fail_inside_no_breakaway_job(self):
        out = run_probe(LEGACY_PROBE)
        self.assertEqual(out["job_flags"], 0x2000)
        self.assertEqual(out["legacy"], "error")
        self.assertEqual(out["winerror"], 5)
        self.assertEqual(out["plain"], "spawned")


class WindowsFix(unittest.TestCase):
    @unittest.skipUnless(WIN, "Windows job objects only")
    def test_spawn_job_child_child_can_spawn_gateway_with_breakaway(self):
        out = run_probe(FIXED_PROBE, GRANDCHILD_PROBE)
        self.assertEqual(out["parent_job_flags"], 0x2000)
        self.assertEqual(out["rc"], 0)
        gc = out["grandchild"]
        self.assertTrue(gc["job_flags"] & wjs.JOB_OBJECT_LIMIT_BREAKAWAY_OK,
                        "child job lacks BREAKAWAY_OK: %r" % gc)
        self.assertEqual(gc["breakaway"], "spawned",
                         "child gateway-style breakaway spawn failed: %r" % gc)


if __name__ == "__main__":
    unittest.main(verbosity=2)
