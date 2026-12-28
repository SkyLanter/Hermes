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
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_runtime_status(path: Optional[Path] = None) -> Optional[dict[str, Any]]:
    return _read_json_file(path or _get_runtime_status_path())


# Max age of a ``gateway_state.json`` snapshot before its liveness claim is suspect: an older record
# outlived an ungracefully-killed writer (taskkill /F, OOM, power loss) — or, with the PID alive, the
# housekeeping thread that re-stamps ``updated_at`` every tick has wedged (#113372). 2x the 60 s


def _build_pid_record() -> dict[str, Any]:
    return {
        "pid": os.getpid(),
        "hermes_home": str(_get_process_hermes_home()),
        "start_time": None,
        "argv": list(sys.argv),
    }


def _live_pid_from_record(record: Any) -> Optional[int]:
    pid = record.get("pid") if isinstance(record, dict) else None
    if type(pid) is not int or pid <= 0:
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return None
    except PermissionError:
        return pid
    except OSError:
        return None
    return pid


def write_runtime_status(record: dict[str, Any]) -> str:
    path = _get_runtime_status_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding="utf-8")
    return str(path)
