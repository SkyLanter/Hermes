"""Minimal stub of hermes-agent gateway/status.py used by CI patch-integration tests.

Only the surface the gateway-state-selfheal patch and its integration probe touch is
modelled here. The real file lives in the deployed hermes-agent tree.
"""

from __future__ import annotations

import copy
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any, Optional

_runtime_status_state_lock = threading.Lock()
_runtime_status_state: Optional[dict[str, Any]] = None


def _get_process_hermes_home() -> Path:
    override = os.environ.get("HERMES_HOME")
    if override:
        return Path(override)
    return Path.home() / ".hermes"


def _get_runtime_status_path() -> Path:
    return _get_process_hermes_home() / "gateway_state.json"


def _read_json_file(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def read_runtime_status(path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    return _read_json_file(path or _get_runtime_status_path())


# Max age of a ``gateway_state.json`` snapshot before its liveness claim is suspect: an older record
# outlived an ungracefully-killed writer (taskkill /F, OOM, power loss) — or, with the PID alive, the
# housekeeping thread that re-stamps ``updated_at`` every tick has wedged (#113372). 2x the 60 s
# housekeeping interval.
_RUNTIME_STATUS_STALE_TTL_S = 120


def _build_pid_record() -> dict[str, Any]:
    return {
        "pid": os.getpid(),
        "hermes_home": str(_get_process_hermes_home()),
        "start_time": None,
        "argv": list(sys.argv),
    }


def _pid_exists(pid: int) -> bool:
    """Cross-platform liveness check that never kills the target.

    On Windows ``os.kill(pid, 0)`` calls TerminateProcess (Python docs), so use
    ``OpenProcess`` plus ``GetExitCodeProcess`` there, and ``os.kill(pid, 0)`` only on POSIX.
    """
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        try:
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        except (OverflowError, ValueError, OSError):
            return False
        if not handle:
            # Access denied (error 5) still means the PID exists.
            return ctypes.get_last_error() == 5
        try:
            exit_code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return False
            return exit_code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError, ValueError):
        return False
    return True


def _live_pid_from_record(record: Any) -> Optional[int]:
    pid = record.get("pid") if isinstance(record, dict) else None
    if type(pid) is not int or pid <= 0:
        return None
    return pid if _pid_exists(pid) else None


def write_runtime_status(record: dict[str, Any]) -> str:
    path = _get_runtime_status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return str(path)
