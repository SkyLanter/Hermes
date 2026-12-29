#!/usr/bin/env python3
"""Tests for the remaining PR #20 Opus FAIL fixes in orchestrator/workflow_auto.py."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "orchestrator") not in sys.path:
    sys.path.insert(0, str(ROOT / "orchestrator"))
import workflow_auto as W


SIG = {"reviewer": "Opus", "model": "claude-opus-5-6", "date": "2026-12-28 10:00 PT",
       "signed_off": "Opus", "verdict": "PASS",
       "commit": "abcdef1234567890abcdef1234567890abcdef12"}


class TestPR20Remaining(unittest.TestCase):
    def test_auto_review_records_completed_status_from_signature(self):
        st = {}
        prs = [{"number": 12, "state": "OPEN", "isDraft": False,
                "headRefOid": "abcdef1234567890abcdef1234567890abcdef12"}]
        q = W.auto_review(prs, st, lambda n, s: None, now=1000, sigs={"12": SIG})
        self.assertEqual(q, [])
        self.assertEqual(st["reviews"]["12"]["status"], "pass")

    def test_relaunch_accepts_is_failed_note(self):
        plan = {"work_id": "W-1", "state": "blocked", "note": "piece p1s1 is failed on NUC2"}
        self.assertIsNone(W.relaunch_block_reason(plan, {}, now=1000))

    def test_permanent_is_failed_notes_do_not_relaunch(self):
        # Permanent failures must match STICKY and must not match TRANSIENT.
        for note in ("build is failed", "review is failed", "tests are failed",
                     "compile is failed", "syntax is failed", "build is failed on NUC2",
                     "review is failed on PR 134"):
            self.assertTrue(W.STICKY.search(note), "STICKY must match: " + note)
            self.assertIsNone(W.TRANSIENT.search(note), "TRANSIENT must not match: " + note)
            plan = {"work_id": "W-P", "state": "blocked", "note": note}
            self.assertEqual(W.relaunch_block_reason(plan, {}, now=1000), "not transient", note)

    def test_worker_and_piece_is_failed_notes_still_relaunch(self):
        # Recognized worker/piece/job/task failure notes remain transient.
        for note in ("worker is failed", "piece p1s1 is failed on NUC2",
                     "piece p2s1 are failed", "subagent is failed",
                     "job is failed", "task is failed"):
            self.assertIsNone(W.STICKY.search(note), "STICKY must not match: " + note)
            self.assertTrue(W.TRANSIENT.search(note), "TRANSIENT must match: " + note)
            plan = {"work_id": "W-T", "state": "blocked", "note": note}
            self.assertIsNone(W.relaunch_block_reason(plan, {}, now=1000), note)

    def test_nested_restricted_host_blocks_relaunch(self):
        plan = {"work_id": "W-2", "state": "blocked", "note": "worker unreachable",
                "briefs": [{"stem": "p1", "target": "scar"}]}
        self.assertEqual(W.relaunch_block_reason(plan, {}, now=1000), "host not permitted")

    def test_nested_allowed_host_allows_relaunch(self):
        plan = {"work_id": "W-3", "state": "blocked", "note": "worker unreachable",
                "briefs": [{"stem": "p1", "target": "nuc2"}]}
        self.assertIsNone(W.relaunch_block_reason(plan, {}, now=1000))


if __name__ == "__main__":
    unittest.main(verbosity=2)
