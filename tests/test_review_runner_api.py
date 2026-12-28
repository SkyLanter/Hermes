#!/usr/bin/env python3
"""Tests for the review_runner API the orchestrator advance() loop calls (PR #2 Opus FAIL fix).

Run from the repo root:
    python tests/test_review_runner_api.py
"""
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH = ROOT / "orchestrator"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))
spec = importlib.util.spec_from_file_location("review_runner_api", str(ORCH / "review_runner.py"))
rr = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rr)


class TestReviewRunnerApi(unittest.TestCase):
    def test_api_exists(self):
        for name in ("busy", "unsupported", "launch"):
            self.assertTrue(callable(getattr(rr, name, None)), f"review_runner.{name} missing")

    def test_busy_detects_in_flight_marker(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self.assertFalse(rr.busy(d))
            self.assertFalse(rr.busy(d / "missing"))
            (d / "stem.out.json").write_text("{}", encoding="utf-8")
            self.assertFalse(rr.busy(d), "a finished output is not busy")
            (d / "stem.out.tmp").write_text("{}", encoding="utf-8")
            self.assertTrue(rr.busy(d))

    def test_unsupported_accepts_entry_and_bundle(self):
        bad = {"name": "opus", "provider": "custom:openkodo", "model": "claude-opus-5-6", "cli": "x"}
        self.assertTrue(rr.unsupported(bad))
        self.assertTrue(rr.unsupported({"enabled": True, "reviewers": [bad]}))
        good = {"name": "opus", "provider": "claude-cli", "model": "opus-5.6", "cli": rr.reviewer_slot.CLAUDE_EXE}
        self.assertIsNone(rr.unsupported(good))

    def test_launch_disabled_does_nothing(self):
        called = []
        out = rr.launch(Path(tempfile.gettempdir()), {"stem": "x"},
                        settings={"enabled": False}, starter=lambda *a: called.append(a))
        self.assertIsNone(out)
        self.assertEqual(called, [])

    def test_launch_enabled_starts_runner(self):
        with tempfile.TemporaryDirectory() as t:
            od = Path(t)
            called = []

            def starter(root, plan, settings, out_path):
                called.append((root, plan, settings, out_path))

            settings = {"enabled": True, "reviewers": [
                {"name": "opus", "provider": "claude-cli", "model": "opus-5.6", "cli": rr.reviewer_slot.CLAUDE_EXE}]}
            out = rr.launch(od, {"stem": "piece1"}, settings=settings, starter=starter)
            self.assertEqual(out, od / "reviews" / "piece1.out.json")
            self.assertEqual(len(called), 1)
            self.assertTrue((od / "reviews").is_dir())


if __name__ == "__main__":
    unittest.main(verbosity=2)
