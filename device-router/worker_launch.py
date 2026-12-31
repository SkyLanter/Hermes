"""Windows launch helpers for device-router worker child processes.

Background: Windows Task Scheduler runs a task's process inside a job object that does
not set JOB_OBJECT_LIMIT_BREAKAWAY_OK. A worker started that way cannot create its
Hermes CLI child with CREATE_BREAKAWAY_FROM_JOB (CreateProcess fails with WinError 5,
reported by the Hermes gateway client as
"Gateway inaccessible: windows_breakaway_unavailable (WinError 5: Access is denied)").

spawn_worker_child() tries the detached breakaway spawn first and, when Windows refuses
the breakaway bit, retries once without it so the job still starts inside the parent's
job. The preferred start for the worker itself is the Startup folder launcher, which
runs it in the normal interactive desktop session at medium integrity (no Task
Scheduler job object, not elevated).
"""

from __future__ import annotations

import subprocess
import sys

# Win32 process creation flags (same values used by worker.py and the Hermes CLI).
CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_BREAKAWAY_FROM_JOB = 0x01000000

WORKER_SPAWN_FLAGS = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB
WORKER_SPAWN_FLAGS_NO_BREAKAWAY = CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP

ERROR_ACCESS_DENIED = 5


def _breakaway_refused(exc: OSError) -> bool:
    """True when Windows refused CREATE_BREAKAWAY_FROM_JOB (WinError 5)."""
    return getattr(exc, "winerror", None) == ERROR_ACCESS_DENIED


def spawn_worker_child(argv, *, popen=None, platform=None, **popen_kwargs):
    """Start a worker child process (the Hermes job CLI).

    Returns ``(proc, mode)`` where ``mode`` is ``"breakaway"`` when the child was
    created outside the parent job, or ``"in_job"`` when the OS refused the breakaway
    bit and the child was created inside the parent's job instead.

    On non-Windows platforms this is a plain ``popen(argv, **popen_kwargs)`` call
    returned as ``"breakaway"``.
    """
    popen = popen or subprocess.Popen
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        return popen(argv, **popen_kwargs), "breakaway"
    try:
        return popen(argv, creationflags=WORKER_SPAWN_FLAGS, **popen_kwargs), "breakaway"
    except OSError as exc:
        if not _breakaway_refused(exc):
            raise
        return popen(argv, creationflags=WORKER_SPAWN_FLAGS_NO_BREAKAWAY, **popen_kwargs), "in_job"


def is_in_job() -> bool:
    """True when this process is associated with a Windows job object (False elsewhere)."""
    if sys.platform != "win32":
        return False
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetCurrentProcess.restype = ctypes.c_void_p
    kernel32.IsProcessInJob.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)]
    kernel32.IsProcessInJob.restype = ctypes.c_int
    in_job = ctypes.c_int(0)
    ok = kernel32.IsProcessInJob(kernel32.GetCurrentProcess(), None, ctypes.byref(in_job))
    return bool(ok and in_job.value)
