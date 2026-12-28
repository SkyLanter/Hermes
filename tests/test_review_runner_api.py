"""The orchestrator expects review_runner.busy/unsupported/launch (PR #2 review defect)."""
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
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
                out = rr.launch(od, plan, {})
                self.assertEqual(out, od / "reviews" / "W-TEST-r2-a1.json")
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][3], out)
                self.assertIsInstance(calls[0][2], dict)
        finally:
            rr.start = old


if __name__ == "__main__":
    unittest.main(verbosity=2)
