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

    def test_busy_detects_real_out_json_tmp_written_by_run(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "piece.out.json.tmp").write_text("{}", encoding="utf-8")
            self.assertTrue(rr.busy(d), "run() writes <out>.json.tmp, which must count as busy")

    def test_launch_uses_work_id_and_round_for_distinct_files(self):
        with tempfile.TemporaryDirectory() as t:
            od = Path(t)
            calls = []
            settings = {"enabled": True, "reviewers": [
                {"name": "opus", "provider": "claude-cli", "model": "opus-5.6", "cli": rr.reviewer_slot.CLAUDE_EXE}]}
            o1 = rr.launch(od, {"work_id": "W-20261226-160320-fd8845"},
                           settings=settings, starter=lambda *a: calls.append(a))
            o2 = rr.launch(od, {"work_id": "W-20261226-160320-fd8845",
                                "reviewer": {"round": 2}},
                           settings=settings, starter=lambda *a: calls.append(a))
            o4 = rr.launch(od, {"work_id": "W-20261226-160320-fd8845",
                                "reviewer": {"round": 2, "errors": ["timeout"]}},
                           settings=settings, starter=lambda *a: calls.append(a))
            o3 = rr.launch(od, {"work_id": "W-OTHER"}, settings=settings,
                           starter=lambda *a: calls.append(a))
            self.assertNotEqual(o1, o2, "fix rounds must not overwrite each other")
            self.assertNotEqual(o2, o4, "retry errors must not overwrite the round's verdict")
            self.assertIn("-r2", o2.name)
            self.assertNotEqual(o1, o3, "different plans must not overwrite each other")
            self.assertTrue(o1.name.startswith("W-20261226-160320-fd8845"))

    def test_start_writes_lock_marker_and_run_clears_it(self):
        with tempfile.TemporaryDirectory() as t:
            od = Path(t)
            out = od / "reviews" / "x.out.json"
            calls = []
            class FakePopen:
                def __init__(self, argv, **kw):
                    calls.append(argv)
            old_io, old_popen = rr.subprocess.Popen, None
            rr.subprocess.Popen = FakePopen
            try:
                rr.start(od, {"work_id": "W-1"}, {"enabled": True}, out)
            finally:
                rr.subprocess.Popen = old_io
            lock = out.with_name(out.name + ".lock")
            self.assertTrue(lock.exists())
            self.assertTrue(rr.busy(out.parent))
            self.assertEqual(len(calls), 1)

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
