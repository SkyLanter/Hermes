"""Tests for tools/pycache_freshness.py: stale unchecked-hash .pyc detection and removal."""
import importlib.util
import os
import py_compile
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import pycache_freshness as pf

UNCHECKED = py_compile.PycInvalidationMode.UNCHECKED_HASH


class PycacheFreshnessTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.pkg = self.root / "pkg"
        self.pkg.mkdir()
        self.src = self.pkg / "mod.py"
        self.src.write_text("VALUE = 1\n", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def _compile_unchecked(self):
        return Path(py_compile.compile(str(self.src), doraise=True, invalidation_mode=UNCHECKED))

    def test_fresh_unchecked_pyc_is_not_reported(self):
        self._compile_unchecked()
        self.assertEqual(pf.stale_trusted_pycs(self.root), [])

    def test_edited_source_under_unchecked_pyc_is_reported(self):
        pyc = self._compile_unchecked()
        self.src.write_text("VALUE = 2\n", encoding="utf-8")
        self.assertEqual(pf.stale_trusted_pycs(self.root), [(self.src, pyc)])

    def test_timestamp_pyc_edited_source_is_never_reported(self):
        py_compile.compile(str(self.src), doraise=True)  # timestamp-based
        self.src.write_text("VALUE = 2\n", encoding="utf-8")
        self.assertEqual(pf.stale_trusted_pycs(self.root), [])

    def test_main_delete_removes_stale_pyc_and_exits_zero(self):
        pyc = self._compile_unchecked()
        self.src.write_text("VALUE = 2\n", encoding="utf-8")
        self.assertEqual(pf.main([str(self.root)]), 1)
        self.assertEqual(pf.main([str(self.root), "--delete"]), 0)
        self.assertFalse(pyc.exists())
        self.assertEqual(pf.main([str(self.root)]), 0)

    def test_incompatible_magic_is_reported_not_flagged_or_deleted(self):
        pyc = self._compile_unchecked()
        data = bytearray(pyc.read_bytes())
        # Simulate a cache written by a different Python version.
        data[:4] = bytes([(b + 1) % 256 for b in importlib.util.MAGIC_NUMBER])
        pyc.write_bytes(bytes(data))
        self.src.write_text("VALUE = 2\n", encoding="utf-8")

        result = pf.scan(self.root)
        self.assertEqual(result.stale, [])
        self.assertEqual(result.incompatible, [pyc])
        self.assertEqual(result.failures, [])
        self.assertEqual(pf.main([str(self.root)]), 0)
        self.assertEqual(pf.main([str(self.root), "--delete"]), 0)
        self.assertTrue(pyc.exists())

    def test_missing_root_is_a_scan_failure(self):
        missing = self.root / "does-not-exist"
        result = pf.scan(missing)
        self.assertEqual(result.stale, [])
        self.assertTrue(result.failures)
        self.assertEqual(pf.main([str(missing)]), 1)

    def test_root_that_is_a_file_is_a_scan_failure(self):
        not_dir = self.root / "not-a-dir.txt"
        not_dir.write_text("x", encoding="utf-8")
        result = pf.scan(not_dir)
        self.assertTrue(result.failures)
        self.assertEqual(pf.main([str(not_dir)]), 1)

    def test_directory_traversal_failure_is_a_scan_failure(self):
        def fake_walk(path, onerror=None, **kwargs):
            if onerror is not None:
                onerror(PermissionError(13, "Permission denied", str(path)))
            return iter(())

        with mock.patch.object(pf.os, "walk", fake_walk):
            result = pf.scan(self.root)
            self.assertTrue(result.failures)
            self.assertEqual(pf.main([str(self.root)]), 1)

    def test_unreadable_pyc_is_a_scan_failure(self):
        pyc = self._compile_unchecked()
        self.src.write_text("VALUE = 2\n", encoding="utf-8")
        original = Path.read_bytes

        def fake_read_bytes(self):
            if self == pyc:
                raise PermissionError(13, "Permission denied", str(self))
            return original(self)

        with mock.patch.object(Path, "read_bytes", fake_read_bytes):
            result = pf.scan(self.root)
            self.assertEqual(result.stale, [])
            self.assertTrue(any(path == pyc for path, _msg in result.failures))
            self.assertEqual(pf.main([str(self.root)]), 1)

    def test_unreadable_source_is_a_scan_failure(self):
        pyc = self._compile_unchecked()
        self.src.write_text("VALUE = 2\n", encoding="utf-8")
        src = self.src
        original = Path.read_bytes

        def fake_read_bytes(self):
            if self == src:
                raise PermissionError(13, "Permission denied", str(self))
            return original(self)

        with mock.patch.object(Path, "read_bytes", fake_read_bytes):
            result = pf.scan(self.root)
            self.assertEqual(result.stale, [])
            self.assertTrue(any(path == src for path, _msg in result.failures))
            self.assertEqual(pf.main([str(self.root)]), 1)


if __name__ == "__main__":
    unittest.main()
