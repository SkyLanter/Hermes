"""Regression tests for the Windows job-object breakaway fallback (worker gateway start).

Reproduces the device-router failure: the job's Hermes CLI sits in a Windows Job Object
without JOB_OBJECT_LIMIT_BREAKAWAY_OK, so CreateProcess with CREATE_BREAKAWAY_FROM_JOB
raises WinError 5 (Access is denied). spawn_detached_with_fallback must retry the same
launch once without the breakaway bit and succeed, and spawn_unmanaged_gateway must
import cleanly and map a surviving WinError 5 to the breakaway reason.

Stdlib unittest, runs on any OS: the Windows-only collaborators are stubbed in
sys.modules and sys.platform is forced to "win32" for the gateway start tests.
"""
import importlib
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hermes_cli import _spawn_fallback as sf

CREATE_BREAKAWAY_FROM_JOB = 0x01000000
DETACH_FLAGS = 0x08000200 | CREATE_BREAKAWAY_FROM_JOB
FALLBACK_FLAGS = 0x08000200
BREAKAWAY_ENV = "HERMES_GATEWAY_BREAKAWAY"


def access_denied(winerror=5):
    exc = OSError("Access is denied" if winerror == 5 else "The system cannot find the file specified")
    exc.winerror = winerror
    return exc


class FakeSubprocess:
    DEVNULL = subprocess.DEVNULL

    def __init__(self, failures=0, winerror=5):
        self.failures = failures
        self.winerror = winerror
        self.calls = []

    def Popen(self, argv, **kwargs):
        self.calls.append({"argv": list(argv), **kwargs})
        if len(self.calls) <= self.failures:
            raise access_denied(self.winerror)
        return "CHILD"


class SpawnFallbackTest(unittest.TestCase):
    def setUp(self):
        self._orig = sf.subprocess
        self.env = {"HERMES_GATEWAY_BREAKAWAY": None}

    def tearDown(self):
        sf.subprocess = self._orig

    def _run(self, fake, on_fallback=None, platform="win32", parent_in_job=True,
             detach_kwargs=None):
        sf.subprocess = fake
        if detach_kwargs is None:
            detach_kwargs = {"creationflags": DETACH_FLAGS}
        return sf.spawn_detached_with_fallback(
            ["python.exe", "-m", "hermes_cli.main", "gateway", "run"],
            cwd="C:/root", env=self.env, stdio="LOG", detach_kwargs=detach_kwargs,
            fallback_flags=FALLBACK_FLAGS, on_fallback=on_fallback, platform=platform,
            parent_in_job=parent_in_job)

    def test_detached_launch_succeeds_first_time_without_retry(self):
        fake = FakeSubprocess(failures=0)
        called = []
        self.assertEqual(self._run(fake, on_fallback=lambda: called.append(1)), "CHILD")
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(fake.calls[0]["creationflags"], DETACH_FLAGS)
        self.assertEqual(called, [])

    def test_winerror_5_breakaway_refused_retries_without_breakaway(self):
        fake = FakeSubprocess(failures=1, winerror=5)

        def on_fallback():
            self.env["HERMES_GATEWAY_BREAKAWAY"] = "0"

        self.assertEqual(self._run(fake, on_fallback=on_fallback), "CHILD")
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(fake.calls[0]["creationflags"], DETACH_FLAGS)
        self.assertEqual(fake.calls[1]["creationflags"], FALLBACK_FLAGS)
        self.assertFalse(fake.calls[1]["creationflags"] & CREATE_BREAKAWAY_FROM_JOB)
        self.assertEqual(self.env["HERMES_GATEWAY_BREAKAWAY"], "0")
        # same argv and stdio on both attempts
        self.assertEqual(fake.calls[0]["argv"], fake.calls[1]["argv"])
        self.assertEqual(fake.calls[0]["stdout"], fake.calls[1]["stdout"])
        self.assertEqual(fake.calls[0]["stdin"], fake.calls[1]["stdin"])

    def test_other_oserror_is_not_retried(self):
        fake = FakeSubprocess(failures=1, winerror=2)
        called = []
        with self.assertRaises(OSError) as ctx:
            self._run(fake, on_fallback=lambda: called.append(1))
        self.assertEqual(ctx.exception.winerror, 2)
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(called, [])

    def test_fallback_failure_also_access_denied_propagates(self):
        fake = FakeSubprocess(failures=2, winerror=5)
        with self.assertRaises(OSError) as ctx:
            self._run(fake)
        self.assertEqual(ctx.exception.winerror, 5)
        self.assertEqual(len(fake.calls), 2)

    def test_non_windows_never_retries_on_access_denied(self):
        fake = FakeSubprocess(failures=1, winerror=5)
        with self.assertRaises(OSError):
            self._run(fake, platform="linux")
        self.assertEqual(len(fake.calls), 1)

    def test_retry_keeps_every_original_kwarg_except_creationflags(self):
        fake = FakeSubprocess(failures=1, winerror=5)
        startupinfo = object()
        original = {"creationflags": DETACH_FLAGS, "startupinfo": startupinfo,
                    "start_new_session": False}
        self.assertEqual(self._run(fake, detach_kwargs=original), "CHILD")
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(fake.calls[0]["creationflags"], DETACH_FLAGS)
        self.assertEqual(fake.calls[1]["creationflags"], FALLBACK_FLAGS)
        self.assertIs(fake.calls[1]["startupinfo"], startupinfo)
        self.assertEqual(fake.calls[1]["start_new_session"], False)
        # the caller's dict is not mutated
        self.assertEqual(original["creationflags"], DETACH_FLAGS)

    def test_access_denied_outside_a_job_object_keeps_raw_reason(self):
        fake = FakeSubprocess(failures=1, winerror=5)
        called = []
        with self.assertRaises(OSError) as ctx:
            self._run(fake, on_fallback=lambda: called.append(1), parent_in_job=False)
        self.assertEqual(ctx.exception.winerror, 5)
        self.assertEqual(str(ctx.exception), "Access is denied")
        self.assertEqual(len(fake.calls), 1)
        self.assertEqual(called, [])

    def test_reason_mapping_only_for_job_object_refusal(self):
        exc = access_denied(5)
        self.assertTrue(sf.is_job_object_breakaway_refusal(exc, parent_in_job=True))
        self.assertFalse(sf.is_job_object_breakaway_refusal(exc, parent_in_job=False))
        self.assertFalse(sf.is_job_object_breakaway_refusal(access_denied(2), parent_in_job=True))


class RuntimeStartErrorStub(Exception):
    def __init__(self, reason, detail=None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def _module(name, **attrs):
    mod = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(mod, key, value)
    return mod


class GatewayStartFallbackTest(unittest.TestCase):
    """Behavior test for spawn_unmanaged_gateway itself, with OS/Windows stubs.

    Imports hermes_cli.gateway_runtime_start for real (catches ImportError from a
    missing _subprocess_compat helper) and stubs its collaborators plus
    subprocess.Popen.
    """

    def setUp(self):
        self._saved_modules = {}
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.root = self.tmp / "root"
        self.root.mkdir()
        self.home = self.tmp / "profiles" / "test-profile"
        self.home.mkdir(parents=True)
        self.started = []

        def windows_detach_popen_kwargs():
            return {"creationflags": DETACH_FLAGS}

        def windows_detach_flags_without_breakaway():
            return FALLBACK_FLAGS

        def start_gateway_job(command, env=None, cwd=None, log_path=None, deadline=None):
            return None

        def gateway_child_env(home, base=None):
            env = dict(base or {})
            env["HERMES_HOME"] = str(home)
            return env

        def windowless_gateway_restart_spec(command):
            return list(command), None, {"HERMES_WINDOWS_WINDOWLESS": "1"}

        class GatewayJob:
            pass

        def reap(child):
            self.started.append(child)

        stubs = {
            "hermes_cli._subprocess_compat": _module(
                "hermes_cli._subprocess_compat",
                _WINDOWS_GATEWAY_BREAKAWAY_ENV=BREAKAWAY_ENV,
                windows_detach_popen_kwargs=windows_detach_popen_kwargs,
                windows_detach_flags_without_breakaway=windows_detach_flags_without_breakaway,
                reap_in_background=reap,
            ),
            "hermes_cli.gateway_launchd_runtime": _module(
                "hermes_cli.gateway_launchd_runtime",
                GatewayJob=GatewayJob, start_gateway_job=start_gateway_job),
            "hermes_cli.gateway_runtime_service": _module(
                "hermes_cli.gateway_runtime_service",
                RuntimeStartError=RuntimeStartErrorStub,
                remaining=lambda deadline: None),
            "hermes_cli._startup_fast": _module(
                "hermes_cli._startup_fast", project_root_str=lambda: str(self.root)),
            "hermes_cli.gateway_windows": _module(
                "hermes_cli.gateway_windows",
                windowless_gateway_restart_spec=windowless_gateway_restart_spec),
            "hermes_cli.gateway": _module(
                "hermes_cli.gateway", get_python_path=lambda: sys.executable),
            "pm": _module("pm", __path__=[]),
            "pm.environments": _module(
                "pm.environments", named_install_state_dir=lambda: "state",
                committed_venv_under=None, payload_venv=None),
            "hermes_dir_acl": _module(
                "hermes_dir_acl", TOKEN_ELEVATION_TYPE_DEFAULT=1,
                process_elevation_type=lambda: 1, process_is_elevated=lambda: False),
            "terminal_backends": _module("terminal_backends", __path__=[]),
            "terminal_backends.local": _module(
                "terminal_backends.local", gateway_child_env=gateway_child_env),
            "terminal_backends.local_env_policy": _module(
                "terminal_backends.local_env_policy",
                GATEWAY_PROFILE_PIN_ENV="HERMES_PROFILE_PIN",
                carry_gateway_profile_pin=lambda env: env),
            "gateway": _module("gateway", __path__=[]),
            "gateway.session_context": _module("gateway.session_context", _VAR_MAP={}),
        }
        stubs["terminal_backends"].local = stubs["terminal_backends.local"]
        stubs["terminal_backends"].local_env_policy = stubs["terminal_backends.local_env_policy"]
        stubs["gateway"].session_context = stubs["gateway.session_context"]

        for name in list(sys.modules):
            if name == "hermes_cli.gateway_runtime_start" or name in stubs:
                self._saved_modules[name] = sys.modules.pop(name)
        for name, mod in stubs.items():
            if name not in self._saved_modules:
                self._saved_modules[name] = None
            sys.modules[name] = mod
        sys.modules.pop("hermes_cli.gateway_runtime_start", None)
        try:
            self.grs = importlib.import_module("hermes_cli.gateway_runtime_start")
        except ImportError:
            # Do not leave a cached half-imported module behind for other tests.
            self._restore_modules()
            raise
        self.script = []
        self.popen = mock.Mock(side_effect=self._default_popen)
        self.popen.calls_kwargs = []
        self._patches = [
            mock.patch.object(subprocess, "Popen", self.popen),
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.object(sf, "process_in_job_object", lambda: True),
        ]
        for patcher in self._patches:
            patcher.start()

    def _default_popen(self, argv, **kwargs):
        self.popen.calls_kwargs.append((list(argv), kwargs))
        if self.script:
            next_result = self.script.pop(0)
            if isinstance(next_result, BaseException):
                raise next_result
            return next_result
        return "CHILD-PROC"

    def _restore_modules(self):
        name = "hermes_cli.gateway_runtime_start"
        sys.modules.pop(name, None)
        if self._saved_modules.get(name) is not None:
            sys.modules[name] = self._saved_modules[name]
        for key, value in self._saved_modules.items():
            if key == name:
                continue
            if value is None:
                sys.modules.pop(key, None)
            else:
                sys.modules[key] = value

    def tearDown(self):
        for patcher in reversed(self._patches):
            patcher.stop()
        self._restore_modules()
        self._tmp.cleanup()

    def _call(self):
        return self.grs.spawn_unmanaged_gateway(
            self.home, deadline=time.monotonic() + 30)

    def test_import_succeeds_and_exposes_spawn(self):
        self.assertTrue(callable(self.grs.spawn_unmanaged_gateway))

    def test_winerror_5_retries_without_breakaway_and_records_env(self):
        envs = []
        results = []

        def fake_popen(argv, **kwargs):
            envs.append(dict(kwargs["env"]))
            self.popen.calls_kwargs.append((list(argv), kwargs))
            if len(envs) == 1:
                raise access_denied(5)
            return "CHILD-PROC"

        self.popen.calls_kwargs = []
        self.popen.side_effect = fake_popen
        result = self._call()
        self.assertEqual(result, "CHILD-PROC")
        self.assertEqual(self.popen.call_count, 2)
        self.assertEqual(self.started, ["CHILD-PROC"])

        first_kwargs = self.popen.calls_kwargs[0][1]
        second_kwargs = self.popen.calls_kwargs[1][1]
        # First launch carries the breakaway detach flags and breakaway env marker.
        self.assertEqual(first_kwargs["creationflags"], DETACH_FLAGS)
        self.assertEqual(envs[0][BREAKAWAY_ENV], "1")
        # The retry dropped CREATE_BREAKAWAY_FROM_JOB and kept the rest of the detach flags.
        self.assertEqual(second_kwargs["creationflags"], FALLBACK_FLAGS)
        self.assertFalse(second_kwargs["creationflags"] & CREATE_BREAKAWAY_FROM_JOB)
        # The env handed to the retry records that the child stayed in the parent job.
        self.assertEqual(envs[1][BREAKAWAY_ENV], "0")
        self.assertEqual(self.popen.calls_kwargs[0][0], self.popen.calls_kwargs[1][0])
        self.assertIn("gateway", self.popen.calls_kwargs[0][0])
        self.assertIn("run", self.popen.calls_kwargs[0][0])

    def test_winerror_5_on_both_attempts_maps_to_breakaway_reason(self):
        self.popen.calls_kwargs = []
        self.script = [access_denied(5), access_denied(5)]
        with self.assertRaises(RuntimeStartErrorStub) as ctx:
            self._call()
        self.assertEqual(ctx.exception.reason, "windows_breakaway_unavailable")
        self.assertIn("WinError 5", ctx.exception.detail or "")
        self.assertEqual(self.popen.call_count, 2)
        self.assertEqual(self.popen.calls_kwargs[1][1]["creationflags"], FALLBACK_FLAGS)
        self.assertEqual(self.started, [])

    def test_winerror_5_outside_job_object_maps_to_spawn_failed_without_retry(self):
        with mock.patch.object(sf, "process_in_job_object", lambda: False):
            self.popen.calls_kwargs = []
            self.script = [access_denied(5), "UNUSED"]
            with self.assertRaises(RuntimeStartErrorStub) as ctx:
                self._call()
        self.assertEqual(ctx.exception.reason, "spawn_failed")
        self.assertIn("WinError 5", ctx.exception.detail or "")
        self.assertEqual(self.popen.call_count, 1)
        self.assertEqual(self.popen.calls_kwargs[0][1]["creationflags"], DETACH_FLAGS)
        self.assertEqual(self.started, [])

    def test_non_access_denied_error_maps_to_spawn_failed_without_retry(self):
        self.popen.calls_kwargs = []
        self.script = [access_denied(2), "UNUSED"]
        with self.assertRaises(RuntimeStartErrorStub) as ctx:
            self._call()
        self.assertEqual(ctx.exception.reason, "spawn_failed")
        self.assertIn("WinError 2", ctx.exception.detail or "")
        self.assertEqual(self.popen.call_count, 1)
        self.assertEqual(self.popen.calls_kwargs[0][1]["creationflags"], DETACH_FLAGS)


if __name__ == "__main__":
    unittest.main()
