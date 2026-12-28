#!/usr/bin/env python3
"""Regression test: the gateway still starts when Windows denies job-object breakaway.

Simulates CreateProcess refusing CREATE_BREAKAWAY_FROM_JOB with WinError 5 inside
spawn_unmanaged_gateway() and proves the fallback spawn without breakaway is used
and the gateway process is returned. Stdlib only; runs without hermes installed.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / "gateway_runtime_start.py"
BREAKAWAY_FLAG = 0x01000000
FALLBACK_FLAGS = 0x00000200


class RuntimeStartError(Exception):
    def __init__(self, reason: str, detail: str | None = None):
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


class FakeProc:
    pid = 424242


def _mod(name: str, **attrs) -> types.ModuleType:
    m = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(m, k, v)
    return m


def build_stubs(*, with_helper: bool = True) -> dict[str, types.ModuleType]:
    stubs: dict[str, types.ModuleType] = {}
    pkg_names = ["hermes_cli", "gateway", "terminal_backends"]
    for name in pkg_names:
        pkg = types.ModuleType(name)
        pkg.__path__ = []
        stubs[name] = pkg
    compat_attrs = dict(
        _WINDOWS_GATEWAY_BREAKAWAY_ENV="_HERMES_GATEWAY_BREAKAWAY",
        windows_detach_popen_kwargs=lambda: {"creationflags": BREAKAWAY_FLAG},
        reap_in_background=lambda _proc: None,
    )
    if with_helper:
        compat_attrs["windows_detach_flags_without_breakaway"] = lambda: FALLBACK_FLAGS
    else:
        compat_attrs["windows_detach_popen_kwargs"] = lambda: {
            "creationflags": BREAKAWAY_FLAG | FALLBACK_FLAGS
        }
    stubs["hermes_cli._subprocess_compat"] = _mod("hermes_cli._subprocess_compat", **compat_attrs)
    stubs["hermes_cli.gateway_launchd_runtime"] = _mod(
        "hermes_cli.gateway_launchd_runtime", GatewayJob=object, start_gateway_job=lambda *a, **k: None
    )
    stubs["hermes_cli.gateway_runtime_service"] = _mod(
        "hermes_cli.gateway_runtime_service", RuntimeStartError=RuntimeStartError,
        remaining=lambda _deadline: None,
    )
    stubs["hermes_cli._startup_fast"] = _mod(
        "hermes_cli._startup_fast", project_root_str=lambda: str(HERE)
    )
    stubs["hermes_cli.gateway"] = _mod(
        "hermes_cli.gateway", get_python_path=lambda: sys.executable
    )
    pm_pkg = types.ModuleType("pm")
    pm_pkg.__path__ = []
    stubs["pm"] = pm_pkg
    stubs["pm.environments"] = _mod(
        "pm.environments", named_install_state_dir=lambda: "test-install-state"
    )
    stubs["hermes_cli.gateway_windows"] = _mod(
        "hermes_cli.gateway_windows",
        windowless_gateway_restart_spec=lambda command: (command, None, {"WINDOWLESS": "1"}),
    )
    stubs["hermes_dir_acl"] = _mod(
        "hermes_dir_acl", TOKEN_ELEVATION_TYPE_DEFAULT=1,
        process_elevation_type=lambda: 1, process_is_elevated=lambda: False,
    )
    stubs["terminal_backends.local"] = _mod(
        "terminal_backends.local", gateway_child_env=lambda home, base=None: dict(base or {})
    )
    stubs["terminal_backends.local_env_policy"] = _mod(
        "terminal_backends.local_env_policy", carry_gateway_profile_pin=lambda _env: None
    )
    stubs["gateway.session_context"] = _mod("gateway.session_context", _VAR_MAP={})
    return stubs


def load_module(stubs: dict[str, types.ModuleType]):
    sys.modules.update(stubs)
    spec = importlib.util.spec_from_file_location("grs_breakaway_under_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


class BreakawayFallbackTest(unittest.TestCase):
    def _denied(self) -> PermissionError:
        exc = PermissionError(13, "Access is denied")
        exc.winerror = 5
        return exc

    def _run(self, platform: str, popen, *, with_helper: bool = True):
        stubs = build_stubs(with_helper=with_helper)
        self.last_stdio_log = None
        saved = {k: sys.modules.get(k) for k in stubs}
        try:
            module = load_module(stubs)
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp) / "home"
                home.mkdir()
                calls: list[dict] = []

                def fake_popen(argv, **kwargs):
                    calls.append({
                        "argv": list(argv),
                        "kwargs": dict(kwargs),
                        "env": dict(kwargs.get("env") or {}),
                    })
                    return popen(argv, kwargs)

                with mock.patch.object(sys, "platform", platform), \
                        mock.patch.object(module.subprocess, "Popen", side_effect=fake_popen):
                    try:
                        result = module.spawn_unmanaged_gateway(home, deadline=100.0)
                        error = None
                    except RuntimeStartError as exc:
                        result, error = None, exc
                log_file = home / "logs" / "gateway-stdio.log"
                self.last_stdio_log = (
                    log_file.read_text(encoding="utf-8", errors="replace") if log_file.exists() else None
                )
        finally:
            for k, old in saved.items():
                if old is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = old
        return result, error, calls

    def test_breakaway_denied_falls_back_and_starts(self):
        def popen(_argv, kwargs):
            flags = kwargs.get("creationflags", 0)
            if flags & BREAKAWAY_FLAG:
                raise self._denied()
            return FakeProc()

        result, error, calls = self._run("win32", popen)
        self.assertIsNone(error)
        self.assertIsInstance(result, FakeProc)
        self.assertEqual(len(calls), 2)
        self.assertTrue(calls[0]["kwargs"]["creationflags"] & BREAKAWAY_FLAG)
        second = calls[1]["kwargs"]["creationflags"]
        self.assertFalse(second & BREAKAWAY_FLAG)
        self.assertEqual(second, FALLBACK_FLAGS)
        self.assertEqual(calls[0]["env"]["_HERMES_GATEWAY_BREAKAWAY"], "1")
        self.assertEqual(calls[1]["env"]["_HERMES_GATEWAY_BREAKAWAY"], "0")
        self.assertIn("gateway", calls[1]["argv"])
        self.assertIn("run", calls[1]["argv"])

    def test_breakaway_and_fallback_denied_raises(self):
        def popen(_argv, _kwargs):
            raise self._denied()

        _result, error, calls = self._run("win32", popen)
        self.assertIsNotNone(error)
        self.assertEqual(error.reason, "windows_breakaway_unavailable")
        self.assertIn("breakaway refused", error.detail or "")
        self.assertIn("WinError 5", error.detail or "")
        self.assertIn("retry without breakaway also failed", error.detail or "")
        self.assertIsInstance(error.__cause__, PermissionError)
        self.assertEqual(len(calls), 2)

    def test_windows_non_access_denied_error_raises_spawn_failed_without_retry(self):
        def popen(_argv, _kwargs):
            exc = FileNotFoundError(2, "The system cannot find the file specified")
            exc.winerror = 2
            raise exc

        _result, error, calls = self._run("win32", popen)
        self.assertIsNotNone(error)
        self.assertEqual(error.reason, "spawn_failed")
        self.assertIn("WinError 2", error.detail or "")
        self.assertEqual(len(calls), 1)

    def test_helper_missing_imports_and_strips_breakaway_from_normal_flags(self):
        def popen(_argv, kwargs):
            flags = kwargs.get("creationflags", 0)
            if flags & BREAKAWAY_FLAG:
                raise self._denied()
            return FakeProc()

        result, error, calls = self._run("win32", popen, with_helper=False)
        self.assertIsNone(error)
        self.assertIsInstance(result, FakeProc)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1]["kwargs"]["creationflags"], FALLBACK_FLAGS & ~BREAKAWAY_FLAG)

    def test_first_spawn_success_does_not_retry(self):
        result, error, calls = self._run("win32", lambda _argv, _kwargs: FakeProc())
        self.assertIsNone(error)
        self.assertIsInstance(result, FakeProc)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["kwargs"]["creationflags"], BREAKAWAY_FLAG)
        self.assertEqual(calls[0]["env"]["_HERMES_GATEWAY_BREAKAWAY"], "1")
        self.assertNotIn("kill-on-close", self.last_stdio_log or "")

    def test_breakaway_fallback_warns_on_stderr_and_stdio_log(self):
        def popen(_argv, kwargs):
            flags = kwargs.get("creationflags", 0)
            if flags & BREAKAWAY_FLAG:
                raise self._denied()
            return FakeProc()

        buf = io.StringIO()
        with contextlib.redirect_stderr(buf):
            result, error, calls = self._run("win32", popen)
        self.assertIsNone(error)
        self.assertIsInstance(result, FakeProc)
        self.assertEqual(len(calls), 2)
        stderr_text = buf.getvalue()
        self.assertIn("inside the parent's job object", stderr_text)
        self.assertIn("kill-on-close", stderr_text)
        self.assertIn("may die when the job ends", stderr_text)
        self.assertIsNotNone(self.last_stdio_log)
        self.assertIn("inside the parent's job object", self.last_stdio_log)
        self.assertIn("kill-on-close", self.last_stdio_log)
        self.assertIn("may die when the job ends", self.last_stdio_log)

    @unittest.skipUnless(sys.platform == "win32", "inherited log handle behavior is Windows-specific")
    def test_fallback_warning_survives_real_child_writes_to_inherited_log(self):
        """A real child that inherits the stdio log handle and writes output cannot overwrite the warning."""
        stubs = build_stubs()
        saved = {k: sys.modules.get(k) for k in stubs}
        real_popen = subprocess.Popen
        try:
            module = load_module(stubs)
            with tempfile.TemporaryDirectory() as tmp:
                home = Path(tmp) / "home"
                home.mkdir()
                calls: list[list[str]] = []
                child_argv = [
                    sys.executable, "-c",
                    "import sys; sys.stdout.write('CHILD-STDOUT-LINE\\n'); sys.stdout.flush(); "
                    "sys.stderr.write('CHILD-STDERR-LINE\\n'); sys.stderr.flush()",
                ]

                def fake_popen(argv, **kwargs):
                    calls.append(list(argv))
                    if kwargs.get("creationflags", 0) & BREAKAWAY_FLAG:
                        raise self._denied()
                    return real_popen(child_argv, **{**kwargs, "creationflags": 0})

                buf = io.StringIO()
                with mock.patch.object(sys, "platform", "win32"), \
                        mock.patch.object(module.subprocess, "Popen", side_effect=fake_popen), \
                        contextlib.redirect_stderr(buf):
                    result = module.spawn_unmanaged_gateway(home, deadline=100.0)
                self.assertEqual(len(calls), 2)
                result.wait(timeout=30)
                log_text = (home / "logs" / "gateway-stdio.log").read_text(encoding="utf-8", errors="replace")
        finally:
            for k, old in saved.items():
                if old is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = old
        self.assertIn("inside the parent's job object", buf.getvalue())
        self.assertIn("kill-on-close", buf.getvalue())
        self.assertIn("inside the parent's job object", log_text)
        self.assertIn("kill-on-close", log_text)
        self.assertIn("CHILD-STDOUT-LINE", log_text)
        self.assertIn("CHILD-STDERR-LINE", log_text)
        self.assertLess(log_text.index("inside the parent's job object"), log_text.index("CHILD-STDOUT-LINE"))

    def test_non_windows_failure_raises_spawn_failed(self):
        def popen(_argv, _kwargs):
            raise OSError(2, "No such file or directory")

        _result, error, calls = self._run("linux", popen)
        self.assertIsNotNone(error)
        self.assertEqual(error.reason, "spawn_failed")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
