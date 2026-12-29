"""Automatic failure recovery helpers shared by the orchestrator and device-router.

This module holds the two pieces of recovery logic that are pure host-side:
- bounded retry and terminal failure record formatting (used by both the dispatcher
  launch/attempt recovery and the orchestrator piece/plan recovery);
- stale lock and claim cleanup (a claim or pid lock whose holder process is dead is
  cleared so a crashed run can never block the next tick).

Every helper is stdlib-only and never raises out of a recovery pass.
"""
import json
import os
import time
from pathlib import Path

CLAIM_STALE_S = 1800          # old claim with no readable holder is stale after this
MAX_ATTEMPTS_DEFAULT = 2      # crash/timeout attempts before a terminal failure
MAX_LAUNCH_RETRIES_DEFAULT = 3


def pid_alive(pid) -> bool:
    """True when pid exists and is running. Never signals the process. Unknown counts as alive."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                if ctypes.get_last_error() == 87:  # ERROR_INVALID_PARAMETER: gone
                    return False
                return True  # access denied means an unknown live holder
            try:
                code = wintypes.DWORD()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                return bool(ok) and code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return True
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def _holder_pid(path: Path):
    """Read a holder pid from a claim file (``pid timestamp``) or a JSON lock file."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not text:
        return None
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except Exception:
            return None
        try:
            return int(data.get("pid")) if data.get("pid") is not None else None
        except (TypeError, ValueError):
            return None
    try:
        return int(text.split()[0])
    except (ValueError, IndexError):
        return None


def is_stale_lock(path: Path, now=None, claim_stale_s=None, pid_alive_fn=None) -> bool:
    """True when a claim/pid lock file is left over from a dead holder or an old unknown claim."""
    p = Path(path)
    now = time.time() if now is None else float(now)
    claim_stale_s = CLAIM_STALE_S if claim_stale_s is None else float(claim_stale_s)
    alive = pid_alive if pid_alive_fn is None else pid_alive_fn
    try:
        age = now - p.stat().st_mtime
    except OSError:
        return False
    pid = _holder_pid(p)
    if pid is not None:
        if alive(pid):
            # A live holder keeps its lock. A claim past the stale window is still reclaimable
            # by the per-file claim path, but the cleanup pass never steals a live lock.
            return False
        return True
    # No readable pid (empty lock file, masked content): only old claim files are stale.
    if p.name.endswith(".claim"):
        return age > claim_stale_s
    return False


def clear_stale_locks(root, now=None, log=None, pid_alive_fn=None, claim_stale_s=None):
    """Remove stale ``*.claim`` / ``*.lock`` / ``*.pid`` files under root and root/inbox.

    Never touches a file whose pid is alive or that has no readable pid (an OS byte lock
    file for example). Returns the list of cleared paths. Never raises.
    """
    cleared = []
    base = Path(root)
    dirs = [base, base / "inbox"]
    for d in dirs:
        try:
            files = sorted(d.iterdir()) if d.is_dir() else []
        except OSError:
            continue
        for p in files:
            try:
                if not p.is_file():
                    continue
                if not (p.name.endswith(".claim") or p.name.endswith(".lock") or p.name.endswith(".pid")):
                    continue
                if not is_stale_lock(p, now=now, claim_stale_s=claim_stale_s, pid_alive_fn=pid_alive_fn):
                    continue
                p.unlink()
                cleared.append(p)
                if log:
                    try:
                        log(f"RECOVERY cleared stale lock {p.name} (holder pid dead or claim expired)")
                    except Exception:
                        pass
            except OSError:
                continue
    return cleared


def terminal_failure(kind, reason, attempts=0, device=None, last_error=None, at=None):
    """One plain record for a terminal failure, written into the job/plan JSON on final stop."""
    rec = {"kind": str(kind or "failure"), "reason": str(reason or "no reason given"),
           "attempts": int(attempts or 0), "at": time.time() if at is None else float(at)}
    if device:
        rec["device"] = str(device)
    if last_error:
        rec["last_error"] = str(last_error)[:300]
    return rec


def can_retry(attempts, max_attempts) -> bool:
    """Bounded retry policy: retry only while attempts is below the cap."""
    try:
        return int(attempts or 0) < int(max_attempts)
    except (TypeError, ValueError):
        return False
