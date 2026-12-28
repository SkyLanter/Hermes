"""Shared process-tree cleanup for device-router jobs (worker.py + dispatcher.py).

Why this exists: a job's Hermes process starts python children (and grandchildren). The worker
only polled the parent, so when the parent exited (success, failure, timeout, cancel or crash)
its descendants stayed alive forever and piled up on NUC2/NUC3 until RAM was exhausted.

Primary mechanism on Windows: every job process is started suspended, assigned to its own Job
Object with JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE, then resumed. Terminating the job (or the worker
process dying and closing the handle) kills the WHOLE tree, including children whose parent has
already exited - plain `taskkill /T` on a dead pid cannot do that (rc 128).

Fallback when a Job Object is unavailable or on POSIX: taskkill /T /F on the pid while it is
alive, plus a PowerShell sweep that kills any process whose command line contains the exact job
folder path (the children run with the job folder in their argv/cwd).

API used by worker.py and dispatcher.py:
  prepare_flags(base)                      creation flags to pass to subprocess.Popen
  attach(popen, job_dir)                  -> ProcessTree (Job Object + resume, or fallback)
  ProcessTree.terminate()                 -> dict result
  sweep_job_dir(job_dir, exclude_pids)    -> list of killed pids (safety sweep)
  cleanup_job_tree(pid, tree, job_dir)    -> dict result (job end / dispatcher DONE path)
  remote_cleanup_command(pid, job_dir)    -> one command string for SSH to another Windows host
"""
import ctypes
import os
import subprocess
import sys

IS_WIN = os.name == "nt"
# Private reference: tests patch the shared subprocess.Popen with a fake to stub job launches; the cleanup
# helper must still call the real OS binaries (taskkill / powershell) and never route through that fake.
_REAL_POPEN = subprocess.Popen


def _run_real(argv, timeout=15, text=False):
    """Run a real OS command through the private Popen reference. Returns (rc, stdout, stderr)."""
    proc = _REAL_POPEN(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                       creationflags=CREATE_NO_WINDOW, text=text)
    try:
        out, err = proc.communicate(timeout=timeout)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
        return -1, "", "timeout"
    return proc.returncode, out or "", err or ""
CREATE_SUSPENDED = 0x00000004
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
STILL_ACTIVE = 259

if IS_WIN:
    from ctypes import wintypes

    _k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ntdll = ctypes.WinDLL("ntdll")

    class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("ReadOperationCount", ctypes.c_uint64),
            ("WriteOperationCount", ctypes.c_uint64),
            ("OtherOperationCount", ctypes.c_uint64),
            ("ReadTransferCount", ctypes.c_uint64),
            ("WriteTransferCount", ctypes.c_uint64),
            ("OtherTransferCount", ctypes.c_uint64),
        ]

    class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", _IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    _k32.CreateJobObjectW.restype = wintypes.HANDLE
    _k32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    _k32.SetInformationJobObject.restype = wintypes.BOOL
    _k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
    _k32.AssignProcessToJobObject.restype = wintypes.BOOL
    _k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    _k32.TerminateJobObject.restype = wintypes.BOOL
    _k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    _k32.CloseHandle.restype = wintypes.BOOL
    _k32.CloseHandle.argtypes = [wintypes.HANDLE]
    _k32.OpenProcess.restype = wintypes.HANDLE
    _k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    _k32.GetExitCodeProcess.restype = wintypes.BOOL
    _k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    _ntdll.NtResumeProcess.restype = ctypes.c_long
    _ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]


def _default_log(msg):
    sys.stderr.write(str(msg) + "\n")


def pid_alive(pid):
    """True only while the pid exists and is still active."""
    try:
        pid = int(pid or 0)
    except Exception:
        return False
    if pid <= 0:
        return False
    if not IS_WIN:
        try:
            os.kill(pid, 0)
            return True
        except Exception:
            return False
    h = _k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = wintypes.DWORD()
    ok = _k32.GetExitCodeProcess(h, ctypes.byref(code))
    _k32.CloseHandle(h)
    return bool(ok) and code.value == STILL_ACTIVE


def _create_job():
    if not IS_WIN:
        return None
    job = _k32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = _k32.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                                      ctypes.byref(info), ctypes.sizeof(info))
    if not ok:
        _k32.CloseHandle(job)
        return None
    return job


def prepare_flags(base_flags):
    """Add CREATE_SUSPENDED on Windows so the job can be assigned before it spawns children."""
    if IS_WIN:
        return int(base_flags) | CREATE_SUSPENDED
    return int(base_flags)


def attach(popen, job_dir=None, log=None):
    """Attach an already-started (suspended) Popen to a new Job Object and resume it.

    Returns a ProcessTree. A fake Popen in tests (no ._handle) gets a fallback ProcessTree
    without touching the OS.
    """
    log = log or _default_log
    pid = int(getattr(popen, "pid", 0) or 0)
    handle = getattr(popen, "_handle", None) if IS_WIN else None
    if not handle or not pid:
        # POSIX or a test double: fall back to pid-based cleanup.
        return ProcessTree(pid, None, str(job_dir or ""))
    job = None
    try:
        job = _create_job()
        if not job:
            raise OSError("CreateJobObjectW/SetInformationJobObject failed (%d)"
                          % ctypes.get_last_error())
        if not _k32.AssignProcessToJobObject(job, int(handle)):
            raise OSError("AssignProcessToJobObject failed (%d)" % ctypes.get_last_error())
        rc = _ntdll.NtResumeProcess(int(handle))
        if rc != 0:
            _k32.TerminateJobObject(job, 1)
            _k32.CloseHandle(job)
            log("TREE fallback: NtResumeProcess failed rc=%s for pid=%d" % (rc, pid))
            return ProcessTree(pid, None, str(job_dir or ""), already_resumed=False)
        return ProcessTree(pid, job, str(job_dir or ""))
    except Exception as e:
        if job:
            try:
                _k32.CloseHandle(job)
            except Exception:
                pass
        # the process is still suspended (assign failed): resume it so the job can run
        try:
            _ntdll.NtResumeProcess(int(handle))
        except Exception:
            pass
        log("TREE fallback: Job Object unavailable for pid=%d: %r" % (pid, e))
        return ProcessTree(pid, None, str(job_dir or ""))


def _taskkill_tree(pid, timeout=15):
    """taskkill /T /F on a Windows pid (local). Returns rc, or None when it could not run."""
    if not IS_WIN or not pid:
        return None
    try:
        rc, _out, _err = _run_real(["taskkill", "/T", "/F", "/PID", str(int(pid))], timeout=timeout)
        return rc
    except Exception:
        return None


def _ps_quote(s):
    return "'" + str(s).replace("'", "''") + "'"


def _sweep_script(job_dir, exclude_pids):
    pattern = "*" + str(job_dir).rstrip("\\/") + "*"
    excl = sorted({int(x) for x in exclude_pids if x})
    excl_ps = ",".join(str(x) for x in excl)
    return (
        "$ErrorActionPreference='SilentlyContinue';"
        "$me=$PID;"
        "$ex=@(" + excl_ps + ");"
        "$ids=@();"
        "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -and "
        "$_.CommandLine -like " + _ps_quote(pattern) + " -and "
        "$ex -notcontains $_.ProcessId -and $_.ProcessId -ne $me } | "
        "ForEach-Object { $ids += [int]$_.ProcessId };"
        "foreach ($i in $ids) { & taskkill.exe /F /PID $i *> $null };"
        "$ids -join ','"
    )


def sweep_job_dir(job_dir, exclude_pids=(), timeout=30):
    """Kill leftover processes whose command line contains the exact job folder path.

    Safety sweep run at job start (and as the fallback at job end). Never touches the calling
    process, its own PowerShell query, or excluded pids. Returns the list of killed pids.
    """
    if not IS_WIN or not job_dir:
        return []
    job_dir = str(job_dir)
    if not os.path.isdir(job_dir):
        return []
    excl = set(int(x) for x in exclude_pids if x)
    excl.add(os.getpid())
    script = _sweep_script(job_dir, excl)
    try:
        rc, out, err = _run_real(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                 timeout=timeout, text=True)
        raw = (out or "").strip().splitlines()[-1] if (out or "").strip() else ""
        return [int(x) for x in raw.split(",") if x.strip().isdigit()]
    except Exception:
        return []


class ProcessTree:
    """Handle for one job's process tree: Job Object when available, pid + sweep otherwise."""

    def __init__(self, pid, job=None, job_dir="", already_resumed=None):
        self.pid = int(pid or 0)
        self.job = job
        self.job_dir = str(job_dir or "")
        self.terminated = False

    @property
    def has_job_object(self):
        return bool(self.job)

    def terminate(self, exit_code=1, log=None):
        """Kill the whole tree. Safe to call more than once."""
        log = log or _default_log
        res = {"pid": self.pid, "job_object": bool(self.job), "taskkill_rc": None, "swept": []}
        if self.terminated:
            return res
        self.terminated = True
        if self.job and IS_WIN:
            try:
                _k32.TerminateJobObject(self.job, int(exit_code))
            except Exception as e:
                log("TREE terminate job error pid=%d: %r" % (self.pid, e))
            try:
                _k32.CloseHandle(self.job)  # KILL_ON_JOB_CLOSE finishes any straggler
            except Exception:
                pass
            self.job = None
            return res
        if IS_WIN:
            if self.pid:
                res["taskkill_rc"] = _taskkill_tree(self.pid)
            if self.job_dir:
                res["swept"] = sweep_job_dir(self.job_dir, exclude_pids=(self.pid,))
        return res


def cleanup_job_tree(pid, tree=None, job_dir=None, log=None):
    """Kill a finished job's process tree (success, failure, timeout, cancel or crash path)."""
    log = log or _default_log
    try:
        pid = int(pid or 0)
    except Exception:
        pid = 0
    if tree is None:
        tree = ProcessTree(pid, None, str(job_dir or ""))
    elif job_dir and not tree.job_dir:
        tree.job_dir = str(job_dir)
    res = tree.terminate(log=log)
    res["pid"] = pid or res.get("pid")
    return res


def remote_cleanup_command(pid, job_dir=None):
    """One command string for SSH to a Windows worker: taskkill /T /F then PowerShell sweep."""
    try:
        pid = int(pid or 0)
    except Exception:
        pid = 0
    parts = []
    if pid > 0:
        parts.append("taskkill /T /F /PID %d >NUL 2>&1" % pid)
    if job_dir and IS_WIN:
        import base64
        script = _sweep_script(job_dir, [pid])
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        parts.append("powershell.exe -NoProfile -NonInteractive -EncodedCommand " + enc)
    return " & ".join(parts) if parts else "rem nothing to clean"
