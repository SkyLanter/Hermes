"""Spawn device-router worker job children so their gateway spawns can break away.

Root cause (measured on NUC2, Windows 11, Dec 27 2026)
-----------------------------------------------------
The worker (``worker.py``) starts each Hermes job CLI with
``CREATE_BREAKAWAY_FROM_JOB`` (0x01000000). Under the Task Scheduler
``HermesWorkerLimited`` task that spawn succeeds, but the child lands in the
outer logon-session job object, whose limit flags are 0 and which does NOT set
``JOB_OBJECT_LIMIT_BREAKAWAY_OK``. When the Hermes CLI job then starts its
gateway daemon (``hermes_cli.gateway_runtime_start.spawn_unmanaged_gateway``
-> ``windows_detach_popen_kwargs`` also uses ``CREATE_BREAKAWAY_FROM_JOB``),
``CreateProcess`` fails with ``WinError 5: Access is denied`` and Hermes reports
``Gateway inaccessible: windows_breakaway_unavailable``.

Why the obvious fixes are not enough
------------------------------------
* Retrying the gateway spawn without the breakaway bit (a fallback) starts the
  gateway, but inside a job the process can never leave; any later detached
  spawn (update watcher, restart) fails the same way.
* Dropping ``CREATE_BREAKAWAY_FROM_JOB`` from the worker's own spawn does not
  help either: a plain child of the Task Scheduler job silently breaks away to
  the same no-breakaway logon-session job.

Fix
---
``spawn_job_child()`` starts the job CLI suspended, assigns it to a
worker-owned job object that sets ``JOB_OBJECT_LIMIT_BREAKAWAY_OK`` (0x0800)
with NO ``KILL_ON_JOB_CLOSE`` (jobs still outlive a worker restart), then
resumes it. The Hermes CLI job now sits in a job that permits breakaway, so
its gateway spawn with ``CREATE_BREAKAWAY_FROM_JOB`` succeeds and the daemon
outlives the job as before. The worker itself stays non-elevated.

The helper is a Win32-only behavior; on other platforms it is a plain
``subprocess.Popen``. Python is used because ``worker.py`` and its tests are
Python; a Rust binary would add a new component to the logon path without
changing the job-object behavior.
"""

from __future__ import annotations

import ctypes
import subprocess
import sys

# Win32 process creation flags (same values worker.py and the Hermes CLI use).
CREATE_SUSPENDED = 0x00000004
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
CREATE_BREAKAWAY_FROM_JOB = 0x01000000

# JOB_OBJECT_LIMIT_BREAKAWAY_OK: children may be created with CREATE_BREAKAWAY_FROM_JOB.
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x0800
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

# Flags the worker uses for its Hermes job CLI: hidden, own process group, suspended
# until bound to the breakaway job. CREATE_BREAKAWAY_FROM_JOB is deliberately absent.
WORKER_JOB_FLAGS = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP
# Flags the Hermes gateway client uses (hermes_cli._subprocess_compat.windows_detach_flags).
GATEWAY_DETACH_FLAGS = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB

_BREAKAWAY_JOB_HANDLE = None


class _BasicLimits(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [("Counters", ctypes.c_uint64 * 6)]


class _ExtendedLimits(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimits),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _kernel32():
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k.CreateJobObjectW.restype = ctypes.c_void_p
    k.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    k.SetInformationJobObject.restype = ctypes.c_int
    k.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k.AssignProcessToJobObject.restype = ctypes.c_int
    return k


def _ntdll():
    n = ctypes.WinDLL("ntdll", use_last_error=True)
    n.NtResumeProcess.argtypes = [ctypes.c_void_p]
    n.NtResumeProcess.restype = ctypes.c_long
    return n


def breakaway_job_handle() -> int:
    """Return a process-wide job object handle that sets BREAKAWAY_OK (Windows only).

    Created once and never closed. No KILL_ON_JOB_CLOSE: a long Hermes job keeps
    running if the worker is restarted. Raises OSError if the job cannot be made.
    """
    global _BREAKAWAY_JOB_HANDLE
    if _BREAKAWAY_JOB_HANDLE:
        return _BREAKAWAY_JOB_HANDLE
    k = _kernel32()
    job = k.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())
    limits = _ExtendedLimits()
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_BREAKAWAY_OK
    if not k.SetInformationJobObject(job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                     ctypes.byref(limits), ctypes.sizeof(limits)):
        error = ctypes.get_last_error()
        k.CloseHandle(job)
        raise ctypes.WinError(error)
    _BREAKAWAY_JOB_HANDLE = job
    return job


def job_limit_flags() -> int | None:
    """Limit flags of the innermost job this process is in, or None when not in a job."""
    if sys.platform != "win32":
        return None
    k = ctypes.windll.kernel32
    info = _ExtendedLimits()
    ok = k.QueryInformationJobObject(None, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                     ctypes.byref(info), ctypes.sizeof(info), None)
    if not ok:
        return None
    return int(info.BasicLimitInformation.LimitFlags)


def spawn_job_child(argv, **popen_kwargs) -> subprocess.Popen:
    """Start a Hermes job CLI child that can spawn its gateway with breakaway.

    Windows: the child is created suspended with hidden/no-window flags, bound to
    the worker's breakaway-enabled job object, then resumed. ``popen_kwargs`` must
    not carry ``creationflags`` (any given are merged; CREATE_BREAKAWAY_FROM_JOB is
    stripped because the child must land inside our job). Other platforms: plain
    ``subprocess.Popen(argv, **popen_kwargs)``.
    """
    if sys.platform != "win32":
        return subprocess.Popen(argv, **popen_kwargs)
    flags = popen_kwargs.pop("creationflags", 0)
    flags = (flags & ~CREATE_BREAKAWAY_FROM_JOB) | WORKER_JOB_FLAGS | CREATE_SUSPENDED
    proc = subprocess.Popen(argv, creationflags=flags, **popen_kwargs)
    try:
        job = breakaway_job_handle()
        if not _kernel32().AssignProcessToJobObject(job, int(proc._handle)):
            raise ctypes.WinError(ctypes.get_last_error())
    except OSError:
        # Never leave a suspended child behind; resume it in the parent's job.
        _ntdll().NtResumeProcess(int(proc._handle))
        raise
    _ntdll().NtResumeProcess(int(proc._handle))
    return proc
