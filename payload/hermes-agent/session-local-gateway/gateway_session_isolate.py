"""Session-local gateway fallback for Windows clients whose profile owner runs in another
logon session.

Why: a profile's gateway control channel (named pipe, gateway.lock, gateway.pid,
gateway_state.json) is keyed on the profile home path. When the owner was started in another
Windows logon session (for example a session-0 SSH login or a boot task), a job client in the
user's session is refused with ``gateway_other_session`` and the job dies.

What this module does: when that refusal is seen, it prepares a per-session mirror of the
profile home (directory junctions for directories, hardlinks for files) that shares config,
state.db and plugins with the real home but owns its own gateway control files. A gateway
started on the mirror runs in the caller's logon session, so the job always gets a gateway in
its own session and never attaches across sessions. The foreign owner is left untouched.

Stdlib only. No secrets are read or written here.
"""
from __future__ import annotations

import ctypes
import json
import os
from pathlib import Path
import shutil
import sys

# Control and lock files that must NOT be shared with the source home: a mirror must own fresh
# ones so a gateway can start in this session beside a foreign-session owner.
CONTROL_NAMES = frozenset({
    "gateway.lock",
    "gateway.pid",
    "gateway_state.json",
    "gateway-connections.json",
    "gateway-starts.log",
})
_CONTROL_PREFIXES = ("gateway.lock.", "gateway.pid.", ".session-mirror-")


def is_control_name(name: str) -> bool:
    return name in CONTROL_NAMES or name.endswith(".lock") or name.startswith(_CONTROL_PREFIXES)


def _root_home(home: Path) -> Path:
    home = Path(home)
    return home.parent.parent if home.parent.name == "profiles" else home


def session_homes_root(home: Path) -> Path:
    """Where session mirrors live, beside (never inside) the source home tree."""
    root = _root_home(home)
    return root.parent / (root.name + ".session-homes")


def mirror_home(home: Path, session_id: int) -> Path:
    """Deterministic per-session mirror of *home* (root home or a named profile home)."""
    home = Path(home)
    slot = f"session-{int(session_id)}"
    base = session_homes_root(home) / slot
    if home.parent.name == "profiles":
        return base / "profiles" / home.name
    return base / home.name


def _link_dir(src: Path, dst: Path) -> None:
    if os.name == "nt":
        try:
            import _winapi
            _winapi.CreateJunction(str(src), str(dst))
            return
        except (ImportError, AttributeError, OSError):
            pass
    try:
        os.symlink(str(src), str(dst), target_is_directory=True)
    except OSError:
        shutil.copytree(src, dst, symlinks=True, dirs_exist_ok=True)


def _link_file(src: Path, dst: Path) -> None:
    try:
        os.link(src, dst)
    except OSError:
        shutil.copy2(src, dst)


def _mirror_entries(home: Path, dst: Path) -> None:
    for entry in home.iterdir():
        if is_control_name(entry.name):
            continue
        target = dst / entry.name
        if entry.name == "profiles" and entry.is_dir() and not entry.is_symlink():
            # Each profile gets its own real directory with fresh gateway control files, so a
            # named-profile gateway can start in this session too.
            target.mkdir(parents=True, exist_ok=True)
            for prof in entry.iterdir():
                ptarget = target / prof.name
                if prof.is_dir() and not prof.is_symlink():
                    ptarget.mkdir(parents=True, exist_ok=True)
                    _mirror_entries(prof, ptarget)
                elif not (ptarget.exists() or ptarget.is_symlink()):
                    try:
                        _link_file(prof, ptarget)
                    except OSError:
                        continue
            continue
        if target.exists() or target.is_symlink():
            continue
        try:
            if entry.is_dir() and not entry.is_symlink():
                _link_dir(entry, target)
            elif entry.is_file() or entry.is_symlink():
                _link_file(entry, target)
        except OSError:
            continue  # one unreadable entry must not block the fallback


def prepare_mirror(home: Path, session_id: int) -> Path:
    """Create or refresh the per-session mirror of *home* and return its path.

    Top-level entries are linked (directories as junctions/symlinks, files as hardlinks) except
    the gateway control files and ``*.lock`` files, which each session must own itself. For a
    root home, each named profile under ``profiles/`` is mirrored the same way, so
    ``HERMES_HOME=<mirror>`` with ``-p <name>`` resolves to a session-local profile home.
    Existing links are kept; entries added to the source later are added on the next call.
    """
    home = Path(home).resolve()
    dst = mirror_home(home, session_id)
    dst.mkdir(parents=True, exist_ok=True)
    _mirror_entries(home, dst)
    return dst


def own_session_id() -> int | None:
    """The Windows logon session id of this process, or None off Windows or unreadable."""
    if os.name != "nt":
        return None
    try:
        sid = ctypes.c_ulong(0)
        if not ctypes.windll.kernel32.ProcessIdToSessionId(
                ctypes.windll.kernel32.GetCurrentProcessId(), ctypes.byref(sid)):
            return None
        return int(sid.value)
    except (AttributeError, OSError, ValueError):
        return None


def process_session_id(pid: int) -> int | None:
    """Logon session id of a live process, or None when the process is gone or unreadable."""
    if os.name != "nt" or not pid:
        return None
    try:
        k32 = ctypes.windll.kernel32
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not handle:
            return None
        try:
            sid = ctypes.c_ulong(0)
            if not k32.ProcessIdToSessionId(int(pid), ctypes.byref(sid)):
                return None
            return int(sid.value)
        finally:
            k32.CloseHandle(handle)
    except (AttributeError, OSError, ValueError):
        return None


def owner_pid(home: Path) -> int | None:
    """The pid recorded in *home*/gateway.pid, when it is a positive int."""
    try:
        data = json.loads((Path(home) / "gateway.pid").read_text(encoding="utf-8"))
        pid = int(data.get("pid")) if isinstance(data, dict) else 0
        return pid if pid > 0 else None
    except (OSError, ValueError, TypeError):
        return None


def owner_in_other_session(home: Path, *, own_session: int | None = None,
                           session_of=process_session_id, pid_of=owner_pid) -> bool:
    """True when *home* has a live gateway recorded whose logon session differs from ours."""
    own = own_session_id() if own_session is None else own_session
    if own is None:
        return False
    pid = pid_of(Path(home))
    if not pid:
        return False
    owner = session_of(pid)
    return owner is not None and owner != own


def is_other_session_refusal(receipt) -> bool:
    """True for the cross-session attach refusal from discovery/ensure."""
    return (getattr(receipt, "state", None) == "inaccessible"
            and getattr(receipt, "reason_code", None) == "gateway_other_session")


def ensure_with_session_fallback(home: Path, ensure, *, attachable=None,
                                 session_id: int | None = None):
    """Run ``ensure(home)``; on a gateway_other_session refusal retry on this session's mirror.

    ``ensure`` takes a home path and returns a discovery/ensure receipt. Returns
    ``(receipt, effective_home)``: the mirror home when the fallback was used and attachable,
    otherwise the original home and its receipt.
    """
    home = Path(home)
    receipt = ensure(home)
    if attachable is None:
        from hermes_cli.gateway_runtime import attachable as _attachable
        attachable = _attachable
    if not is_other_session_refusal(receipt):
        return receipt, home
    sid = own_session_id() if session_id is None else session_id
    if sid is None:
        return receipt, home
    try:
        mirror = prepare_mirror(home, sid)
    except OSError:
        return receipt, home
    # A daemon started on the mirror must be an unmanaged session-local one, not the machine's
    # registered gateway service (which pins the original home).
    prev = os.environ.get("HERMES_SESSION_GATEWAY_MIRROR")
    os.environ["HERMES_SESSION_GATEWAY_MIRROR"] = "1"
    try:
        retried = ensure(mirror)
    finally:
        if prev is None:
            os.environ.pop("HERMES_SESSION_GATEWAY_MIRROR", None)
        else:
            os.environ["HERMES_SESSION_GATEWAY_MIRROR"] = prev
    if attachable(retried):
        return retried, mirror
    return receipt, home
