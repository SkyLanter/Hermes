"""One detached-process primitive; callers must first prove owner/service absence."""
from __future__ import annotations

import hashlib
import importlib
import os
from pathlib import Path
import re
import subprocess
import sys

from hermes_cli._subprocess_compat import (
    _WINDOWS_GATEWAY_BREAKAWAY_ENV,
    windows_detach_flags_without_breakaway,
    windows_detach_popen_kwargs,
)
from hermes_cli.gateway_launchd_runtime import GatewayJob, start_gateway_job
from hermes_cli.gateway_runtime_service import RuntimeStartError, remaining
from hermes_cli._spawn_fallback import spawn_detached_with_fallback
from hermes_cli._startup_fast import project_root_str


def _noop_reap_in_background(_proc: subprocess.Popen) -> None:
    """Pre-update fallback: detached child stays unreaped until this process exits/restarts."""


# v0.23.6 processes cache hermes_cli._subprocess_compat at boot before reap_in_background existed.
reap_in_background = getattr(
    importlib.import_module("hermes_cli._subprocess_compat"),
    "reap_in_background",
    _noop_reap_in_background,
)


# A detached gateway claiming any of these believes the service launched it: it skips the
# supervised-gateway conflict guard and races the unit (#73480).
SUPERVISOR_MARKER_ENV = (
    # A terminal's shell under a systemd service (gnome-terminal-server, a user unit) carries these; the
    # unmanaged daemon would then identify as "systemd" and maintenance would refuse it as supervised.
    "INVOCATION_ID", "JOURNAL_STREAM",
    # Same for any process below a launchd/--external-supervisor gateway (its agents' tools, scripts they
    # run): the daemon would identify as "launchd", never arm --idle-exit, and outlive every client.
    # HERMES_S6_SUPERVISED_CHILD stays: without it `gateway run` in an s6 container redirects to s6.
    "XPC_SERVICE_NAME", "LAUNCHD_SOCKET", "HERMES_LAUNCHD_LABEL",
    "HERMES_GATEWAY_EXTERNAL_SUPERVISOR", "HERMES_SUPERVISED_CHILD",
    # systemd's notify socket and watchdog name the unit's main process: the daemon would feed them.
    "NOTIFY_SOCKET", "WATCHDOG_USEC", "WATCHDOG_PID",
)


# One launch's policy and pins, never the shared daemon's: hook consent would become daemon-lifetime
# auto-approval for messaging/cron, and a Kanban worker's or terminal's pins would retarget every later
# session's board, cwd and source. The behaviour values main's CLI read per process (ephemeral prompt,
# prefill file, provider request, project plugins) ride each session's ``client_env`` instead
# (agent.session_client_env); an operator-started gateway keeps its own environment.
DAEMON_STRIPPED_ENV = (
    "HERMES_PROFILE", "HERMES_YOLO_MODE", "HERMES_IGNORE_RULES", "HERMES_SAFE_MODE",
    "HERMES_IGNORE_USER_CONFIG", "HERMES_ACCEPT_HOOKS", "HERMES_SESSION_SOURCE", "TERMINAL_CWD",
    "HERMES_KANBAN_TASK", "HERMES_KANBAN_WORKSPACE", "HERMES_KANBAN_BRANCH", "HERMES_KANBAN_RUN_ID",
    "HERMES_KANBAN_CLAIM_LOCK", "HERMES_KANBAN_CLAIM_TTL_SECONDS", "HERMES_KANBAN_GOAL_MODE",
    "HERMES_KANBAN_GOAL_MAX_TURNS", "HERMES_KANBAN_DB", "HERMES_KANBAN_WORKSPACES_ROOT",
    "HERMES_KANBAN_BOARD", "HERMES_TENANT", "HERMES_SESSION_SOURCE_EXPLICIT", "HERMES_TURN_AUTHOR",
    # Human-presence/one-shot markers: inherited, every messaging/cron turn would read as attended or -q.
    "HERMES_INTERACTIVE", "HERMES_GATEWAY_SESSION", "HERMES_SINGLE_QUERY_SESSION",
    "HERMES_EPHEMERAL_SYSTEM_PROMPT", "HERMES_PREFILL_MESSAGES_FILE", "HERMES_INFERENCE_PROVIDER",
    "HERMES_ENABLE_PROJECT_PLUGINS", "HERMES_TUI_CLIENT_ENV", "HERMES_SERVE_HEADLESS", *SUPERVISOR_MARKER_ENV,
)


def strip_supervisor_markers(env: dict) -> dict:
    """Drop :data:`SUPERVISOR_MARKER_ENV` and process-private flags from a detached gateway's env, in place."""
    from terminal_backends.local_env_policy import GATEWAY_PROFILE_PIN_ENV, strip_supervised_process_identity
    strip_supervised_process_identity(env)  # preserves profile pin; drops HERMES_SERVE_HEADLESS + supervisor identity
    if env.get("INVOCATION_ID"):
        # A `gateway run` under INVOCATION_ID skips the sticky active_profile (_under_gateway_supervisor):
        # without the pin a default respawn (no --profile) would boot the active named profile instead.
        env[GATEWAY_PROFILE_PIN_ENV] = "1"
    for key in SUPERVISOR_MARKER_ENV:
        env.pop(key, None)
    return env


# The daemon would inherit an elevated client's token, and no normal window can reach it (gateway_elevated).
# Installing the task is not offered: registered through the UAC hand-off it can start the gateway
# elevated too (#152218).
CLIENT_ELEVATED_REMEDY = (
    "Hermes is running as administrator, and a gateway it started would run as administrator too, "
    "which locks every normal Hermes window out of it. Start Hermes from a normal (non-administrator) window")


# SSH logins must never auto-start a gateway on a Windows worker: a daemon spawned inside an
# SSH session dies with that login (a "background session" gateway), and a second daemon races
# the user-session service. On Linux and macOS SSH is the normal way to run a headless host and
# a detached daemon survives logout, so the refusal is off by default there; set
# HERMES_GATEWAY_SSH_GUARD=1 to opt in.
SSH_SESSION_ENV_MARKERS = ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")
SSH_SESSION_GUARD_ENV = "HERMES_GATEWAY_SSH_GUARD"
SSH_SESSION_REMEDY = (
    "Hermes does not auto-start a gateway inside an SSH login, because it would end with that "
    "session. Start the worker gateway from the logged-in desktop session (the Hermes_Gateway "
    "scheduled task), then reconnect Hermes to it.")
SSH_SESSION_REMEDY_POSIX = (
    "Hermes does not auto-start a gateway inside an SSH login, because it would end with that "
    "session. Start the gateway as a detached service (a systemd user unit or a launchd agent), "
    "then reconnect Hermes to it.")


def ssh_session_guard_enabled(env: dict | None = None) -> bool:
    """Whether the SSH-session refusal applies here: always on Windows, opt-in elsewhere."""
    if sys.platform == "win32":
        return True
    values = os.environ if env is None else env
    return str(values.get(SSH_SESSION_GUARD_ENV, "")).strip().lower() in ("1", "true", "yes", "on")


def ssh_session_remedy() -> str:
    """The remedy text for the current platform, never pointing non-Windows users at a task."""
    return SSH_SESSION_REMEDY if sys.platform == "win32" else SSH_SESSION_REMEDY_POSIX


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


def _daemon_python(root: Path, home: Path) -> str:
    """The interpreter an auto-started daemon of *home* runs on.

    PM's committed Python tool when this install has a dependency environment for it to load --
    never the invoking client's interpreter: a client shim on pre-PM Python must not decide the
    daemon's ABI (its dependency generation, linked SQLite and logging all follow this
    interpreter). get_python_path() falls back to sys.executable when the store records no Python.

    The client's own interpreter in the two cases where the bare store Python would exit with
    nothing to import. A launcher that named an install state (HERMES_INSTALL_STATE_DIR, inherited
    by the child) chose this interpreter itself: under it bootstrap selects no recorded
    environment. And an install with nothing committed under the daemon's home has no environment
    to select: a checkout that runs on its own environment, on a computer whose tool store records
    a Python.
    """
    from hermes_cli.gateway import get_python_path
    pm_env = importlib.import_module("pm.environments")
    if pm_env.named_install_state_dir() is not None:
        return sys.executable
    try:
        committed_under = getattr(pm_env, "committed_venv_under", None)
        if committed_under is not None:
            venv = committed_under(root, home)
        else:
            # v0.23.6 processes cache pm.environments at boot before committed_venv_under existed.
            from hermes_constants import get_default_hermes_root
            state = get_default_hermes_root(home=home) / "installs" / pm_env.install_key(root)
            venv = pm_env._read_recorded_venv(state) or pm_env.payload_venv(root)
        if venv is None:
            return sys.executable
    except (OSError, RuntimeError):
        pass  # a record that cannot be read: the daemon's own start reports it with its remedy
    return get_python_path()


#: What makes a ``gateway run`` an on-demand one: no console output, and it ends by itself once idle. The
#: update's restart of such a gateway (``gateway._gateway_run_args_for_profile``) keeps both.
ON_DEMAND_RUN_FLAGS = ("--quiet", "--idle-exit")
#: An on-demand gateway the dashboard's session relay starts: sessions only (``gateway.run_sessions_only``).
SESSIONS_ONLY_RUN_FLAG = "--sessions-only"


def unmanaged_run_flags(*, idle_exit: bool, sessions_only: bool = False, force: bool = False) -> list[str]:
    """The ``gateway run`` flags of a detached daemon a client starts (host-independent)."""
    return [*(on_demand_run_flags(sessions_only) if idle_exit else ON_DEMAND_RUN_FLAGS[:1]), *(["--force"] if force else [])]


def on_demand_run_flags(sessions_only: bool = False) -> tuple[str, ...]:
    """An on-demand ``gateway run``'s flags; a sessions-only one keeps that mode across restarts too."""
    return (*ON_DEMAND_RUN_FLAGS, *((SESSIONS_ONLY_RUN_FLAG,) if sessions_only else ()))


def spawn_unmanaged_gateway(profile_home: Path, *, deadline: float, idle_exit: bool = False,
                            force: bool = False, sessions_only: bool = False,
                            _restart_replacement: bool = False) -> subprocess.Popen | GatewayJob:
    """Request a daemon, not readiness. A Windows job that refuses breakaway keeps the daemon
    inside it, so it may end with that job.

    No --replace, persistence, login changes, elevation, shell, or inherited stdio.
    The gateway runtime's own exclusive ownership fence arbitrates racing starts.
    ``idle_exit``: the daemon ends itself once idle (a chat/TUI/cron client's own start; never
    Desktop's ``gateway ensure``, which keeps its attached gateway for the app's lifetime).
    ``force``: a ``gateway restart --force --detach`` replacement keeps the ``--force`` its old owner
    needed (a named profile under a multiplexer), or it exits on the run-side guard.
    ``sessions_only``: with ``idle_exit``, the daemon starts no messaging platform and no cron ticker
    (the dashboard's session relay; ``gateway.run_sessions_only``).
    """
    from hermes_dir_acl import TOKEN_ELEVATION_TYPE_DEFAULT, process_elevation_type, process_is_elevated
    # Only a split (UAC) token has a normal twin to lock out. With none (UAC off, the built-in
    # Administrator) every window of this user is elevated and attaches to this gateway.
    if process_is_elevated() and process_elevation_type() != TOKEN_ELEVATION_TYPE_DEFAULT:
        raise RuntimeStartError("client_elevated", detail=CLIENT_ELEVATED_REMEDY)
    # On Windows an SSH login is transient: a gateway auto-started here would die with the login or
    # linger as a background-session daemon racing the user's gateway. Refuse before spawning. Other
    # platforms keep the old spawn path unless they opt in with HERMES_GATEWAY_SSH_GUARD=1.
    session_env = dict(os.environ)
    # A non-Windows restart replacement keeps the old spawn path even with the opt-in flag: a
    # detached POSIX daemon survives the SSH logout, and the old owner is already stopped.
    ssh_guard_applies = ssh_session_guard_enabled(session_env) and in_ssh_session(session_env)
    if _restart_replacement and sys.platform != "win32":
        ssh_guard_applies = False
    if ssh_guard_applies:
        raise RuntimeStartError("ssh_session_refused", detail=ssh_session_remedy())
    home = profile_home.resolve()
    root = Path(project_root_str())
    # A root home is only pinned by an explicit selector: without one the child's
    # _apply_profile_override follows the sticky active_profile and boots the wrong
    # profile's daemon. A <root>/profiles/<name> home is already trusted as-is.
    selector = [] if home.parent.name == "profiles" else ["--profile", "default"]
    command = [_daemon_python(root, home), "-m", "hermes_cli.main", *selector, "gateway", "run",
               *unmanaged_run_flags(idle_exit=idle_exit, sessions_only=sessions_only, force=force)]
    # The target profile's own secrets, never the launching client's: a `hermes -p work` client's
    # dotenv would otherwise become the default daemon's frozen launch env (host_gateway_child_env).
    from terminal_backends.local import gateway_child_env
    env = gateway_child_env(home, base=dict(os.environ))
    if sys.platform == "win32":
        from hermes_cli.gateway_windows import windowless_gateway_restart_spec
        command, _, overlay = windowless_gateway_restart_spec(command)
        if not overlay:
            raise RuntimeStartError("windows_interpreter_unavailable")
        env.update(overlay)
        env[_WINDOWS_GATEWAY_BREAKAWAY_ENV] = "1"
    env.update(HERMES_HOME=str(home), HERMES_GATEWAY_DETACHED="1", PYTHONIOENCODING="utf-8")
    # Profile selection is the explicit home, not the invoking client's display
    # name. Launch-only approval/context/config flags ride the launching session's frozen
    # policy, not the shared daemon or every later session.
    from gateway.session_context import _VAR_MAP  # the launching turn's session identity, too
    from terminal_backends.local_env_policy import carry_gateway_profile_pin
    carry_gateway_profile_pin(env)  # the supervisor markers go; the daemon's tools keep their pin
    for key in (*DAEMON_STRIPPED_ENV, *_VAR_MAP):
        env.pop(key, None)
    remaining(deadline)
    logs = home / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":  # LAN access must outlive the app that asked for the gateway
        if job := start_gateway_job(command, env=env, cwd=root, log_path=logs / "gateway-stdio.log",
                                    deadline=deadline):
            return job
    try:
        output = (logs / "gateway-stdio.log").open("ab", buffering=0)
    except OSError as exc:
        raise RuntimeStartError("stdio_log_unavailable", detail=os_refusal(exc)) from exc
    with output:
        remaining(deadline)  # a spent deadline is the caller's "deadline", not a refusal
        try:
            # detached-spawn: ok — a gateway daemon launch must outlive its launcher.
            # Windows may refuse CREATE_BREAKAWAY_FROM_JOB (WinError 5) when the parent sits
            # in a job object without JOB_OBJECT_LIMIT_BREAKAWAY_OK (device-router worker
            # jobs); the helper retries once without the breakaway bit, inside that job.
            child = spawn_detached_with_fallback(
                command, cwd=root, env=env, stdio=output,
                detach_kwargs=windows_detach_popen_kwargs(),
                fallback_flags=windows_detach_flags_without_breakaway(),
                on_fallback=lambda: env.__setitem__(_WINDOWS_GATEWAY_BREAKAWAY_ENV, "0"))
        except OSError as exc:
            # WinError 5 that survived the fallback means the job refused even the in-job launch.
            reason = ("windows_breakaway_unavailable"
                      if getattr(exc, "winerror", None) == 5 else "spawn_failed")
            raise RuntimeStartError(reason, detail=os_refusal(exc)) from exc
    # The caller only polls the daemon while it starts. A dashboard or attached client can outlive
    # an idle-exit daemon, which would then stay a zombie of that client.
    reap_in_background(child)
    return child


def os_refusal(exc: OSError) -> str | None:
    """The OS's own code and message (``WinError 5: Access is denied``), never the filename: it can
    name a profile home."""
    winerror = getattr(exc, "winerror", None)
    code = f"WinError {winerror}" if winerror is not None else (
        f"errno {exc.errno}" if exc.errno is not None else None)
    return ": ".join(part for part in (code, exc.strerror) if part) or None


#: How long the SSH handoff waits for the scheduled task's gateway to actually come up. A
#: ``schtasks /Run`` exit 0 only means the task accepted the request: with no interactive logon
#: the task can never start, so the handoff must poll for a live gateway and fail if none appears.
GATEWAY_TASK_READY_TIMEOUT_S = 15.0
GATEWAY_TASK_READY_INTERVAL_S = 0.5


def _gateway_task_ready(gw_windows, profile_home: Path | None) -> bool:
    """One readiness probe for the gateway the scheduled task was asked to start."""
    live = getattr(gw_windows, "_live_gateway_pids", None)
    if callable(live):
        try:
            pids = live(all_profiles=False, home=profile_home)
        except TypeError:
            pids = live()
        return bool(pids)
    if profile_home is not None:
        try:
            from gateway.status import read_runtime_status
            state = read_runtime_status(profile_home / "gateway_state.json") or {}
        except Exception:
            return False
        return state.get("gateway_state") in ("running", "degraded")
    return False


def _wait_for_gateway_task_ready(gw_windows, profile_home: Path | None, *,
                                 timeout_s: float = GATEWAY_TASK_READY_TIMEOUT_S,
                                 interval_s: float = GATEWAY_TASK_READY_INTERVAL_S) -> bool:
    """Poll until the gateway is up or *timeout_s* elapses; ``schtasks`` exit 0 is not proof.

    Uses the gateway_windows readiness poll when present (it confirms the gateway stays alive
    for a short window), otherwise polls the live-PID probe itself. Never waits past the
    deadline, so a task that was accepted but never started fails within the timeout.
    """
    import time
    waiter = getattr(gw_windows, "_wait_for_gateway_ready", None)
    if callable(waiter):
        try:
            return bool(waiter(timeout_s=timeout_s, interval_s=interval_s, home=profile_home))
        except TypeError:
            try:
                return bool(waiter(timeout_s=timeout_s, interval_s=interval_s))
            except Exception:
                pass
        except Exception:
            pass
    deadline = time.monotonic() + max(0.0, timeout_s)
    while True:
        if _gateway_task_ready(gw_windows, profile_home):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval_s)


_TASK_LAUNCHER_RE = re.compile(r'"([^"]+\.(?:vbs|cmd))"', re.IGNORECASE)
_HERMES_HOME_VBS_RE = re.compile(r'env\.Item\(\s*"HERMES_HOME"\s*\)\s*=\s*"([^"]*)"', re.IGNORECASE)
_HERMES_HOME_CMD_RE = re.compile(r'set\s+"?HERMES_HOME=([^"\r\n]+)"?', re.IGNORECASE)
_PROFILE_ARG_RE = re.compile(r"--profile\s+([A-Za-z0-9][A-Za-z0-9._-]*)")
_FORCE_ARG_RE = re.compile(r'(?:^|[\s"])--force(?:[\s"]|$)')


def _norm_task_path(value: str | Path) -> str:
    text = str(value).strip().strip('"').replace("/", "\\")
    while len(text) > 3 and text.endswith("\\"):
        text = text[:-1]
    return text.casefold()


def _task_name_for_home(profile_home: Path, gw_windows) -> str:
    """Scheduled task name that owns *profile_home* (mirrors gateway_windows.get_task_name)."""
    from hermes_cli import gateway as gw
    from hermes_constants import get_default_hermes_root

    home = Path(profile_home).resolve()
    base = getattr(gw_windows, "_TASK_NAME_DEFAULT", None) or "Hermes_Gateway"
    if gw._home_owns_bare_service_name(home):
        return base
    name = gw._profile_name_from_home(home, get_default_hermes_root().resolve())
    if name:
        return f"{base}_{name}"
    return f"{base}_{hashlib.sha256(str(home).encode()).hexdigest()[:8]}"


def _read_launcher_text(path: Path) -> str | None:
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            return None
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def _task_xml_leaves(xml: str, gw_windows) -> dict[str, str]:
    helper = getattr(gw_windows, "_task_xml_leaf_values", None)
    if callable(helper):
        try:
            leaves = helper(xml)
        except Exception:
            leaves = None
        if isinstance(leaves, dict):
            return leaves
    try:
        import xml.etree.ElementTree as ET

        root = ET.fromstring(xml)
    except Exception:
        return {}
    values: dict[str, str] = {}

    def visit(element, path: tuple[str, ...]) -> None:
        current = (*path, element.tag.rsplit("}", 1)[-1])
        children = list(element)
        if not children:
            values["/".join(current)] = " ".join((element.text or "").split())
        for child in children:
            visit(child, current)

    visit(root, ())
    return values


def _verify_gateway_task(profile_home: Path, gw_windows, *, force: bool = False) -> tuple[bool, str]:
    """Prove the scheduled task for *profile_home* exists and targets that profile.

    Returns (ok, task name or failure detail). Checks the task XML's launcher script, the
    launcher's HERMES_HOME, its --profile selector and (when *force*) its --force flag, so a
    named-profile restart never starts another profile's gateway and --force is never dropped.
    """
    name = _task_name_for_home(profile_home, gw_windows)
    home = Path(profile_home).resolve()
    runner = getattr(gw_windows, "_exec_schtasks", None)
    if not callable(runner):
        return (False, "gateway_windows schtasks helper unavailable")
    try:
        code, out, err = runner(["/Query", "/TN", name])
    except Exception as exc:  # pragma: no cover - helper already catches timeouts
        return (False, f"scheduled task probe failed: {exc}")
    if code != 0:
        detail = (err or out or f"schtasks exit {code}").strip()
        return (False, f"the {name} scheduled task is not registered for profile home {home} ({detail})")
    xml = None
    query_xml = getattr(gw_windows, "_query_scheduled_task_xml", None)
    if callable(query_xml):
        try:
            xml = query_xml(name)
        except Exception:
            xml = None
    if not xml:
        try:
            xcode, xout, _xerr = runner(["/Query", "/TN", name, "/XML"])
        except Exception as exc:  # pragma: no cover
            return (False, f"scheduled task XML probe failed: {exc}")
        xml = xout if xcode == 0 else None
    if not xml:
        return (False, f"could not read the {name} scheduled task XML")
    leaves = _task_xml_leaves(xml, gw_windows)
    arguments = leaves.get("Task/Actions/Exec/Arguments", "")
    match = _TASK_LAUNCHER_RE.search(arguments)
    if not match:
        return (False, f"the {name} scheduled task does not run a gateway launcher script")
    launcher = Path(match.group(1))
    expected_dir = _norm_task_path(home / "gateway-service")
    if _norm_task_path(launcher.parent) != expected_dir:
        return (False, f"the {name} scheduled task runs {launcher}, not the requested profile home {home}")
    text = _read_launcher_text(launcher)
    if text is None:
        return (False, f"the {name} scheduled task launcher {launcher} is unreadable")
    vbs_home = _HERMES_HOME_VBS_RE.search(text)
    cmd_home = _HERMES_HOME_CMD_RE.search(text)
    found = vbs_home or cmd_home
    launcher_home = found.group(1) if found else None
    if launcher_home is None or _norm_task_path(launcher_home) != _norm_task_path(home):
        return (False, f"the {name} scheduled task launcher pins HERMES_HOME={launcher_home!r}, "
                       f"not the requested profile home {home}")
    from hermes_cli import gateway as gw
    from hermes_constants import get_default_hermes_root

    expected_profile = gw._profile_name_from_home(home, get_default_hermes_root().resolve())
    profiles = _PROFILE_ARG_RE.findall(text)
    if expected_profile:
        if expected_profile not in profiles:
            return (False, f"the {name} scheduled task launcher does not select profile "
                           f"{expected_profile} (found {profiles or 'no --profile'})")
    elif profiles:
        return (False, f"the {name} scheduled task launcher selects profile {profiles[0]}, "
                       f"but {home} is the default profile")
    if force and not _FORCE_ARG_RE.search(text):
        return (False, f"the {name} scheduled task launcher does not carry --force, "
                       f"so a forced restart cannot be handed to it")
    return (True, name)


def verify_ssh_task_handoff(profile_home: Path, *, force: bool = False) -> tuple[bool, str]:
    """Preflight for the Windows SSH restart handoff: (ok, task name or reason).

    Callers that want to verify before stopping the old gateway can call this first; it never
    starts the task. Outside a Windows SSH session (where no handoff happens) it returns
    (True, "no task handoff").
    """
    session_env = dict(os.environ)
    if not (sys.platform == "win32" and ssh_session_guard_enabled(session_env) and in_ssh_session(session_env)):
        return (True, "no task handoff")
    try:
        from hermes_cli import gateway_windows as gw_windows
    except Exception as exc:  # pragma: no cover
        return (False, f"gateway_windows unavailable: {exc}")
    return _verify_gateway_task(profile_home, gw_windows, force=force)


def _start_via_gateway_task(profile_home: Path | None = None, *, force: bool = False,
                            timeout_s: float = GATEWAY_TASK_READY_TIMEOUT_S) -> tuple[bool, str]:
    """Start the scheduled task that owns *profile_home* in the desktop session (Windows only).

    Returns (started, task name or failure detail). Reuses the gateway_windows schtasks helper so
    the task launches the gateway outside this SSH session, the way it starts at logon. Before
    running the task it verifies the task targets *profile_home* and carries *force* when
    requested, so the wrong profile's gateway is never started and --force is never dropped. A
    successful ``schtasks /Run`` only means the request was accepted: the task can be accepted
    while no interactive logon exists to run it, so the result is confirmed by polling for a
    live gateway for up to *timeout_s* seconds and reporting failure when none appears."""
    if sys.platform != "win32":
        return (False, "no scheduled task on this platform")
    try:
        from hermes_cli import gateway_windows as gw_windows
    except Exception as exc:  # pragma: no cover - import failure is reported, never raised
        return (False, f"gateway_windows unavailable: {exc}")
    runner = getattr(gw_windows, "_exec_schtasks", None)
    if not callable(runner):
        return (False, "gateway_windows schtasks helper unavailable")
    if profile_home is not None:
        ok, info = _verify_gateway_task(profile_home, gw_windows, force=force)
        if not ok:
            return (False, info)
        name = info
    else:
        task_name = getattr(gw_windows, "get_task_name", None) or getattr(gw_windows, "_TASK_NAME_DEFAULT", None)
        if not task_name:
            return (False, "gateway_windows schtasks helper unavailable")
        try:
            name = task_name() if callable(task_name) else str(task_name)
        except Exception as exc:  # pragma: no cover
            return (False, f"scheduled task probe failed: {exc}")
    try:
        code, out, err = runner(["Run", "/TN", name])
    except Exception as exc:  # pragma: no cover - helper already catches timeouts
        return (False, f"schtasks Run failed: {exc}")
    if code == 0:
        if _wait_for_gateway_task_ready(gw_windows, profile_home, timeout_s=timeout_s):
            return (True, name)
        return (False, f"the {name} scheduled task accepted the start, but no gateway became "
                       f"ready within {timeout_s:g}s")
    detail = (err or out or f"schtasks exit {code}").strip()
    return (False, detail)


def start_detached_replacement(profile_home: Path, *, force: bool = False) -> int:
    """``gateway restart --detach`` with no service: start the stopped owner's replacement the way
    ``gateway ensure`` starts an absent one. In the foreground, the restarting client (Desktop's
    bounded, piped call) would itself become the long-lived gateway it only meant to restart.

    The caller has already stopped the old owner. Inside an SSH login on Windows an in-session
    daemon would only die with that login, so the replacement is handed to the scheduled task
    that owns *profile_home* (it runs in the logged-in desktop session) instead of being refused,
    which would leave the worker with no gateway. Before the task is run, the handoff proves the
    task targets the requested profile and carries ``--force`` when requested, so a named-profile
    restart never launches another profile's gateway and a forced restart never drops ``--force``.
    A task start is only reported as success once a gateway is actually up within a bounded
    timeout, because ``schtasks /Run`` can exit 0 while the task never runs."""
    import time
    session_env = dict(os.environ)
    if sys.platform == "win32" and ssh_session_guard_enabled(session_env) and in_ssh_session(session_env):
        started, info = _start_via_gateway_task(profile_home, force=force)
        if started:
            print(f"✓ Started the gateway in the background from the {info} scheduled task")
            return 0
        print(f"✗ Could not start the gateway in the background: ssh_session_refused. "
              f"{ssh_session_remedy()} Task start failed: {info}", file=sys.stderr)
        return 1
    try:
        spawn_unmanaged_gateway(profile_home, deadline=time.monotonic() + 30, force=force,
                                _restart_replacement=True)
    except RuntimeStartError as exc:
        print(f"✗ Could not start the gateway in the background: {exc}"
              + (f". {exc.detail}" if exc.detail else ""), file=sys.stderr)
        return 1
    except TimeoutError:  # spawn_unmanaged_gateway leaves a spent budget to its caller (ensure's "deadline")
        print("✗ Could not start the gateway in the background: deadline", file=sys.stderr)
        return 1
    print("✓ Started the gateway in the background")
    return 0


def stdio_log_path(profile_home: Path) -> Path:
    return profile_home / "logs" / "gateway-stdio.log"


def stdio_log_size(profile_home: Path) -> int:
    """Where this launch's output will start in the append-only stdio log."""
    try:
        return stdio_log_path(profile_home).stat().st_size
    except OSError:
        return 0


_BANNER_PREFIXES = ("┌", "│", "├", "└")
_TAIL_LINES = 15
_TAIL_BYTES = 64 * 1024


def startup_failure_report(profile_home: Path, offset: int, status: int, pid: int | None = None) -> str:
    """What a client prints when the gateway it started died before serving: the exit status, the
    redacted tail of THIS launch's stdio (the traceback lives there, written before logging is up and
    before the detached-stdio redactor is installed) and the command that shows the whole log."""
    path = stdio_log_path(profile_home)
    try:
        with path.open("rb") as log:
            log.seek(max(offset, path.stat().st_size - _TAIL_BYTES))
            text = log.read().decode("utf-8", errors="replace")
    except OSError:
        text = ""
    lines = [line.rstrip() for line in text.splitlines()
             if line.strip() and not line.lstrip().startswith(_BANNER_PREFIXES)][-_TAIL_LINES:]
    if not lines:
        # A clean refusal (config/credential verdict, exit 78) is logged, not printed: the runtime
        # status file names it.
        from gateway.status import read_runtime_status
        status_file = read_runtime_status(profile_home / "gateway_state.json") or {}
        if status_file.get("exit_reason") and pid is not None and status_file.get("pid") == pid:
            lines = [str(status_file["exit_reason"])[:2000]]
            path = profile_home / "logs" / "gateway.log"
    from agent.redact import redact_sensitive_text
    tail = redact_sensitive_text("\n".join(lines), force=True, redact_url_credentials=True)
    see = f'type "{path}"' if sys.platform == "win32" else f"tail -n 200 '{path}'"
    body = "\n".join("  " + line for line in tail.splitlines()) if tail else "  (it wrote no output)"
    return f"the gateway exited with status {status} before it could serve:\n{body}\nFull log: {see}"
