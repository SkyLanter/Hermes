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

    def test_fix_placeholder_verdict_never_approves_a_pr(self):
        # "PASS or FIX" and "PASS/FIX" are unfilled template values, not PASS verdicts.
        for v in ("PASS or FIX", "pass or fix", "PASS/FIX", "pass/fix",
                  "FIX or PASS", "FIX/PASS", "FAIL or FIX", "FAIL/FIX"):
            s = sig(v)
            self.assertIsNone(w.verdict_at_head(s, SHA), v)
            self.assertFalse(w.review_passed(s, SHA), v)

    def test_fix_placeholder_signature_does_not_skip_auto_review(self):
        pr = {"number": 12, "state": "OPEN", "isDraft": False, "headRefOid": SHA}
        for v in ("PASS or FIX", "PASS/FIX"):
            queued = []
            st = {}
            w.auto_review([pr], st, lambda n, sh: queued.append((n, sh)), now=100,
                          sigs={"12": sig(v)})
            self.assertEqual(queued, [(12, SHA)], v)
            self.assertEqual(st["reviews"]["12"]["status"], "running", v)

    def test_real_pass_still_approves_a_pr(self):
        for v in ("PASS", "pass", "PASS: looks good", "PASS - lgtm"):
            s = sig(v)
            self.assertEqual(w.verdict_at_head(s, SHA), "PASS", v)
            self.assertTrue(w.review_passed(s, SHA), v)

    def test_fix_verdict_is_a_completed_verdict_but_never_approves(self):
        for v in ("FIX", "FIX: address review", "FIX - see comments"):
            s = sig(v)
            self.assertEqual(w.verdict_at_head(s, SHA), "FIX", v)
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

    def test_empty_sha_is_never_reviewed(self):
        s = sig("PASS")
        self.assertIsNone(w.verdict_at_head(s, ""))
        self.assertFalse(w.review_passed(s, ""))
        self.assertIsNone(w.verdict_at_head(None, SHA))
        self.assertFalse(w.review_passed(None, SHA))

    def test_incomplete_signature_is_never_passed(self):
        full = sig("PASS")
        for missing in ("reviewer", "model", "date", "signed_off", "commit"):
            s = dict(full)
            s.pop(missing)
            self.assertIsNone(w.verdict_at_head(s, SHA), missing)
            self.assertFalse(w.review_passed(s, SHA), missing)
        for key, bad in (("reviewer", "TBD"), ("model", "<model>"), ("date", "n/a"),
                         ("signed_off", "TODO"), ("commit", "abc")):
            s = dict(full, **{key: bad})
            self.assertIsNone(w.verdict_at_head(s, SHA), key)
            self.assertFalse(w.review_passed(s, SHA), key)

    def test_other_commit_is_not_reviewed(self):
        s = sig("PASS", sha="b" * 40)
        self.assertIsNone(w.verdict_at_head(s, SHA))
        self.assertFalse(w.review_passed(s, SHA))


if __name__ == "__main__":
    unittest.main(verbosity=2)
