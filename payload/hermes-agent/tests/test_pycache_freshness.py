"""Tests for tools/pycache_freshness.py: stale unchecked-hash .pyc detection and removal."""
import importlib.util
import os
import py_compile
import sys
import tempfile
import unittest
from pathlib import Path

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


if __name__ == "__main__":
    unittest.main()
