"""Regression tests for the Windows job-object breakaway fallback (worker gateway start).

Reproduces the device-router failure: the job's Hermes CLI sits in a Windows Job Object
without JOB_OBJECT_LIMIT_BREAKAWAY_OK, so CreateProcess with CREATE_BREAKAWAY_FROM_JOB
raises WinError 5 (Access is denied). spawn_detached_with_fallback must retry the same
launch once without the breakaway bit and succeed. Stdlib unittest, runs on any OS.
"""
import os
import subprocess
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from hermes_cli import _spawn_fallback as sf

CREATE_BREAKAWAY_FROM_JOB = 0x01000000
DETACH_FLAGS = 0x08000200 | CREATE_BREAKAWAY_FROM_JOB
FALLBACK_FLAGS = 0x08000200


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

    def _run(self, fake, on_fallback=None, platform="win32"):
        sf.subprocess = fake
        return sf.spawn_detached_with_fallback(
            ["python.exe", "-m", "hermes_cli.main", "gateway", "run"],
            cwd="C:/root", env=self.env, stdio="LOG", detach_kwargs={"creationflags": DETACH_FLAGS},
            fallback_flags=FALLBACK_FLAGS, on_fallback=on_fallback, platform=platform)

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

    def test_reason_mapping_code_shape(self):
        """The caller maps a surviving WinError 5 to windows_breakaway_unavailable."""
        src = (Path(__file__).resolve().parents[1] / "hermes_cli" / "gateway_runtime_start.py").read_text(
            encoding="utf-8")
        self.assertIn('"windows_breakaway_unavailable"', src)
        self.assertIn("spawn_detached_with_fallback(", src)


if __name__ == "__main__":
    unittest.main()
