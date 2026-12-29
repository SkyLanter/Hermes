"""Exercise the production review chain against deterministic adapters."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import review_chain
import workflow_auto

D, S = "deepseek", "sonnet"
A, B = "a" * 40, "b" * 40
PR = 912345


class SimGitHub:
    def __init__(self):
        self.prs = {}
        self.calls = []
        self.errors = []

    def get_pr(self, number):
        return self.prs.setdefault(number, dict(number=number, state="OPEN", isDraft=False,
                                                merged=False, conflict=False, headRefOid=A))

    def merge(self, number, sha):
        self.calls.append((number, sha))
        pr = self.get_pr(number)
        if sha != pr["headRefOid"]:
            raise AssertionError("attempted to merge a stale head")
        if self.errors:
            return dict(merged=False, merge_sha="", error=self.errors.pop(0))
        pr.update(merged=True, state="CLOSED")
        return dict(merged=True, merge_sha="c" * 40, error="")


class ScriptedReviewers:
    def __init__(self):
        self.calls = []
        self.script = {D: [], S: []}

    def review(self, reviewer, number, sha):
        self.calls.append((reviewer, number, sha))
        queue = self.script[reviewer]
        verdict, reviewed = queue.pop(0) if queue else ("PASS", sha)
        return dict(verdict=verdict, sha=reviewed, detail="review notes")


class ScriptedFixer:
    def __init__(self, gh):
        self.gh = gh
        self.calls = []
        self.heads = [B]

    def fix(self, reviewer, number, sha, notes):
        self.calls.append((reviewer, number, sha, notes))
        head = self.heads.pop(0)
        if head:
            self.gh.get_pr(number).update(headRefOid=head, conflict=False)
        return dict(pushed=bool(head), new_sha=head, error="" if head else "push failed")


class ReviewChainTests(unittest.TestCase):
    def setUp(self):
        self.gh = SimGitHub()
        self.reviewers = ScriptedReviewers()
        self.fixer = ScriptedFixer(self.gh)
        self.chain = review_chain.ReviewChain(self.gh, self.reviewers, self.fixer)
        self.rec = self.chain.on_ready_for_qa(PR, "Ordinary piece")

    def events(self):
        return [e["event"] for e in self.chain.events]

    def to_merge(self):
        self.assertEqual(self.chain.step(PR), "sonnet_review")
        self.assertEqual(self.chain.step(PR), "merge")

    def assert_blocked(self, reason):
        rec = self.chain.drive(PR)
        self.assertEqual((rec["stage"], rec["status"]), ("blocked", "blocked"))
        self.assertEqual(rec["blocked_reason"], reason)
        self.assertFalse(self.gh.calls)

    def assert_fixed(self, reviewer, notes="review notes"):
        self.assertEqual(self.chain.step(PR), "deepseek_review")
        self.assertEqual(self.fixer.calls, [(reviewer, PR, A, notes)])
        self.assertEqual(self.rec["head_sha"], B)
        self.assertEqual(self.rec["sigs"], {})
        self.assertEqual(self.rec["signed"], {})
        self.assertEqual(self.rec["review_attempts"], {D: 0, S: 0})
        self.assertEqual(self.events()[-2:], [reviewer + "_fix_pushed", "reenter_deepseek"])
        self.assertEqual(self.chain.drive(PR)["stage"], "merged")
        self.assertEqual(self.reviewers.calls[-2:], [(D, PR, B), (S, PR, B)])
        self.assertEqual(self.gh.calls, [(PR, B)])

    def test_happy_path(self):
        self.to_merge()
        self.assertEqual(self.rec["signed"], {D: A, S: A})
        self.assertEqual(self.chain.step(PR), "merged")
        self.assertEqual(self.chain.step(PR), "merged")
        self.assertEqual(self.rec["status"], "merged")
        self.assertEqual(self.rec["merged_sha"], "c" * 40)
        self.assertEqual(self.events(), ["ready_for_qa", "deepseek_pass", "sonnet_pass", "merged"])
        self.assertEqual(self.reviewers.calls, [(D, PR, A), (S, PR, A)])
        self.assertEqual(self.gh.calls, [(PR, A)])

    def test_deepseek_fail(self):
        self.reviewers.script[D] = [("FAIL", A)]
        self.assertEqual(self.chain.step(PR), "deepseek_fix")
        self.assert_fixed(D)

    def test_sonnet_fail(self):
        self.reviewers.script[S] = [("FAIL", A)]
        self.chain.step(PR)
        self.assertEqual(self.chain.step(PR), "sonnet_fix")
        self.assertEqual(self.rec["signed"], {D: A})
        self.assert_fixed(S)

    def test_pr_conflict(self):
        self.gh.get_pr(PR)["conflict"] = True
        self.to_merge()
        self.assertEqual(self.chain.step(PR), "deepseek_fix")
        self.assertEqual(self.events()[-1], "merge_sent_back")
        self.assert_fixed(D, "merge conflict")

    def test_merge_conflict_and_cap(self):
        self.chain.max_fix_rounds = 1
        self.gh.errors = ["CONFLICT", "merge conflict"]
        self.to_merge()
        self.assertEqual(self.chain.step(PR), "deepseek_fix")
        self.assertEqual(self.chain.events[-1]["detail"], "merge conflict")
        self.assertEqual(self.chain.drive(PR)["blocked_reason"], "deepseek fix rounds cap")
        self.assertFalse(self.gh.get_pr(PR)["merged"])

    def test_stale(self):
        self.reviewers.script[D] = [("PASS", B)] * 3
        self.assertEqual(self.chain.step(PR), "stale")
        self.assertEqual(self.rec["stage"], "deepseek_review")
        self.assert_blocked("deepseek review attempts cap")
        self.assertEqual(self.events().count("deepseek_stale_review"), 3)

    def test_review_errors(self):
        self.reviewers.script[S] = [("error", A)] * 3
        self.assert_blocked("sonnet review attempts cap")
        self.assertEqual(self.events().count("sonnet_review_error"), 3)

    def test_fix_cap_survives_push(self):
        self.chain.max_fix_rounds = 1
        self.reviewers.script[D] = [("FAIL", A), ("FAIL", B)]
        self.assert_blocked("deepseek fix rounds cap")
        self.assertEqual(len(self.fixer.calls), 1)

    def test_no_new_head(self):
        self.chain.max_fix_rounds = 2
        self.fixer.heads = [A, None]
        self.reviewers.script[S] = [("FAIL", A)]
        self.assert_blocked("sonnet fix rounds cap")
        self.assertEqual(self.events().count("sonnet_fix_error"), 2)
        self.assertEqual(self.reviewers.calls, [(D, PR, A), (S, PR, A)])

    def test_exact_commit_required_even_when_helper_accepts_prefix(self):
        for reviewer, commit in [(D, A[:7]), (S, A + "b")]:
            with self.subTest(reviewer=reviewer):
                rec = self.chain.on_ready_for_qa(PR)
                self.to_merge()
                signature = review_chain.make_signature(reviewer, "PASS", commit)
                self.assertTrue(workflow_auto.review_passed(workflow_auto.parse_signature(signature), A))
                rec["sigs"][reviewer] = signature
                self.assertEqual(self.chain.step(PR), "deepseek_review")
                self.assertFalse(self.gh.calls)

    def test_signature_gate(self):
        wrong = review_chain.make_signature(S, "PASS", A, model="other")
        self.assertTrue(workflow_auto.review_passed(workflow_auto.parse_signature(wrong), A))
        for reviewer, signature in [
            (S, wrong), (D, None), (S, review_chain.make_signature(S, "PASS", A, signed_off="")),
            (D, review_chain.make_signature(D, "PASS", B)),
            (S, review_chain.make_signature(S, "FAIL", A)),
            (D, review_chain.make_signature(D, "PASS", A, model="claude-sonnet-5-6")),
        ]:
            with self.subTest(signature=signature):
                rec = self.chain.on_ready_for_qa(PR)
                self.to_merge()
                if signature is None:
                    del rec["sigs"][reviewer]
                else:
                    rec["sigs"][reviewer] = signature
                self.assertEqual(self.chain.step(PR), "deepseek_review")
                self.assertEqual(rec["sigs"], {})
                self.assertEqual(rec["signed"], {})
                self.assertFalse(self.gh.calls)

    def test_sonnet_rechecks_deepseek(self):
        self.chain.step(PR)
        self.rec["sigs"].clear()
        self.assertEqual(self.chain.step(PR), "deepseek_review")
        self.assertEqual(self.events()[-1], "deepseek_pass_required")

    def test_external_head_change(self):
        self.to_merge()
        self.gh.get_pr(PR)["headRefOid"] = B
        self.assertEqual(self.chain.step(PR), "deepseek_review")
        self.assertFalse(self.gh.calls)
        self.assertEqual(self.rec["sigs"], {})
        self.assertEqual(self.rec["signed"], {})
        self.assertEqual(self.chain.drive(PR)["stage"], "merged")
        self.assertEqual(self.reviewers.calls[-2:], [(D, PR, B), (S, PR, B)])
        self.assertEqual(self.gh.calls, [(PR, B)])

    def test_unavailable_pr(self):
        for change in [dict(state="CLOSED"), dict(merged=True), dict(isDraft=True)]:
            with self.subTest(change=change):
                self.gh.prs.clear()
                self.gh.get_pr(PR).update(change)
                self.chain.on_ready_for_qa(PR)
                self.assert_blocked("not open")

    def test_any_piece(self):
        numbers = [PR, 888888]
        self.chain.on_ready_for_qa(numbers[1], head_sha=A)
        for stage in ("sonnet_review", "merge", "merged"):
            self.assertEqual(self.chain.tick(numbers), dict.fromkeys(numbers, stage))
        self.assertEqual(self.gh.calls, [(n, A) for n in numbers])

    def test_merge_error_retries(self):
        self.gh.errors = ["temporary error"]
        self.to_merge()
        self.assertEqual(self.chain.step(PR), "merge")
        self.assertEqual(self.events()[-1], "merge_error")
        self.assertEqual(self.chain.step(PR), "merged")

    def test_merge_errors_stop_at_cap(self):
        self.gh.errors = ["temporary error"] * 3
        self.assertEqual(self.chain.drive(PR)["blocked_reason"], "merge attempts cap")
        self.assertEqual(self.chain.step(PR), "blocked")
        self.assertEqual(self.gh.calls, [(PR, A)] * 3)
        self.assertFalse(self.gh.get_pr(PR)["merged"])

    def test_unknown_stage(self):
        self.rec["stage"] = "unknown"
        self.assert_blocked("unknown stage unknown")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(ReviewChainTests)
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    failed, errors = len(result.failures), len(result.errors)
    print("SUMMARY: ran=%d passed=%d failed=%d errors=%d" % (
        result.testsRun, result.testsRun - failed - errors, failed, errors))
    sys.exit(0 if result.wasSuccessful() else 1)
