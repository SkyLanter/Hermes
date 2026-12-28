"""Verdict parsing consistency: a placeholder is not a verdict, detail after PASS counts."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "orchestrator") not in sys.path:
    sys.path.insert(0, str(ROOT / "orchestrator"))
import workflow_auto as w

SHA = "a" * 40
SIG = ("Reviewer: deepseek-1214\nModel: deepseek-v4.1-flash-1214\nCommit reviewed: {sha}\n"
       "Date (PT): 2026-12-28 10:00 PT\nVerdict: {verdict}\nSigned-off: deepseek-1214")


def sig(verdict, sha=SHA):
    return w.parse_signature(SIG.format(sha=sha, verdict=verdict))


class VerdictConsistency(unittest.TestCase):
    def test_placeholder_verdict_is_not_a_completed_verdict(self):
        for v in ("PASS or FAIL", "pass or fail", "PASS/FAIL"):
            s = sig(v)
            self.assertIsNone(w.verdict_at_head(s, SHA), v)
            self.assertFalse(w.review_passed(s, SHA), v)

    def test_placeholder_signature_does_not_skip_auto_review(self):
        pr = {"number": 12, "state": "OPEN", "isDraft": False, "headRefOid": SHA}
        queued = []
        st = {}
        w.auto_review([pr], st, lambda n, sh: queued.append((n, sh)), now=100,
                      sigs={"12": sig("PASS or FAIL")})
        self.assertEqual(queued, [(12, SHA)])
        self.assertEqual(st["reviews"]["12"]["status"], "running")

    def test_pass_with_detail_counts_as_pass_like_the_gate(self):
        for v in ("PASS: looks good", "PASS - lgtm", "PASS."):
            s = sig(v)
            self.assertEqual(w.verdict_at_head(s, SHA), "PASS", v)
            self.assertTrue(w.review_passed(s, SHA), v)

    def test_fail_with_detail_is_not_passed(self):
        s = sig("FAIL: reason")
        self.assertEqual(w.verdict_at_head(s, SHA), "FAIL")
        self.assertFalse(w.review_passed(s, SHA))


if __name__ == "__main__":
    unittest.main(verbosity=2)
