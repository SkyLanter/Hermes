"""Refuse Hermes gateway auto-start from an SSH login or Windows session 0.

Root cause this guard fixes
---------------------------
hermes_cli.gateway_runtime_start.spawn_unmanaged_gateway() only refused elevated callers
whose token is a UAC split token. On Windows an OpenSSH login of an administrator runs in
session 0 (the non-interactive background logon session) with a full elevated token whose
TokenElevationType is Default, so the check missed it. A Hermes client run over ssh while
no gateway was alive then auto-started a detached gateway in session 0
(gateway run --quiet --idle-exit --sessions-only). That gateway owns the profile control
pipe; every client in the signed-in desktop session 1 (the device-router worker jobs) is
refused with gateway_other_session and the jobs die.

Policy (pure, stdlib only, Windows probes are lazy):
  * ssh_session_refused       -> caller is inside an SSH login (env markers or sshd ancestor)
  * background_session_refused -> caller runs in Windows session 0 (services/background)
  * otherwise allowed (None)  -> existing split-token client_elevated check still runs
"""

from __future__ import annotations

import os
import sys

REASON_SSH_SESSION = "ssh_session_refused"
REASON_BACKGROUND_SESSION = "background_session_refused"

SSH_SESSION_ENV_MARKERS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")

SSH_SESSION_REMEDY = (
    "Hermes does not auto-start a gateway inside an SSH login: on Windows a gateway started "
    "there belongs to the background SSH logon session (session 0), and every signed-in user "
    "window and worker job is then refused with gateway_other_session. Let the Hermes_Gateway "
    "logon task or a desktop Hermes window start the gateway in the user session; an SSH "
    "client can still attach to that running gateway.")

BACKGROUND_SESSION_REMEDY = (
    "Hermes does not auto-start a gateway in Windows session 0 (the non-interactive services "
    "or SSH logon session): a gateway started there locks every desktop window and worker job "
    "out with gateway_other_session. Start the gateway from the signed-in desktop session "
    "(Hermes_Gateway logon task) or attach to the gateway already running there.")

_UNSET = object()


def ssh_session_markers(env: dict | None = None) -> tuple[str, ...]:
    """Names of the SSH session environment markers present in *env* (default: os.environ)."""
    values = os.environ if env is None else env
    return tuple(name for name in SSH_SESSION_ENV_MARKERS if values.get(name))


def _windows_ancestor_names(limit: int = 8) -> tuple[str, ...]:
    """Executable names of this process's ancestors on Windows, nearest first (best effort)."""
    if sys.platform != "win32":
        return ()
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD), ("th32DefaultHeapID", ctypes.c_void_p),
                ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD), ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD), ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)
        if not snapshot or snapshot == wintypes.HANDLE(-1).value:
            return ()
        parents: dict[int, tuple[int, str]] = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not kernel32.Process32FirstW(snapshot, ctypes.byref(entry)):
                return ()
            while True:
                parents[int(entry.th32ProcessID)] = (int(entry.th32ParentProcessID), str(entry.szExeFile))
                if not kernel32.Process32NextW(snapshot, ctypes.byref(entry)):
                    break
        finally:
            kernel32.CloseHandle(snapshot)
        names: list[str] = []
        pid = os.getpid()
        seen = {pid}
        while len(names) < limit:
            info = parents.get(pid)
            if not info:
                break
            ppid = info[0]
            ancestor = parents.get(ppid)
            if not ppid or ppid in seen or not ancestor:
                break
            names.append(ancestor[1])
            seen.add(ppid)
            pid = ppid
        return tuple(names)
    except Exception:
        return ()


def in_ssh_session(env: dict | None = None, *, ancestor_probe=None) -> bool:
    """True when this process runs under an SSH login (session env markers or sshd ancestor)."""
    if ssh_session_markers(env):
        return True
    probe = _windows_ancestor_names if ancestor_probe is None else ancestor_probe
    try:
        ancestors = probe() or ()
    except Exception:
        ancestors = ()
    return any(str(name).strip().lower() in ("sshd", "sshd.exe", "sshd-session", "sshd-session.exe")
               for name in ancestors)


def windows_session_id(pid: int | None = None) -> int | None:
    """Windows session id of *pid* (default this process), or None when it cannot be read."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        fn = kernel32.ProcessIdToSessionId
        fn.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        fn.restype = wintypes.BOOL
        sid = wintypes.DWORD()
        if fn(os.getpid() if pid is None else int(pid), ctypes.byref(sid)):
            return int(sid.value)
    except Exception:
        pass
    return None


def assess_gateway_start(*, env: dict | None = None, platform: str | None = None,
                         session_id=_UNSET, ancestor_probe=None) -> tuple[str | None, str | None]:
    """Return (reason, detail) refusing an unmanaged gateway spawn, or (None, None) to allow.

    The refusal applies on Windows only: SSH is the normal way to run a headless host on
    Linux and macOS, where a detached daemon outlives the login session; the bug is the
    Windows session-0 control-pipe boundary.
    """
    plat = sys.platform if platform is None else platform
    if plat != "win32":
        return None, None
    if in_ssh_session(env, ancestor_probe=ancestor_probe):
        return REASON_SSH_SESSION, SSH_SESSION_REMEDY
    sid = windows_session_id() if session_id is _UNSET else session_id
    if sid == 0:
        return REASON_BACKGROUND_SESSION, BACKGROUND_SESSION_REMEDY
    return None, None
