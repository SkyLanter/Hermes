"""Regression tests for the Windows SSH/session-0 gateway auto-start guard.

Run: python -m unittest discover -s patches/hermes-agent/ssh-session0-gateway-guard -p "test_*.py" -v
(or from this folder: python -m unittest test_gateway_session_guard -v)
"""
import contextlib
import importlib.util
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import gateway_session_guard as g


class GuardPolicyTests(unittest.TestCase):
    def test_ssh_markers_refused_on_windows(self):
        for marker in ("SSH_CONNECTION", "SSH_CLIENT", "SSH_TTY"):
            with self.subTest(marker=marker):
                reason, detail = g.assess_gateway_start(
                    env={marker: "x"}, platform="win32", session_id=1, ancestor_probe=lambda: ())
                self.assertEqual(reason, g.REASON_SSH_SESSION)
                self.assertIn("gateway_other_session", detail)

    def test_sshd_ancestor_refused_without_env_markers(self):
        reason, _ = g.assess_gateway_start(
            env={}, platform="win32", session_id=1,
            ancestor_probe=lambda: ("explorer.exe", "sshd-session.exe", "sshd.exe"))
        self.assertEqual(reason, g.REASON_SSH_SESSION)

    def test_windows_session_zero_refused(self):
        reason, detail = g.assess_gateway_start(
            env={}, platform="win32", session_id=0, ancestor_probe=lambda: ())
        self.assertEqual(reason, g.REASON_BACKGROUND_SESSION)
        self.assertIn("session 0", detail)

    def test_normal_desktop_session_allowed(self):
        reason, detail = g.assess_gateway_start(
            env={}, platform="win32", session_id=1, ancestor_probe=lambda: ("explorer.exe",))
        self.assertIsNone(reason)
        self.assertIsNone(detail)

    def test_non_windows_ssh_login_allowed(self):
        reason, _ = g.assess_gateway_start(env={"SSH_CONNECTION": "x"}, platform="linux",
                                           session_id=None, ancestor_probe=lambda: ())
        self.assertIsNone(reason)

    def test_ssh_session_markers_helper(self):
        self.assertEqual(g.ssh_session_markers({"SSH_CLIENT": "a", "PATH": "x"}), ("SSH_CLIENT",))
        self.assertEqual(g.ssh_session_markers({}), ())


class _FakeRuntimeStartError(Exception):
    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


@contextlib.contextmanager
def _patched_runtime_start(spawn_calls):
    """Import the patched gateway_runtime_start.py with stubbed hermes_cli deps.

    Every stub module lives only inside ``mock.patch.dict(sys.modules, ...)`` so hermes_cli,
    hermes_dir_acl and the loaded module are removed/restored when the context exits.
    """
    def mod(name, **attrs):
        m = types.ModuleType(name)
        for k, v in attrs.items():
            setattr(m, k, v)
        return m

    pkg = mod("hermes_cli")
    pkg.__path__ = []
    mods = {
        "hermes_cli": pkg,
        "hermes_cli._subprocess_compat": mod(
            "hermes_cli._subprocess_compat",
            _WINDOWS_GATEWAY_BREAKAWAY_ENV="HERMES_WINDOWS_BREAKAWAY",
            windows_detach_flags_without_breakaway=lambda: {"flags": 0},
            windows_detach_popen_kwargs=lambda: {"detach": True},
            reap_in_background=lambda proc: None),
        "hermes_cli.gateway_launchd_runtime": mod(
            "hermes_cli.gateway_launchd_runtime", GatewayJob=object,
            start_gateway_job=lambda *a, **k: None),
        "hermes_cli.gateway_runtime_service": mod(
            "hermes_cli.gateway_runtime_service", RuntimeStartError=_FakeRuntimeStartError,
            remaining=lambda deadline: None),
        "hermes_cli._spawn_fallback": mod(
            "hermes_cli._spawn_fallback",
            spawn_detached_with_fallback=lambda *a, **k: spawn_calls.append((a, k))),
        "hermes_cli._startup_fast": mod(
            "hermes_cli._startup_fast", project_root_str=lambda: str(HERE)),
        "hermes_dir_acl": mod(
            "hermes_dir_acl", TOKEN_ELEVATION_TYPE_DEFAULT=1,
            process_elevation_type=lambda: 2, process_is_elevated=lambda: False),
    }
    target = HERE / "gateway_runtime_start.py"
    if not target.is_file():
        target = HERE / "hermes_cli" / "gateway_runtime_start.py"
    with mock.patch.dict(sys.modules, mods):
        spec = importlib.util.spec_from_file_location(
            "hermes_cli.gateway_runtime_start", str(target))
        module = importlib.util.module_from_spec(spec)
        sys.modules["hermes_cli.gateway_runtime_start"] = module
        spec.loader.exec_module(module)
        yield module


class PatchedSpawnWiringTests(unittest.TestCase):
    def setUp(self):
        self._platform = sys.platform
        self._env = dict(os.environ)
        for k in g.SSH_SESSION_ENV_MARKERS:
            os.environ.pop(k, None)
        anc_patch = mock.patch.object(g, "_windows_ancestor_names", lambda limit=8: ())
        anc_patch.start()
        self.addCleanup(anc_patch.stop)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)

    def test_spawn_refused_under_ssh_marker_before_any_popen(self):
        calls = []
        with mock.patch.object(sys, "platform", "win32"), _patched_runtime_start(calls) as mod:
            os.environ["SSH_CONNECTION"] = "127.0.0.1 1 127.0.0.1 22"
            with self.assertRaises(_FakeRuntimeStartError) as cm:
                mod.spawn_unmanaged_gateway(HERE, deadline=0, idle_exit=True, sessions_only=True)
        self.assertEqual(cm.exception.reason, "ssh_session_refused")
        self.assertEqual(calls, [])
        self.assertEqual(sys.platform, self._platform)
        self.assertNotIn("hermes_cli", sys.modules)
        self.assertNotIn("hermes_dir_acl", sys.modules)

    def test_spawn_refused_in_windows_session_zero(self):
        calls = []
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(g, "windows_session_id", lambda pid=None: 0), \
                _patched_runtime_start(calls) as mod:
            with self.assertRaises(_FakeRuntimeStartError) as cm:
                mod.spawn_unmanaged_gateway(HERE, deadline=0, idle_exit=True, sessions_only=True)
        self.assertEqual(cm.exception.reason, "background_session_refused")
        self.assertEqual(calls, [])
        self.assertNotIn("hermes_dir_acl", sys.modules)


class RefusedRestartGuardTests(unittest.TestCase):
    """A restart refused by the session guard must leave the running gateway owner alone."""

    def setUp(self):
        self._platform = sys.platform
        self._env = dict(os.environ)
        for k in g.SSH_SESSION_ENV_MARKERS:
            os.environ.pop(k, None)
        anc_patch = mock.patch.object(g, "_windows_ancestor_names", lambda limit=8: ())
        anc_patch.start()
        self.addCleanup(anc_patch.stop)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._env)

    def _run_restart(self, events):
        def stop_owner():
            events.append("stop")

        def after_stop():
            events.append("after")

        def start_replacement():
            events.append("start")
            return 0

        with _patched_runtime_start([]) as mod:
            return mod.guarded_stop_then_replace(
                stop_owner=stop_owner, after_stop=after_stop,
                start_replacement=start_replacement)

    def test_refused_restart_over_ssh_does_not_stop_owner(self):
        events = []
        with mock.patch.object(sys, "platform", "win32"):
            os.environ["SSH_CONNECTION"] = "127.0.0.1 1 127.0.0.1 22"
            code = self._run_restart(events)
        self.assertEqual(code, 1)
        self.assertEqual(events, [])

    def test_refused_restart_in_session_zero_does_not_stop_owner(self):
        events = []
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(g, "windows_session_id", lambda pid=None: 0):
            code = self._run_restart(events)
        self.assertEqual(code, 1)
        self.assertEqual(events, [])

    def test_allowed_restart_stops_then_starts(self):
        events = []
        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.object(g, "windows_session_id", lambda pid=None: 1):
            code = self._run_restart(events)
        self.assertEqual(code, 0)
        self.assertEqual(events, ["stop", "after", "start"])


if __name__ == "__main__":
    unittest.main()
