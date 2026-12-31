"""Regression tests for the SSH-session gateway auto-start guard.

Loads the patched copy of ``hermes_cli/gateway_runtime_start.py`` next to this test with
stdlib-only stubs for the hermes-agent modules it imports. No live Hermes install is
needed and no real gateway is started.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
PATCHED = HERE / "gateway_runtime_start.py"
_WINDOWS = sys.platform == "win32"
DETACH_FLAGS = 0x00000200 | 0x08000000          # CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW
BREAKAWAY = 0x01000000                           # CREATE_BREAKAWAY_FROM_JOB
DEFAULT_ROOT = Path(tempfile.gettempdir()) / "hermes-test-default-root"
PROFILE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")

CALLS: list[dict] = []
TASKS: list[list[str]] = []
TASK_STATE = {"registered": True, "code": 0, "err": "", "ready": True,
              "ready_calls": 0, "ready_home": None, "name": "Hermes_Gateway", "xml": None}


class _RuntimeStartError(RuntimeError):
    def __init__(self, reason: str, detail: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class _FakeProc:
    pid = 424242


def _install_stubs(spawn_impl=None) -> None:
    """Register minimal stubs for the hermes_cli/terminal modules the patched file imports."""
    def _mod(name: str) -> types.ModuleType:
        m = types.ModuleType(name)
        sys.modules[name] = m
        return m

    hermes_cli = _mod("hermes_cli")
    compat = _mod("hermes_cli._subprocess_compat")
    compat._WINDOWS_GATEWAY_BREAKAWAY_ENV = "_HERMES_GATEWAY_BREAKAWAY"
    compat.windows_detach_popen_kwargs = lambda: {"creationflags": DETACH_FLAGS | BREAKAWAY}
    compat.windows_detach_flags_without_breakaway = lambda: DETACH_FLAGS
    compat.reap_in_background = lambda proc: None

    launchd = _mod("hermes_cli.gateway_launchd_runtime")
    launchd.GatewayJob = type("GatewayJob", (), {})
    launchd.start_gateway_job = lambda *a, **k: None

    svc = _mod("hermes_cli.gateway_runtime_service")
    svc.RuntimeStartError = _RuntimeStartError
    svc.remaining = lambda deadline: None

    def default_spawn(command, cwd=None, env=None, stdio=None, detach_kwargs=None,
                      fallback_flags=None, on_fallback=None):
        CALLS.append({"command": list(command), "cwd": str(cwd), "env": dict(env or {}),
                      "detach_kwargs": dict(detach_kwargs or {}),
                      "fallback_flags": fallback_flags})
        return _FakeProc()

    fallback = _mod("hermes_cli._spawn_fallback")
    fallback.spawn_detached_with_fallback = spawn_impl or default_spawn

    startup = _mod("hermes_cli._startup_fast")
    startup.project_root_str = lambda: str(tempfile.gettempdir())

    acl = _mod("hermes_dir_acl")
    acl.TOKEN_ELEVATION_TYPE_DEFAULT = 1
    acl.process_elevation_type = lambda: 1
    acl.process_is_elevated = lambda: False

    gw_win = _mod("hermes_cli.gateway_windows")
    gw_win.windowless_gateway_restart_spec = lambda cmd: (list(cmd), None, {"PATH": "stub"})
    gw_win.is_task_registered = lambda: TASK_STATE["registered"]
    gw_win.get_task_name = lambda: TASK_STATE["name"]
    gw_win._TASK_NAME_DEFAULT = "Hermes_Gateway"

    def fake_schtasks(args, timeout=None):
        if args and args[0] == "/Query":
            tn = args[args.index("/TN") + 1] if "/TN" in args else None
            if not TASK_STATE["registered"] or (tn is not None and tn != TASK_STATE["name"]):
                return (1, "", "ERROR: The system cannot find the file specified.")
            if "/XML" in args:
                xml = TASK_STATE.get("xml")
                if xml is None:
                    return (1, "", "ERROR: The system cannot find the file specified.")
                return (0, xml, "")
            return (0, f"TaskName: \\{tn or TASK_STATE['name']}", "")
        TASKS.append(list(args))
        code = TASK_STATE["code"]
        return (code, "" if code else "SUCCESS", TASK_STATE["err"])

    gw_win._exec_schtasks = fake_schtasks

    const = _mod("hermes_constants")
    const.get_default_hermes_root = lambda: DEFAULT_ROOT
    const.PROFILE_ID_RE = PROFILE_ID_RE

    gw_cli = _mod("hermes_cli.gateway")
    gw_cli._home_owns_bare_service_name = lambda home: Path(home).resolve() == DEFAULT_ROOT.resolve()

    def _profile_name_from_home(home, default):
        try:
            parts = Path(home).resolve().relative_to((Path(default) / "profiles").resolve()).parts
        except ValueError:
            return None
        if len(parts) == 1 and PROFILE_ID_RE.match(parts[0]):
            return parts[0]
        return None

    gw_cli._profile_name_from_home = _profile_name_from_home
    gw_cli.get_hermes_home = lambda: DEFAULT_ROOT
    hermes_cli.gateway = gw_cli  # type: ignore[attr-defined]

    def fake_live_pids(all_profiles=False, home=None, pid_filter=None):
        return [424242] if TASK_STATE["ready"] else []

    def fake_wait_ready(timeout_s=6.0, interval_s=0.4, confirm_s=2.0, all_profiles=False,
                        home=None, pid_filter=None):
        TASK_STATE["ready_calls"] += 1
        TASK_STATE["ready_home"] = home
        return fake_live_pids(all_profiles=all_profiles, home=home)

    gw_win._live_gateway_pids = fake_live_pids
    gw_win._wait_for_gateway_ready = fake_wait_ready

    tb = _mod("terminal_backends")
    local = _mod("terminal_backends.local")
    local.gateway_child_env = lambda home, base=None: dict(base or {})
    policy = _mod("terminal_backends.local_env_policy")
    policy.carry_gateway_profile_pin = lambda env: env
    policy.strip_supervised_process_identity = lambda env: env
    policy.GATEWAY_PROFILE_PIN_ENV = "HERMES_GATEWAY_PROFILE_PIN"

    gw = _mod("gateway")
    sc = _mod("gateway.session_context")
    sc._VAR_MAP = {}
    hermes_cli.__path__ = []  # type: ignore[attr-defined]
    tb.__path__ = []  # type: ignore[attr-defined]
    gw.__path__ = []  # type: ignore[attr-defined]


def load_patched(spawn_impl=None):
    """Import the patched module fresh with stubbed dependencies."""
    CALLS.clear()
    TASKS.clear()
    TASK_STATE.update({"registered": True, "code": 0, "err": "", "ready": True,
                       "ready_calls": 0, "ready_home": None, "name": "Hermes_Gateway", "xml": None})
    _install_stubs(spawn_impl)
    name = f"patched_gateway_runtime_start_{time.monotonic_ns()}"
    spec = importlib.util.spec_from_file_location(name, PATCHED)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    module._daemon_python = lambda root, home: sys.executable
    return module


def _clean_env(extra: dict | None = None) -> dict:
    env = {k: v for k, v in os.environ.items()
           if k not in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY")}
    env.update(extra or {})
    return env


def _task_name_for(home: Path) -> str:
    """Mirror the module's per-profile task naming for a test home."""
    home = home.resolve()
    if home == DEFAULT_ROOT.resolve():
        return "Hermes_Gateway"
    try:
        parts = home.relative_to((DEFAULT_ROOT / "profiles").resolve()).parts
    except ValueError:
        parts = ()
    if len(parts) == 1 and PROFILE_ID_RE.match(parts[0]):
        return f"Hermes_Gateway_{parts[0]}"
    return "Hermes_Gateway_" + hashlib.sha256(str(home).encode()).hexdigest()[:8]


def _register_task_for(home: Path, *, task_name: str | None = None, launcher_home: Path | None = None,
                       profile_arg: str = "", force: bool = False) -> Path:
    """Create a launcher script and task XML for *home*; returns the launcher path."""
    home = home.resolve()
    name = task_name or _task_name_for(home)
    launcher_home = (launcher_home or home).resolve()
    launcher_dir = launcher_home / "gateway-service"
    launcher_dir.mkdir(parents=True, exist_ok=True)
    launcher = launcher_dir / f"{name}.vbs"
    command = f"{sys.executable} -m hermes_cli.main"
    if profile_arg:
        command += f" {profile_arg}"
    command += " gateway run"
    if force:
        command += " --force"
    body = (
        "' Hermes Agent Gateway - Messaging Platform Integration\r\n"
        "Option Explicit\r\n"
        'Set sh = CreateObject("WScript.Shell")\r\n'
        'Set env = sh.Environment("PROCESS")\r\n'
        f'env.Item("HERMES_HOME") = "{launcher_home}"\r\n'
        f'code = sh.Run("{command}", 0, True)\r\n'
        "WScript.Quit code\r\n"
    )
    launcher.write_bytes(body.encode("utf-16"))
    xml = (
        '<?xml version="1.0" encoding="UTF-16"?>\n'
        '<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">\n'
        '  <Actions Context="Author">\n'
        "    <Exec>\n"
        "      <Command>wscript.exe</Command>\n"
        f'      <Arguments>//B //Nologo "{launcher}"</Arguments>\n'
        "    </Exec>\n"
        "  </Actions>\n"
        "</Task>\n"
    )
    TASK_STATE["name"] = name
    TASK_STATE["xml"] = xml
    return launcher


class SshSessionGatewayGuardTests(unittest.TestCase):
    def test_env_markers_and_sshd_ancestor_are_detected(self):
        mod = load_patched()
        for marker in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
            self.assertTrue(mod.in_ssh_session({marker: "x"}, ancestor_probe=lambda: ()), marker)
        self.assertFalse(mod.in_ssh_session({}, ancestor_probe=lambda: ("bash.exe", "python.exe")))
        self.assertTrue(mod.in_ssh_session({}, ancestor_probe=lambda: ("bash.exe", "SSHD.EXE")))
        self.assertTrue(mod.in_ssh_session({}, ancestor_probe=lambda: ("bash.exe", "sshd-session.exe")))
        self.assertTrue(mod.in_ssh_session({}, ancestor_probe=lambda: ("sshd-session",)))
        self.assertFalse(mod.in_ssh_session({}, ancestor_probe=lambda: ("bash.exe", "ssh-agent.exe")))
        self.assertFalse(mod.in_ssh_session(
            {}, ancestor_probe=lambda: (_ for _ in ()).throw(OSError("snapshot failed"))))

    @unittest.skipUnless(_WINDOWS, "Win32 Toolhelp snapshot probe runs on Windows only")
    def test_real_windows_ancestor_probe_returns_process_names(self):
        mod = load_patched()
        names = mod._windows_ancestor_names()
        self.assertIsInstance(names, tuple)
        self.assertTrue(names, "expected at least one live ancestor for the test process")
        self.assertTrue(all(isinstance(n, str) and n for n in names))
        # Non-vacuous: real Windows names carry a .exe suffix, so compare against the same set the
        # detector uses (sshd, sshd.exe, sshd-session, sshd-session.exe) and check both directions.
        sshd_names = ("sshd", "sshd.exe", "sshd-session", "sshd-session.exe")
        expected = any(n.lower() in sshd_names for n in names)
        self.assertEqual(mod.in_ssh_session({}, ancestor_probe=lambda: names), expected)

    def test_spawn_refused_in_ssh_login_env(self):
        mod = load_patched()
        for marker in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as td, \
                    mock.patch.object(sys, "platform", "win32"), \
                    mock.patch.dict(os.environ, _clean_env({marker: "10.0.0.1 5000 10.0.0.2 22"}), clear=True):
                with self.assertRaises(_RuntimeStartError) as ctx:
                    mod.spawn_unmanaged_gateway(Path(td), deadline=time.monotonic() + 5)
                self.assertEqual(ctx.exception.reason, "ssh_session_refused")
                self.assertIn("SSH", ctx.exception.detail or "")
                self.assertEqual(CALLS, [], "no gateway process may be spawned in an SSH session")

    def test_spawn_refused_under_sshd_ancestor_without_env_markers(self):
        mod = load_patched()
        mod._windows_ancestor_names = lambda limit=8: ("bash.exe", "sshd.exe", "services.exe")
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(), clear=True):
            with self.assertRaises(_RuntimeStartError) as ctx:
                mod.spawn_unmanaged_gateway(Path(td), deadline=time.monotonic() + 5)
        self.assertEqual(ctx.exception.reason, "ssh_session_refused")
        self.assertEqual(CALLS, [])

    def test_non_windows_ssh_login_keeps_old_spawn_path(self):
        """Linux and macOS keep the old spawn path: an SSH login must not be refused there."""
        for platform in ("linux", "darwin"):
            for marker in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
                with self.subTest(platform=platform, marker=marker), \
                        tempfile.TemporaryDirectory() as td, \
                        mock.patch.object(sys, "platform", platform), \
                        mock.patch.dict(os.environ, _clean_env(
                            {marker: "10.0.0.1 5000 10.0.0.2 22", "HERMES_HOME": td}), clear=True):
                    mod = load_patched()
                    child = mod.spawn_unmanaged_gateway(Path(td), deadline=time.monotonic() + 5)
                    self.assertIsInstance(child, _FakeProc)
                    self.assertEqual(len(CALLS), 1, "the old spawn path must still run on " + platform)
                    self.assertIn("gateway", CALLS[0]["command"])

    def test_non_windows_opt_in_refuses_with_posix_remedy(self):
        """Behind HERMES_GATEWAY_SSH_GUARD=1 a non-Windows host refuses, without the Windows task text."""
        for platform in ("linux", "darwin"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as td, \
                    mock.patch.object(sys, "platform", platform), \
                    mock.patch.dict(os.environ, _clean_env(
                        {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22",
                         "HERMES_GATEWAY_SSH_GUARD": "1"}), clear=True):
                mod = load_patched()
                with self.assertRaises(_RuntimeStartError) as ctx:
                    mod.spawn_unmanaged_gateway(Path(td), deadline=time.monotonic() + 5)
                self.assertEqual(ctx.exception.reason, "ssh_session_refused")
                detail = ctx.exception.detail or ""
                self.assertIn("SSH", detail)
                self.assertNotIn("scheduled task", detail)
                self.assertNotIn("Hermes_Gateway", detail)
                self.assertEqual(CALLS, [])

    def test_ssh_session_guard_enabled_by_platform(self):
        mod = load_patched()
        with mock.patch.object(sys, "platform", "win32"):
            self.assertTrue(mod.ssh_session_guard_enabled({}))
            self.assertTrue(mod.ssh_session_guard_enabled({"HERMES_GATEWAY_SSH_GUARD": "0"}))
        with mock.patch.object(sys, "platform", "linux"):
            self.assertFalse(mod.ssh_session_guard_enabled({}))
            self.assertFalse(mod.ssh_session_guard_enabled({"HERMES_GATEWAY_SSH_GUARD": "0"}))
            self.assertTrue(mod.ssh_session_guard_enabled({"HERMES_GATEWAY_SSH_GUARD": "1"}))
            self.assertTrue(mod.ssh_session_remedy() != mod.SSH_SESSION_REMEDY)

    def test_restart_under_ssh_on_windows_hands_off_to_gateway_task(self):
        """The caller already stopped the old gateway: over SSH the replacement comes from the
        scheduled task that owns the profile (desktop session), never an in-session daemon and
        never a silent outage."""
        mod = load_patched()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            _register_task_for(Path(td))
            rc = mod.start_detached_replacement(Path(td))
        self.assertEqual(rc, 0)
        self.assertEqual(CALLS, [], "no daemon may be spawned inside the SSH session")
        self.assertEqual(TASKS, [["Run", "/TN", _task_name_for(Path(td))]])
        self.assertEqual(TASK_STATE["ready_calls"], 1, "the handoff must confirm the gateway is up")

    def test_restart_under_ssh_fails_when_task_accepted_but_gateway_never_starts(self):
        """A successful schtasks /Run is not proof the gateway started: with no interactive logon
        the task is accepted and never runs, so the handoff must fail instead of claiming success."""
        mod = load_patched()
        TASK_STATE["ready"] = False
        out, err = io.StringIO(), io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(out), \
                contextlib.redirect_stderr(err):
            _register_task_for(Path(td))
            rc = mod.start_detached_replacement(Path(td))
        self.assertEqual(rc, 1)
        self.assertEqual(CALLS, [])
        self.assertEqual(TASKS, [["Run", "/TN", _task_name_for(Path(td))]])
        self.assertEqual(TASK_STATE["ready_calls"], 1)
        self.assertEqual(TASK_STATE["ready_home"], Path(td))
        self.assertNotIn("Started the gateway", out.getvalue())
        self.assertIn("Hermes_Gateway", err.getvalue())
        self.assertIn("ready", err.getvalue())

    def test_wait_for_gateway_task_ready_times_out_without_gateway(self):
        """The readiness poll is bounded: a gateway that never appears fails within the timeout."""
        mod = load_patched()
        TASK_STATE["ready"] = False
        gw = sys.modules["hermes_cli.gateway_windows"]
        del gw._wait_for_gateway_ready  # exercise the module's own bounded poll
        started = time.monotonic()
        ready = mod._wait_for_gateway_task_ready(gw, None, timeout_s=0.3, interval_s=0.05)
        elapsed = time.monotonic() - started
        self.assertFalse(ready)
        self.assertGreaterEqual(elapsed, 0.25)
        self.assertLess(elapsed, 2.0)

    def test_wait_for_gateway_task_ready_succeeds_when_gateway_appears(self):
        mod = load_patched()
        gw = sys.modules["hermes_cli.gateway_windows"]
        del gw._wait_for_gateway_ready  # exercise the module's own bounded poll
        polls = {"n": 0}

        def live(all_profiles=False, home=None, pid_filter=None):
            polls["n"] += 1
            return [424242] if polls["n"] >= 3 else []

        gw._live_gateway_pids = live
        self.assertTrue(mod._wait_for_gateway_task_ready(gw, None, timeout_s=2.0, interval_s=0.02))
        self.assertEqual(polls["n"], 3)

    def test_restart_under_ssh_fails_loudly_when_task_not_registered(self):
        mod = load_patched()
        TASK_STATE["registered"] = False
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            rc = mod.start_detached_replacement(Path(td))
        self.assertEqual(rc, 1)
        self.assertEqual(CALLS, [])
        self.assertEqual(TASKS, [])
        self.assertIn("ssh_session_refused", err.getvalue())
        self.assertIn("Hermes_Gateway", err.getvalue())

    def test_restart_under_ssh_fails_loudly_when_task_start_fails(self):
        mod = load_patched()
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            _register_task_for(Path(td))
            TASK_STATE.update({"code": 1, "err": "ERROR: Access is denied."})
            rc = mod.start_detached_replacement(Path(td))
        self.assertEqual(rc, 1)
        self.assertEqual(CALLS, [])
        self.assertEqual(TASKS, [["Run", "/TN", _task_name_for(Path(td))]])
        self.assertIn("Access is denied", err.getvalue())

    def test_restart_under_ssh_refuses_task_for_another_profile(self):
        """The requested profile's task exists but its launcher pins another profile home."""
        mod = load_patched()
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            requested = Path(td) / "requested"
            other = Path(td) / "other"
            _register_task_for(requested, launcher_home=other)
            rc = mod.start_detached_replacement(requested)
        self.assertEqual(rc, 1)
        self.assertEqual(CALLS, [])
        self.assertEqual(TASKS, [], "the wrong profile's gateway must never be started")
        self.assertIn("not the requested", err.getvalue())

    def test_restart_under_ssh_refuses_task_whose_launcher_selects_another_profile(self):
        mod = load_patched()
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            work = DEFAULT_ROOT / "profiles" / "work"
            _register_task_for(work, profile_arg="--profile other")
            rc = mod.start_detached_replacement(work)
        self.assertEqual(rc, 1)
        self.assertEqual(TASKS, [])
        self.assertIn("does not select profile work", err.getvalue())

    def test_restart_under_ssh_named_profile_runs_matching_task(self):
        mod = load_patched()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            work = DEFAULT_ROOT / "profiles" / "work"
            _register_task_for(work, profile_arg="--profile work")
            rc = mod.start_detached_replacement(work)
        self.assertEqual(rc, 0)
        self.assertEqual(TASKS, [["Run", "/TN", "Hermes_Gateway_work"]])

    def test_restart_under_ssh_refuses_when_only_another_profiles_task_is_registered(self):
        mod = load_patched()
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            work = DEFAULT_ROOT / "profiles" / "work"
            _register_task_for(work, task_name="Hermes_Gateway_other",
                               profile_arg="--profile other")
            rc = mod.start_detached_replacement(work)
        self.assertEqual(rc, 1)
        self.assertEqual(TASKS, [])
        self.assertIn("Hermes_Gateway_work", err.getvalue())
        self.assertIn("not registered", err.getvalue())

    def test_restart_under_ssh_with_force_refuses_task_without_force(self):
        mod = load_patched()
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(err):
            _register_task_for(Path(td))
            rc = mod.start_detached_replacement(Path(td), force=True)
        self.assertEqual(rc, 1)
        self.assertEqual(TASKS, [], "--force must not be silently dropped")
        self.assertIn("--force", err.getvalue())

    def test_restart_under_ssh_with_force_runs_task_that_carries_force(self):
        mod = load_patched()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            _register_task_for(Path(td), force=True)
            rc = mod.start_detached_replacement(Path(td), force=True)
        self.assertEqual(rc, 0)
        self.assertEqual(TASKS, [["Run", "/TN", _task_name_for(Path(td))]])

    def test_verify_ssh_task_handoff_preflight(self):
        mod = load_patched()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22"}), clear=True):
            requested = Path(td) / "requested"
            other = Path(td) / "other"
            _register_task_for(requested, launcher_home=other)
            ok, detail = mod.verify_ssh_task_handoff(requested)
            self.assertFalse(ok)
            self.assertIn("not the requested", detail)
            _register_task_for(requested, force=True)
            ok, detail = mod.verify_ssh_task_handoff(requested, force=True)
            self.assertTrue(ok)
            self.assertEqual(detail, _task_name_for(requested))
            self.assertEqual(TASKS, [], "preflight must not start the task")
        with mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, _clean_env(), clear=True):
            ok, _ = mod.verify_ssh_task_handoff(Path(td))
            self.assertTrue(ok)

    def test_restart_without_ssh_still_spawns(self):
        """An interactive user-session restart keeps the old detached spawn path."""
        mod = load_patched()
        mod._windows_ancestor_names = lambda limit=8: ("explorer.exe", "svchost.exe")
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(os.environ, _clean_env({"HERMES_HOME": td}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = mod.start_detached_replacement(Path(td))
        self.assertEqual(rc, 0)
        self.assertEqual(len(CALLS), 1)
        self.assertIn("gateway", CALLS[0]["command"])
        self.assertEqual(TASKS, [])

    def test_non_windows_opt_in_restart_still_spawns(self):
        """The opt-in flag guards auto-start only: on POSIX a restart over SSH keeps the old
        spawn path, because a detached daemon survives logout and the old owner is stopped."""
        mod = load_patched()
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.object(sys, "platform", "linux"), \
                mock.patch.dict(os.environ, _clean_env(
                    {"SSH_CONNECTION": "10.0.0.1 5000 10.0.0.2 22",
                     "HERMES_GATEWAY_SSH_GUARD": "1", "HERMES_HOME": td}), clear=True), \
                contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            rc = mod.start_detached_replacement(Path(td))
        self.assertEqual(rc, 0)
        self.assertEqual(len(CALLS), 1)
        self.assertEqual(TASKS, [])

    def test_user_session_spawn_is_allowed(self):
        mod = load_patched(spawn_impl=None)
        # Simulate an interactive user session: no SSH markers, no sshd ancestor.
        mod._windows_ancestor_names = lambda limit=8: ("explorer.exe", "svchost.exe")
        with tempfile.TemporaryDirectory() as td, \
                mock.patch.dict(os.environ, _clean_env({"HERMES_HOME": td}), clear=True):
            child = mod.spawn_unmanaged_gateway(Path(td), deadline=time.monotonic() + 5,
                                                idle_exit=True, sessions_only=True)
        self.assertIsInstance(child, _FakeProc)
        self.assertEqual(len(CALLS), 1)
        call = CALLS[0]
        self.assertIn("gateway", call["command"])
        self.assertIn("--idle-exit", call["command"])
        self.assertNotIn("SSH_CONNECTION", call["env"])
        self.assertEqual(call["detach_kwargs"].get("creationflags"), DETACH_FLAGS | BREAKAWAY)

    @unittest.skipUnless(_WINDOWS, "detached child liveness is checked with Win32 APIs")
    def test_user_session_gateway_stays_alive_after_launcher_exits(self):
        """A user-session gateway spawned by a client outlives that client and keeps running."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
            root = Path(td) / "root"
            pkg = root / "hermes_cli"
            pkg.mkdir(parents=True)
            (pkg / "__init__.py").write_text("", encoding="utf-8")
            # Fake `hermes_cli.main` standing in for the gateway daemon: sleeps until killed.
            (pkg / "main.py").write_text(
                "import time, sys\n"
                "from pathlib import Path\n"
                "Path(sys.argv[0]).with_suffix('.started').write_text(str(__import__('os').getpid()))\n"
                "time.sleep(120)\n", encoding="utf-8")
            pid_file = Path(td) / "child.pid"
            launcher = Path(td) / "launcher.py"
            launcher.write_text(f'''
import os, sys
from pathlib import Path
sys.path.insert(0, {str(HERE)!r})
import test_ssh_session_gateway_guard as t
import subprocess

def real_spawn(command, cwd=None, env=None, stdio=None, detach_kwargs=None,
               fallback_flags=None, on_fallback=None):
    kwargs = {{"cwd": cwd, "env": env, "stdin": subprocess.DEVNULL,
              "stdout": stdio, "stderr": stdio}}
    flags = (detach_kwargs or {{}}).get("creationflags", 0)
    try:
        return subprocess.Popen(command, creationflags=flags, **kwargs)
    except OSError:
        if on_fallback:
            on_fallback()
        return subprocess.Popen(command, creationflags=fallback_flags, **kwargs)

mod = t.load_patched(real_spawn)
mod.project_root_str = lambda: {str(root)!r}
mod._windows_ancestor_names = lambda limit=8: ("explorer.exe",)
os.environ["PYTHONPATH"] = {str(root)!r}
for k in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
    os.environ.pop(k, None)
child = mod.spawn_unmanaged_gateway(Path({str(root)!r}), deadline=__import__("time").monotonic() + 5)
Path({str(pid_file)!r}).write_text(str(child.pid))
''', encoding="utf-8")
            env = _clean_env({"PYTHONPATH": str(root)})
            proc = subprocess.run([sys.executable, str(launcher)], env=env, cwd=td,
                                  capture_output=True, text=True, timeout=60)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            pid = int(pid_file.read_text().strip())
            try:
                time.sleep(0.8)
                self.assertTrue(_pid_alive(pid), "user-session gateway child died with its launcher")
            finally:
                _kill_pid(pid)
                for _ in range(20):
                    if not _pid_alive(pid):
                        break
                    time.sleep(0.1)


if _WINDOWS:
    import ctypes
    from ctypes import wintypes

    _K32 = ctypes.WinDLL("kernel32", use_last_error=True)

    def _pid_alive(pid: int) -> bool:
        _K32.OpenProcess.restype = wintypes.HANDLE
        _K32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        _K32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        _K32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = _K32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(_K32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            _K32.CloseHandle(handle)

    def _kill_pid(pid: int) -> None:
        _K32.OpenProcess.restype = wintypes.HANDLE
        _K32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        _K32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = _K32.OpenProcess(0x0001, False, pid)  # PROCESS_TERMINATE
        if handle:
            try:
                _K32.TerminateProcess(handle, 1)
            finally:
                _K32.CloseHandle(handle)


if __name__ == "__main__":
    unittest.main(verbosity=2)
