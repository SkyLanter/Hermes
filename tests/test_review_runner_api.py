#!/usr/bin/env python3
"""Tests for the review_runner API the orchestrator advance() loop calls (PR #2 Opus FAIL fix).

Run from the repo root:
    python tests/test_review_runner_api.py
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import types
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
                                "reviewer": {"round": 2, "errors": 0}},
                           settings=settings, starter=lambda *a: calls.append(a))
            o4 = rr.launch(od, {"work_id": "W-20261226-160320-fd8845",
                                "reviewer": {"round": 2, "errors": 1}},
                           settings=settings, starter=lambda *a: calls.append(a))
            o3 = rr.launch(od, {"work_id": "W-OTHER"}, settings=settings,
                           starter=lambda *a: calls.append(a))
            self.assertNotEqual(o1, o2, "fix rounds must not overwrite each other")
            self.assertNotEqual(o2, o4, "retry attempts must not overwrite the round's verdict")
            self.assertEqual(o1.name, "W-20261226-160320-fd8845-r1-a0.json")
            self.assertEqual(o2.name, "W-20261226-160320-fd8845-r2-a0.json")
            self.assertEqual(o4.name, "W-20261226-160320-fd8845-r2-a1.json")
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

    def test_stale_lock_is_ignored_but_fresh_lock_is_busy(self):
        import os
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            lock = d / "x.lock"
            lock.write_text("999999", encoding="utf-8")
            self.assertTrue(rr.busy(d))
            old = rr.time.time() - rr.LOCK_STALE_S - 10
            os.utime(lock, (old, old))
            self.assertFalse(rr.busy(d), "a stale lock must not block reviews forever")

    def test_run_removes_start_lock(self):
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            out = d / "reviews" / "W-1-r1-a0.json"
            out.parent.mkdir(parents=True)
            out.with_name(out.name + ".lock").write_text("123", encoding="utf-8")
            job = d / "job"
            job.mkdir()
            (job / "brief.md").write_text("title: x", encoding="utf-8")
            result = job / "result.md"
            result.write_text("Verdict: PASS", encoding="utf-8")
            plan_file = d / "plan.json"
            plan_file.write_text('{"work_id": "W-1", "results": ["%s"]}' % str(result).replace("\\", "/"), encoding="utf-8")
            settings_file = d / "settings.json"
            settings_file.write_text('{"enabled": true, "reviewers": [{"name": "ds", "provider": "custom:openkodo", "model": "deepseek-v4.1-flash-1214", "cli": "hermes"}]}', encoding="utf-8")
            class R:
                returncode = 0
                stdout = b"REVIEW: PASS\n"
                stderr = b""
            body = rr.run(plan_file, settings_file, out, runner=lambda *a, **k: R(), check_cli=False)
            self.assertEqual(body["status"], "ok")
            self.assertFalse(out.with_name(out.name + ".lock").exists(),
                             "run() must clear the start() lock when it finishes")

    def test_launch_enabled_starts_runner(self):
        with tempfile.TemporaryDirectory() as t:
            od = Path(t)
            called = []

            def starter(root, plan, settings, out_path):
                called.append((root, plan, settings, out_path))

            settings = {"enabled": True, "reviewers": [
                {"name": "opus", "provider": "claude-cli", "model": "opus-5.6", "cli": rr.reviewer_slot.CLAUDE_EXE}]}
            out = rr.launch(od, {"stem": "piece1"}, settings=settings, starter=starter)
            self.assertEqual(out, od / "reviews" / "piece1-r1-a0.json")
            self.assertEqual(len(called), 1)
            self.assertTrue((od / "reviews").is_dir())


sys.path.insert(0, str(ROOT / "orchestrator"))
import review_runner as rr
import reviewer_slot

CLAUDE = reviewer_slot.CLAUDE_EXE


class ReviewRunnerApi(unittest.TestCase):
    def test_module_exports_orchestrator_api(self):
        for name in ("busy", "unsupported", "launch"):
            self.assertTrue(callable(getattr(rr, name, None)), name)

    def test_busy_true_only_for_unfinished_fresh_plan(self):
        with tempfile.TemporaryDirectory() as d:
            rev = Path(d)
            self.assertFalse(rr.busy(rev))
            (rev / "W-1-r1-a0.plan").write_text("{}", encoding="utf-8")
            self.assertTrue(rr.busy(rev))
            (rev / "W-1-r1-a0.json").write_text("{}", encoding="utf-8")
            self.assertFalse(rr.busy(rev))
            old = rev / "W-2-r1-a0.plan"
            old.write_text("{}", encoding="utf-8")
            os.utime(old, (time.time() - rr.REVIEW_BUSY_TIMEOUT_S - 60,) * 2)
            self.assertFalse(rr.busy(rev))

    def test_unsupported_rejects_opus_on_openkodo_and_accepts_claude_cli(self):
        bad = {"name": "opus", "provider": "custom:openkodo", "model": "opus", "cli": "hermes"}
        self.assertTrue(rr.unsupported(bad))
        self.assertTrue(rr.unsupported({"reviewers": [bad]}))
        good = {"name": "opus", "provider": "claude-cli", "model": "opus", "cli": CLAUDE}
        self.assertIsNone(rr.unsupported(good))
        self.assertIsNone(rr.unsupported({"reviewers": [good]}))

    def test_launch_starts_detached_review_with_expected_out_path(self):
        calls = []
        old = rr.start
        rr.start = lambda root, plan, settings, out: calls.append((Path(root), plan, settings, Path(out)))
        try:
            with tempfile.TemporaryDirectory() as d:
                od = Path(d)
                (od / "reviewer.json").write_text(json.dumps(reviewer_slot.DEFAULT), encoding="utf-8")
                plan = {"work_id": "W-TEST", "reviewer": {"round": 2, "errors": 1}}
                settings = {"enabled": True, "reviewers": [
                    {"name": "opus", "provider": "claude-cli", "model": "opus-5.6", "cli": CLAUDE}]}
                out = rr.launch(od, plan, settings=settings)
                self.assertEqual(out, od / "reviews" / "W-TEST-r2-a1.json")
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][3], out)
                self.assertIsInstance(calls[0][2], dict)
        finally:
            rr.start = old



if __name__ == "__main__":
    unittest.main(verbosity=2)