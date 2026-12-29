"""Self-heal the gateway runtime status file (``gateway_state.json``).

Root cause this module fixes
----------------------------
The worker CLI on NUC 2 / NUC 3 hung for the whole startup deadline (about 60 s, reported as
"returns nothing in 100 s") after ``gateway_state.json`` was deleted or truncated while the
gateway itself was still alive.  The live gateway answers ``identify`` over its control pipe,
but ``gateway/control_socket.py::_build_identify_payload`` read ``served_profiles`` from
``gateway_state.json`` on disk only.  With the file missing or corrupt the identify answer
carried no ``served_profiles``; client discovery then could not match the named profile, fell
back to the held ``gateway.lock`` state ``starting`` and waited out its deadline instead of
attaching.  The gateway only rewrote the file on its next 60 s housekeeping heartbeat (and a
fresh boot wrote it only once startup reached the "starting" status write).

This module is the pure, stdlib-only policy the patched gateway uses:

* classify ``gateway_state.json`` as ``ok``, ``missing`` or ``corrupt`` (empty, non-UTF-8,
  invalid JSON, not an object, missing or ill-typed required fields);
* at gateway startup, rebuild a fresh ``starting`` record atomically when the file is missing
  or corrupt, so no reader ever starts from a broken state;
* while a proven-live gateway is running, recover the snapshot from its in-memory runtime
  status (the same record the heartbeat writes) when the file is missing or corrupt, and never
  fabricate a record when the owner cannot be proven live (dead pid, pid recycled, home
  mismatch, invalid snapshot);
* give the control-socket ``identify`` answer its ``served_profiles`` from the healed snapshot
  so an attaching CLI answers immediately instead of waiting out the deadline.

Nothing here imports the rest of Hermes: callers pass the process facts and the liveness
probe, which keeps the module testable with the standard library only.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Callable, Optional

STATE_FILENAME = "gateway_state.json"
REQUIRED_KEYS = ("pid", "gateway_state", "hermes_home", "updated_at")


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _status_module_state_path() -> Optional[Path]:
    """The runtime status path the gateway's own status module reads and writes.

    ``gateway.status._get_runtime_status_path()`` is the single source of truth for the file
    the heartbeat writes and readers read.  Returns None when that module is not importable
    (standalone unit tests) or its helper fails.
    """
    try:
        from gateway.status import _get_runtime_status_path  # type: ignore
    except Exception:
        return None
    try:
        path = _get_runtime_status_path()
    except Exception:
        return None
    if not path:
        return None
    return Path(path)


def state_path(home: str | os.PathLike) -> Path:
    """Path of the gateway runtime status file for *home*.

    Derived from ``gateway.status._get_runtime_status_path()`` when the status module is
    importable and its path belongs to *home*, so the heal can never write a different file
    than readers and the heartbeat use.  Falls back to ``<home>/gateway_state.json`` when
    there is no status module (standalone use and unit tests) or the helper names another
    home.
    """
    default = Path(home) / STATE_FILENAME
    resolved = _status_module_state_path()
    if resolved is not None and _same_home(resolved.parent, home):
        return resolved
    return default


def _valid_timestamp(value: Any) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return False
    return True


def validate_record(payload: Any) -> bool:
    """True when *payload* is a usable gateway runtime status record."""
    if not isinstance(payload, dict):
        return False
    pid = payload.get("pid")
    if type(pid) is not int or pid <= 0:
        return False
    state = payload.get("gateway_state")
    if not isinstance(state, str) or not state.strip():
        return False
    home = payload.get("hermes_home")
    if not isinstance(home, str) or not home.strip():
        return False
    if not _valid_timestamp(payload.get("updated_at")):
        return False
    return True


def classify_state(path: str | os.PathLike) -> tuple[str, Optional[dict[str, Any]]]:
    """Classify a runtime status file: ``ok``, ``missing`` or ``corrupt``.

    ``missing``: the file does not exist.  ``corrupt``: empty, unreadable, non-UTF-8, invalid
    JSON, not a JSON object, or failing :func:`validate_record` (a truncated or clobbered
    file).  Returns ``(kind, payload)``; payload is None unless kind is ``ok``.
    """
    path = Path(path)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return "missing", None
    except OSError:
        return "corrupt", None
    if not raw.strip():
        return "corrupt", None
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return "corrupt", None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        return "corrupt", None
    if not validate_record(payload):
        return "corrupt", None
    return "ok", payload


def atomic_write_json(path: str | os.PathLike, payload: dict[str, Any]) -> None:
    """Write *payload* to *path* through a same-directory temp file and ``os.replace``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def build_starting_record(
    *, pid: int, start_time: Any, hermes_home: str | os.PathLike, argv: Any,
    now_iso: Optional[str] = None, code_sha: Optional[str] = None,
    code_version: Optional[str] = None,
) -> dict[str, Any]:
    """A fresh, valid runtime status record for a gateway that is booting."""
    record: dict[str, Any] = {
        "pid": int(pid), "kind": "hermes-gateway", "argv": list(argv or []),
        "start_time": start_time, "hermes_home": str(hermes_home),
        "gateway_state": "starting", "exit_reason": None, "restart_requested": False,
        "active_agents": 0, "platforms": {}, "session_store": {"status": "unknown"},
        "updated_at": now_iso or _utc_now_iso(),
    }
    if isinstance(code_sha, str) and code_sha:
        record["code_sha"] = code_sha
    if isinstance(code_version, str) and code_version:
        record["code_version"] = code_version
    return record


def ensure_startup_state(
    home: str | os.PathLike, *, pid: int, start_time: Any, hermes_home: str | os.PathLike,
    argv: Any, now_iso: Optional[str] = None, write_fn: Optional[Callable] = None,
) -> dict[str, Any]:
    """Startup self-heal: replace a missing or corrupt state file with a fresh record.

    A valid existing file is left untouched.  Returns a result dict with ``healed`` (bool),
    ``kind`` (what was found), ``path`` and, when healed, ``record``.
    """
    path = state_path(home)
    kind, _ = classify_state(path)
    if kind == "ok":
        return {"healed": False, "kind": kind, "path": str(path)}
    record = build_starting_record(
        pid=pid, start_time=start_time, hermes_home=hermes_home, argv=argv, now_iso=now_iso)
    (write_fn or atomic_write_json)(path, record)
    return {"healed": True, "kind": kind, "path": str(path), "record": record}


def _same_home(left: Any, right: Any) -> bool:
    try:
        left_n = os.path.normcase(os.path.normpath(str(Path(str(left)).expanduser().resolve(strict=False))))
        right_n = os.path.normcase(os.path.normpath(str(Path(str(right)).expanduser().resolve(strict=False))))
    except (OSError, ValueError):
        return False
    return left_n == right_n


def recover_from_live_owner(
    home: str | os.PathLike, *, snapshot: Any, live_pid_check: Callable[[dict], Any],
    now_iso: Optional[str] = None, write_fn: Optional[Callable] = None,
) -> dict[str, Any]:
    """Rewrite a missing/corrupt state file from a proven-live owner's in-memory snapshot.

    *snapshot* is the live process's own runtime record.  *live_pid_check(snapshot)* returns
    the live owner's pid when the snapshot's pid is alive and its recorded start time matches
    (``None`` otherwise).  The file is written only when the snapshot is valid, its recorded
    home matches *home*, and the check proves that same pid is live.  Never fabricates a
    record: an unproven owner returns ``healed: False`` and leaves the file as it was.
    The snapshot's ``updated_at`` is preserved unchanged so a stale snapshot still reads
    stale to liveness readers; the heal time goes in ``healed_at``.
    """
    path = state_path(home)
    kind, _ = classify_state(path)
    if kind == "ok":
        return {"healed": False, "kind": kind, "reason": "state_ok", "path": str(path)}
    if not validate_record(snapshot):
        return {"healed": False, "kind": kind, "reason": "invalid_snapshot", "path": str(path)}
    if not _same_home(snapshot.get("hermes_home"), home):
        return {"healed": False, "kind": kind, "reason": "home_mismatch", "path": str(path)}
    try:
        live_pid = live_pid_check(snapshot)
    except Exception:
        live_pid = None
    if live_pid is None or live_pid != snapshot.get("pid"):
        return {"healed": False, "kind": kind, "reason": "owner_not_live", "path": str(path)}
    # Keep the snapshot's original ``updated_at``: it is the writer's freshness stamp, and
    # liveness readers treat a stamp older than 2x the 60 s tick as a dead or wedged writer.
    # Re-stamping it here would make a wedged gateway's stale snapshot look freshly healthy.
    # The heal itself is recorded separately in ``healed_at``.
    record = dict(snapshot)
    record["healed_at"] = now_iso or _utc_now_iso()
    record["self_healed_from"] = kind
    try:
        (write_fn or atomic_write_json)(path, record)
    except Exception as exc:
        # The write can fail (locked file on Windows, permissions, full disk). The caller can
        # still answer identify from the proven-live snapshot, so return the record with the
        # failure reason instead of raising.
        return {"healed": False, "kind": kind, "reason": "write_failed", "error": str(exc),
                "path": str(path), "record": record}
    return {"healed": True, "kind": kind, "reason": "recovered_from_live_owner",
            "path": str(path), "record": record}


def served_profiles_for_identify(
    home: str | os.PathLike, *, snapshot: Any, live_pid_check: Callable[[dict], Any],
    now_iso: Optional[str] = None, write_fn: Optional[Callable] = None,
) -> Optional[list]:
    """The ``served_profiles`` an identify answer should carry for *home*.

    Valid state file first.  When it is missing or corrupt, or its ``served_profiles`` is not
    a non-empty list (missing key or an empty ``[]`` written before the runner stamps the
    served set), recover from the live owner's *snapshot* and answer from that snapshot.
    Returns None when neither source proves a usable served set.
    """
    kind, payload = classify_state(state_path(home))
    if kind == "ok" and isinstance(payload, dict):
        served = payload.get("served_profiles")
        if isinstance(served, list) and served:
            return served
    healed = recover_from_live_owner(
        home, snapshot=snapshot, live_pid_check=live_pid_check, now_iso=now_iso, write_fn=write_fn)
    if healed.get("healed") or healed.get("reason") == "write_failed":
        served = (healed.get("record") or {}).get("served_profiles")
        if isinstance(served, list) and served:
            return served
    if kind == "ok" and isinstance(payload, dict) and validate_record(snapshot) \
            and _same_home(snapshot.get("hermes_home"), home):
        # Valid file whose served set is missing or empty (written before the runner stamps
        # it): fill the field from the proven-live owner's snapshot instead of answering an
        # incomplete identify.
        try:
            live_pid = live_pid_check(snapshot)
        except Exception:
            live_pid = None
        served = snapshot.get("served_profiles")
        if live_pid is not None and live_pid == snapshot.get("pid") \
                and payload.get("pid") == snapshot.get("pid") \
                and isinstance(served, list) and served:
            record = dict(payload)
            record["served_profiles"] = served
            # Preserve the disk record's original ``updated_at`` (freshness stamp); mark the
            # backfill with its own ``healed_at`` so liveness readers still see a stale writer.
            record["healed_at"] = now_iso or _utc_now_iso()
            try:
                (write_fn or atomic_write_json)(state_path(home), record)
            except Exception:
                pass  # still answer from the proven-live snapshot
            return served
    return None


__all__ = [
    "STATE_FILENAME", "REQUIRED_KEYS", "state_path", "validate_record", "classify_state",
    "atomic_write_json", "build_starting_record", "ensure_startup_state",
    "recover_from_live_owner", "served_profiles_for_identify",
]