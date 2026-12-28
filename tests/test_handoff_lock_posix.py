#!/usr/bin/env python3
"""handoff.py file lock: works off Windows and never crashes without msvcrt.

Bug: handoff_lock() imported msvcrt unconditionally and caught only OSError. On Linux or macOS
`import msvcrt` raises ModuleNotFoundError, so every handoff crashed before writing its
instruction file, and a platform without msvcrt had no lock path at all.

Run from the repo root:
    python -m unittest tests.test_handoff_lock_posix -v
"""
import builtins
import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("handoff_under_test", str(ROOT / "orchestrator" / "handoff.py"))
handoff = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(handoff)


class FakeFcntl:
    LOCK_EX = 2

    def __init__(self):
        self.calls = []

    def flock(self, fd, op):
        self.calls.append((fd, op))


class HandoffLockTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.od = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_posix_branch_uses_flock_and_never_imports_msvcrt(self):
        fake = FakeFcntl()
        real_import = builtins.__import__

        def no_msvcrt(name, *a, **k):
            if name == "msvcrt":
                raise AssertionError("msvcrt must not be imported on a posix platform")
            return real_import(name, *a, **k)

        p = self.od / "handoff.lock"
        with open(p, "a+") as fh, mock.patch.object(builtins, "__import__", side_effect=no_msvcrt):
            handoff._lock_file(fh, platform="posix", fcntl_mod=fake)
            self.assertEqual(fake.calls, [(fh.fileno(), FakeFcntl.LOCK_EX)])

    def test_posix_branch_imports_fcntl_when_not_injected(self):
        fake = FakeFcntl()
        real_import = builtins.__import__

        def fake_import(name, *a, **k):
            if name == "fcntl":
                return fake
            return real_import(name, *a, **k)

        p = self.od / "handoff.lock"
        with open(p, "a+") as fh, mock.patch.object(builtins, "__import__", side_effect=fake_import):
            handoff._lock_file(fh, platform="posix")
            self.assertEqual(len(fake.calls), 1)

    def test_windows_branch_uses_msvcrt_on_this_host(self):
        if os.name != "nt":
            self.skipTest("msvcrt path runs on Windows only")
        p = self.od / "handoff.lock"
        with open(p, "a+") as fh:
            handoff._lock_file(fh, platform="nt")  # real msvcrt lock, released when fh closes
            self.assertEqual(fh.tell(), 0)

    def test_handoff_lock_returns_a_handle_on_this_platform(self):
        fh = handoff.handoff_lock(self.od)
        self.assertIsNotNone(fh)
        fh.close()
        self.assertTrue((self.od / "handoff.lock").exists())

    def test_missing_lock_module_returns_none_and_closes_the_file(self):
        with mock.patch.object(handoff, "_lock_file", side_effect=ImportError("no msvcrt")):
            self.assertIsNone(handoff.handoff_lock(self.od))
        # the handle was closed, so the lock file can be removed at once (Windows refuses while open)
        os.remove(self.od / "handoff.lock")

    def test_busy_lock_returns_none_and_closes_the_file(self):
        with mock.patch.object(handoff, "_lock_file", side_effect=OSError("locked")):
            self.assertIsNone(handoff.handoff_lock(self.od))
        os.remove(self.od / "handoff.lock")

    def test_main_writes_a_handoff_instruction_file_with_no_kick(self):
        import json
        argv = ["handoff.py", "--root", str(self.od), "--goal", "fix the wake note", "--no-kick"]
        out = []
        with mock.patch.object(handoff.sys, "argv", argv), mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(str(x) for x in a))):
            rc = handoff.main()
        self.assertEqual(rc, 0)
        res = json.loads(out[-1])
        self.assertTrue(res["ok"])
        written = list((self.od / "orchestrator" / "inbox").glob("W-*.json"))
        self.assertEqual(len(written), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
