"""Keep the worker Hermes gateway in the desktop user session, never a background logon session.

Root cause this module fixes
---------------------------
On Windows an administrator OpenSSH logon runs in session 0 with a full elevated token whose
TokenElevationType is Default (there is no UAC split token, so the elevated and the filtered
tokens are the same). ``hermes_cli.gateway_runtime_start.spawn_unmanaged_gateway`` only refused
elevated callers whose token is a *split* token (``elevation_type != Default``), so an ssh login
that ran a Hermes client while no gateway was alive auto-started a detached sessions-only gateway
in session 0. That gateway owns the profile control pipe, and every client in the signed-in
user's session 1 is then refused with ``gateway_other_session`` (the worker jobs die).

This module is the pure, stdlib-only policy used by the patched ``spawn_unmanaged_gateway``:

* refuse to spawn an unmanaged gateway from a Windows background logon session (session 0 and
  elevated, e.g. an administrator ssh login, whatever the token elevation type);
* keep the existing upstream ``client_elevated`` refusal for an elevated split token;
* safely clear a stale gateway record/lock (``gateway.pid``, ``gateway.lock``,
  ``gateway_state.json``) only when its owner is provably gone: dead pid, recycled pid
  (start-time mismatch), invalid/empty record. A live owner is never removed;
* when a live owner exists in another Windows logon session (the legacy ssh-started gateway),
  refuse a competing spawn with ``gateway_other_session`` and name the pid/session instead of
  clearing a held lock.

The live Win32 probes are imported lazily only when a caller passes no test callbacks, so the
decision logic is fully testable off Windows and without spawning anything.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

# Stable reason codes (bounded, safe to log and match).
REASON_BACKGROUND_SESSION = "windows_service_session"
REASON_CLIENT_ELEVATED = "client_elevated"
REASON_OTHER_SESSION_OWNER = "gateway_other_session"
REASON_SSH_SESSION = "ssh_session_refused"

TOKEN_ELEVATION_TYPE_DEFAULT = 1  # hermes_dir_acl.TOKEN_ELEVATION_TYPE_DEFAULT (no split token)

RECORD_NAMES = ("gateway.pid", "gateway.lock", "gateway_state.json")

BACKGROUND_SESSION_REMEDY = (
    "This Hermes client is running in a Windows background logon session (session 0, for example "
    "an administrator OpenSSH login). A gateway started here would run in session 0, and every "
    "signed-in user window and worker job would then be refused with gateway_other_session. Start "
    "Hermes from the signed-in user's desktop window, or let the Hermes_Gateway logon task start "
    "the gateway in the user session; an ssh client can still attach to that running gateway."
)

SSH_SESSION_ENV_MARKERS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
SSH_SESSION_REMEDY = (
    "Hermes does not auto-start a gateway inside an SSH login: a gateway started there belongs "
    "to the SSH logon session, and on Windows an administrator SSH logon runs in the background "
    "session 0, so every signed-in user window and worker job is then refused with "
    "gateway_other_session. Let the Hermes_Gateway logon task or a desktop Hermes window start "
    "the gateway in the user session; an SSH client can still attach to that running gateway."
)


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


def is_background_service_session(*, session_id: int | None, elevated: bool) -> bool:
    """True for a Windows background/service logon session: session 0 and elevated.

    This is the same predicate as ``gateway_runtime_attach.windows_service_session``: an
    administrator OpenSSH login or a session-0 service. It does NOT look at TokenElevationType,
    because an ssh logon's full admin token reports Default (no split token), which the old
    split-token check could not see.
    """
    return session_id == 0 and bool(elevated)


def gateway_spawn_refusal(*, platform: str = "win32", session_id: int | None = None,
                          elevated: bool = False,
                          elevation_type: int | None = TOKEN_ELEVATION_TYPE_DEFAULT,
                          ssh_session: bool = False) -> str | None:
    """Reason this client must not spawn an unmanaged gateway, or None when it may.

    SSH login first (never auto-start a gateway inside an SSH session, whatever session id the
    logon landed in), then a Windows background session (catches the admin ssh logon whose
    token type is Default), then the existing upstream split-token rule: only a split (UAC)
    token has a normal desktop twin to lock out; a Default elevated token is allowed only
    outside session 0.
    """
    if ssh_session:
        return REASON_SSH_SESSION
    if platform != "win32":
        return None
    if is_background_service_session(session_id=session_id, elevated=elevated):
        return REASON_BACKGROUND_SESSION
    if elevated and elevation_type != TOKEN_ELEVATION_TYPE_DEFAULT:
        return REASON_CLIENT_ELEVATED
    return None


def remedy_for(reason: str, *, pid: int | None = None, owner_session: int | None = None) -> str:
    """Plain remedy for a refusal reason."""
    if reason == REASON_SSH_SESSION:
        return SSH_SESSION_REMEDY
    if reason == REASON_BACKGROUND_SESSION:
        return BACKGROUND_SESSION_REMEDY
    if reason == REASON_CLIENT_ELEVATED:
        return ("Hermes is running as administrator, and a gateway it started would run as "
                "administrator too, which locks every normal Hermes window out of it. Start Hermes "
                "from a normal (non-administrator) window")
    if reason == REASON_OTHER_SESSION_OWNER:
        where = f"session {owner_session}" if owner_session is not None else "another session"
        return (f"The running gateway (PID {pid}) runs in another Windows logon session ({where}), "
                "so this signed-in user session cannot reach it. Stop that background gateway from "
                "an administrator prompt (hermes gateway stop), then let the Hermes_Gateway logon "
                "task or a desktop Hermes window start the gateway in the user session")
    return reason


def _read_record(path: Path) -> tuple[str, dict | None]:
    """('missing'|'unreadable'|'invalid'|'ok', record). A bare integer pid is a valid record."""
    try:
        raw = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "unreadable", None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return "invalid", None
    if isinstance(data, int) and not isinstance(data, bool):
        return "ok", {"pid": data}
    if not isinstance(data, dict):
        return "invalid", None
    return "ok", data


def _record_pid(record: dict | None) -> int | None:
    if not isinstance(record, dict):
        return None
    try:
        pid = int(record.get("pid"))
    except (TypeError, ValueError):
        return None
    return pid if pid > 0 else None


def record_verdict(record: dict | None, *, alive, process_start_time) -> tuple[str, int | None]:
    """('stale'|'live', pid) for one parsed record.

    Stale only when the owner is provably gone: no valid pid, the pid is not alive, or the pid
    is alive but its start time differs from the recorded one (PID recycled). When the live
    start time cannot be read the record stays 'live' (never delete what we cannot prove dead).
    """
    pid = _record_pid(record)
    if pid is None:
        return "stale", None
    if not alive(pid):
        return "stale", pid
    recorded = record.get("start_time")
    if recorded is not None:
        try:
            live = process_start_time(pid)
            if live is not None and int(recorded) != int(live):
                return "stale", pid
        except (TypeError, ValueError):
            return "stale", pid  # malformed start_time cannot identify a live owner
    return "live", pid


def clear_stale_gateway_records(home: str | Path, *, alive, process_start_time,
                                session_of=None, own_session: int | None = None) -> dict:
    """Remove only provably stale gateway identity files under *home*.

    Returns {'cleared': [file names], 'kept': [file names], 'live_owner': dict | None} where
    ``live_owner`` is {'pid', 'session', 'other_session'} for the first live record found.
    Never removes gateway.pid, gateway.lock or gateway_state.json while their owner is live.
    """
    home = Path(home)
    cleared: list[str] = []
    kept: list[str] = []
    live_owner = None
    for name in RECORD_NAMES:
        path = home / name
        status, record = _read_record(path)
        if status == "missing":
            continue
        verdict, pid = ("stale", None) if status == "invalid" else record_verdict(
            record, alive=alive, process_start_time=process_start_time)
        if verdict == "stale":
            try:
                path.unlink()
                cleared.append(name)
            except FileNotFoundError:
                pass
            except OSError:
                kept.append(name)
            continue
        kept.append(name)
        if live_owner is None and pid is not None:
            session = session_of(pid) if session_of is not None else None
            other = (session is not None and own_session is not None and session != own_session)
            live_owner = {"pid": pid, "session": session, "other_session": bool(other)}
    return {"cleared": cleared, "kept": kept, "live_owner": live_owner}


# ---- live Win32 probes (lazy imports; only used when a caller passes no test callbacks) ----

def current_facts() -> dict:
    """Best-effort (platform, session_id, elevated, elevation_type) for this process."""
    if os.name != "nt":
        return {"platform": "linux", "session_id": None, "elevated": False, "elevation_type": None}
    try:
        from hermes_platform.host import windows_session_id
        session_id = windows_session_id()
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        session_id = None
    try:
        from hermes_dir_acl import process_elevation_type, process_is_elevated
        elevated = bool(process_is_elevated())
        elevation_type = process_elevation_type()
    except (AttributeError, ImportError, OSError, TypeError, ValueError):
        elevated, elevation_type = False, None
    return {"platform": "win32", "session_id": session_id, "elevated": elevated,
            "elevation_type": elevation_type}


def _default_alive(pid: int) -> bool:
    try:
        from gateway.status import _pid_exists
        return bool(_pid_exists(pid))
    except (ImportError, OSError, TypeError, ValueError):
        return False


def _default_process_start_time(pid: int):
    try:
        from gateway.status import _get_process_start_time
        return _get_process_start_time(pid)
    except (ImportError, OSError, TypeError, ValueError):
        return None


def _default_session_of(pid: int):
    if os.name != "nt":
        return None
    try:
        from gateway.runtime_bootstrap_windows import _session_of
        return _session_of(pid)
    except (ImportError, AttributeError, OSError, TypeError, ValueError):
        return None


def assess_gateway_start(home: str | Path, *, platform: str | None = None,
                         session_id: int | None = None, elevated: bool | None = None,
                         elevation_type: int | None = None, alive=None, process_start_time=None,
                         session_of=None, own_session: int | None = None,
                         env: dict | None = None, ancestor_probe=None,
                         ssh_session: bool | None = None) -> dict:
    """Decision for spawning an unmanaged gateway for *home*.

    Clears provably stale records first, then refuses an SSH login, a background-session
    client, a split-token elevated client, or a spawn while a live owner sits in another logon
    session.

    Returns {'allowed': bool, 'reason': str | None, 'detail': str | None,
             'cleared': [names], 'kept': [names], 'live_owner': dict | None}.
    """
    live = platform is None
    if live:
        facts = current_facts()
    else:  # caller stated the platform (tests, or a probe that already ran): no live import
        facts = {"platform": platform, "session_id": None, "elevated": False, "elevation_type": None}
    platform = facts["platform"] if platform is None else platform
    session_id = facts["session_id"] if session_id is None else session_id
    elevated = facts["elevated"] if elevated is None else elevated
    elevation_type = facts["elevation_type"] if elevation_type is None else elevation_type
    own_session = session_id if own_session is None and platform == "win32" else own_session
    alive = alive or _default_alive
    process_start_time = process_start_time or _default_process_start_time
    session_of = session_of or _default_session_of
    if ssh_session is None:
        if live or env is not None or ancestor_probe is not None:
            ssh_session = in_ssh_session(env, ancestor_probe=ancestor_probe)
        else:
            ssh_session = False

    report = clear_stale_gateway_records(
        home, alive=alive, process_start_time=process_start_time,
        session_of=session_of, own_session=own_session)
    result = {"allowed": True, "reason": None, "detail": None,
              "cleared": report["cleared"], "kept": report["kept"],
              "live_owner": report["live_owner"]}

    reason = gateway_spawn_refusal(platform=platform, session_id=session_id, elevated=elevated,
                                   elevation_type=elevation_type, ssh_session=bool(ssh_session))
    if reason is None and report["live_owner"] and report["live_owner"].get("other_session"):
        reason = REASON_OTHER_SESSION_OWNER
    if reason is not None:
        owner = report["live_owner"] or {}
        result.update(allowed=False, reason=reason,
                      detail=remedy_for(reason, pid=owner.get("pid"),
                                        owner_session=owner.get("session")))
    return result
