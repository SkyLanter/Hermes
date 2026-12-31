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

One mirrored root is built per session (``<root>.session-homes/session-<id>/<root name>``) and
named profiles resolve beneath it (``.../<root name>/profiles/<name>``), so a direct profile
fallback and a root mirror name the same home. SQLite databases share one canonical file set:
the database and its ``-wal``, ``-shm`` and ``-journal`` sidecars are all hardlinked to the
source home, so both gateways lock and write the same files instead of splitting sidecars.
Replaced and deleted source entries are reconciled on every prepare so stale credentials or
config never survive in the mirror.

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
# SQLite sidecars that must resolve to the same canonical files as the database itself.
SQLITE_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def is_control_name(name: str) -> bool:
    return name in CONTROL_NAMES or name.endswith(".lock") or name.startswith(_CONTROL_PREFIXES)


def _is_sqlite_db_name(name: str) -> bool:
    return name.lower().endswith(".db")


def _is_junction(path: Path) -> bool:
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is None:
        return False
    try:
        return bool(isjunction(path))
    except OSError:
        return False


def _is_link(path: Path) -> bool:
    return path.is_symlink() or _is_junction(path)


def _remove_entry(path: Path) -> None:
    """Remove *path* without following a junction or symlink into its target."""
    if _is_link(path):
        try:
            if path.is_dir() and not path.is_symlink():
                os.rmdir(path)
            else:
                os.unlink(path)
        except OSError:
            try:
                os.rmdir(path)
            except OSError:
                os.unlink(path)
    elif path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def _root_home(home: Path) -> Path:
    home = Path(home)
    return home.parent.parent if home.parent.name == "profiles" else home


def session_homes_root(home: Path) -> Path:
    """Where session mirrors live, beside (never inside) the source home tree."""
    root = _root_home(home)
    return root.parent / (root.name + ".session-homes")


def mirror_root(home: Path, session_id: int) -> Path:
    """The one mirrored root for *session_id*: ``<root>.session-homes/session-N/<root name>``."""
    root = _root_home(home)
    return session_homes_root(home) / f"session-{int(session_id)}" / root.name


def mirror_home(home: Path, session_id: int) -> Path:
    """Deterministic per-session mirror of *home* (root home or a named profile home).

    A named profile always resolves beneath the same mirrored root the root mirror builds, so
    ``mirror_home(root) / "profiles" / name == mirror_home(root / "profiles" / name)``.
    """
    home = Path(home)
    base = mirror_root(home, session_id)
    if home.parent.name == "profiles":
        return base / "profiles" / home.name
    return base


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


def _link_file(src: Path, dst: Path, *, copy_fallback: bool = True) -> None:
    try:
        os.link(src, dst)
    except OSError:
        if not copy_fallback:
            raise
        shutil.copy2(src, dst)


def _sync_file(src: Path, dst: Path, *, copy_fallback: bool = True) -> None:
    """Make *dst* the current link (or up-to-date copy) of *src*, replacing a stale entry."""
    if dst.exists() or dst.is_symlink():
        if dst.is_dir() and not _is_link(dst):
            _remove_entry(dst)
        else:
            try:
                if os.path.samefile(src, dst):
                    return
            except OSError:
                pass
            _remove_entry(dst)
    _link_file(src, dst, copy_fallback=copy_fallback)


def _sync_sqlite_db(src: Path, dst: Path) -> None:
    """Share one canonical database file set: the db plus its journal/WAL/SHM sidecars.

    Both gateways must open the same underlying files. Hardlinking only ``state.db`` leaves
    each path with its own ``-wal``/``-shm``/``-journal``, which corrupts or loses writes.
    The canonical sidecars are created empty when missing so both paths link to them before
    either gateway opens the database.
    """
    for suffix in ("",) + SQLITE_SIDECAR_SUFFIXES:
        s = Path(str(src) + suffix)
        d = Path(str(dst) + suffix)
        if suffix and not s.exists():
            # A missing canonical sidecar must be created so both paths link to it; if that
            # fails, fail the fallback rather than let the two gateways split their sidecars.
            with open(s, "ab"):
                pass
        if not s.exists():
            continue
        # Never fall back to a copy for a database: a separate copy is a separate database.
        _sync_file(s, d, copy_fallback=False)


def _sync_entry(entry: Path, target: Path) -> None:
    if entry.is_dir() and not entry.is_symlink():
        if target.exists() or target.is_symlink():
            if _is_link(target) and target.is_dir():
                try:
                    if os.path.samefile(entry, target):
                        return
                except OSError:
                    pass
            _remove_entry(target)
        _link_dir(entry, target)
        return
    if entry.is_file() or entry.is_symlink():
        if _is_sqlite_db_name(entry.name) and entry.is_file() and not entry.is_symlink():
            _sync_sqlite_db(entry, target)
        else:
            _sync_file(entry, target)


def _mirror_entries(home: Path, dst: Path) -> None:
    dst.mkdir(parents=True, exist_ok=True)
    seen: set[str] = set()
    for entry in home.iterdir():
        if is_control_name(entry.name):
            continue
        seen.add(entry.name)
        target = dst / entry.name
        if entry.name == "profiles" and entry.is_dir() and not entry.is_symlink():
            # Each profile gets its own real directory with fresh gateway control files, so a
            # named-profile gateway can start in this session too.
            if target.exists() or target.is_symlink():
                if not (target.is_dir() and not _is_link(target)):
                    _remove_entry(target)
            target.mkdir(parents=True, exist_ok=True)
            _mirror_profiles(entry, target)
            continue
        if _is_sqlite_db_name(entry.name) and entry.is_file() and not entry.is_symlink():
            for suffix in ("",) + SQLITE_SIDECAR_SUFFIXES:
                seen.add(entry.name + suffix)
        try:
            _sync_entry(entry, target)
        except OSError:
            if _is_sqlite_db_name(entry.name):
                raise  # a database that cannot be shared must fail the fallback, not split
            continue  # one unreadable entry must not block the fallback
    # Reconcile entries deleted from the source home (for example a removed credential).
    for target in list(dst.iterdir()):
        if target.name in seen or is_control_name(target.name):
            continue
        try:
            _remove_entry(target)
        except OSError:
            pass


def _mirror_profiles(src: Path, dst: Path) -> None:
    seen: set[str] = set()
    for prof in src.iterdir():
        if is_control_name(prof.name):
            continue
        seen.add(prof.name)
        ptarget = dst / prof.name
        if prof.is_dir() and not prof.is_symlink():
            if ptarget.exists() or ptarget.is_symlink():
                if not (ptarget.is_dir() and not _is_link(ptarget)):
                    _remove_entry(ptarget)
            ptarget.mkdir(parents=True, exist_ok=True)
            _mirror_entries(prof, ptarget)
        else:
            if _is_sqlite_db_name(prof.name) and prof.is_file() and not prof.is_symlink():
                for suffix in ("",) + SQLITE_SIDECAR_SUFFIXES:
                    seen.add(prof.name + suffix)
            try:
                _sync_entry(prof, ptarget)
            except OSError:
                if _is_sqlite_db_name(prof.name):
                    raise
                continue
    for ptarget in list(dst.iterdir()):
        if ptarget.name in seen or is_control_name(ptarget.name):
            continue
        try:
            _remove_entry(ptarget)
        except OSError:
            pass


def prepare_mirror(home: Path, session_id: int) -> Path:
    """Create or refresh the per-session mirror of *home* and return its path.

    Top-level entries are linked (directories as junctions/symlinks, files as hardlinks) except
    the gateway control files and ``*.lock`` files, which each session must own itself. SQLite
    databases share one canonical file set including their journal/WAL/SHM sidecars. Replaced
    or deleted source entries are reconciled before reuse. A named profile resolves beneath the
    same mirrored root the root mirror builds, so the root configuration is present too.
    """
    home = Path(home).resolve()
    root = _root_home(home)
    dst_root = mirror_root(home, session_id)
    dst_root.mkdir(parents=True, exist_ok=True)
    _mirror_entries(root, dst_root)
    if home.parent.name == "profiles":
        return dst_root / "profiles" / home.name
    return dst_root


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
                                 session_id: int | None = None, mirror_ensure=None):
    """Run ``ensure(home)``; on a gateway_other_session refusal retry on this session's mirror.

    ``ensure`` takes a home path and returns a discovery/ensure receipt. ``mirror_ensure``, when
    given, runs the mirror ensure (callers pass the explicit per-call spawn option there: a
    session-local unmanaged, sessions-only daemon). Returns ``(receipt, effective_home)``: the
    mirror home when the fallback was used and attachable, otherwise the original home and its
    receipt.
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
    retried = (mirror_ensure or ensure)(mirror)
    if attachable(retried):
        return retried, mirror
    return receipt, home
