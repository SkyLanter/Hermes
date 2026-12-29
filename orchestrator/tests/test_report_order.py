"""Order tests for the report review loop (orchestrator/review_loop.py).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_report_order.py" -v

Asserts the enforced order for every report:
    predone -> deepseek-1214 -> sonnet-5.6, all on the same head SHA,
and that a FAIL from either reviewer sends the report back to a fix, whose new
head SHA restarts the chain at the predone step.
"""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORCH = HERE.parent
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import review_loop  # noqa: E402
from review_loop import (  # noqa: E402
    FAIL,
    PASS,
    FixOutcome,
    PredoneOutcome,
    ReviewLoop,
    ReviewOutcome,
)

SHA1 = "1" * 40
SHA2 = "2" * 40
SHA3 = "3" * 40
SHA_MERGED = "9" * 40
DEEPSEEK = "deepseek-1214"
SONNET = "sonnet-5.6"

# The order every report must follow, one step per event.
def order_of(events):
    """Ordered list of ('predone'|'review', reviewer, sha) events."""
    out = []
    for ev in events:
        if ev[0] == "predone":
            out.append(("predone", "predone", ev[2]))
        elif ev[0] == "review":
            out.append(("review", ev[1], ev[2]))
    return out


class OrderHarness:
    """Scripted adapters that record every call in order."""

    def __init__(self, reviews, merge_result=SHA_MERGED, predone_result=None,
                 max_fix_rounds=3):
        self.reviews = reviews
        self.merge_result = merge_result
        self.predone_result = predone_result if predone_result is not None else PredoneOutcome(True, "ready")
        self.max_fix_rounds = max_fix_rounds
        self.head = next(iter(reviews))
        self.events = []
        self.merges = []
        self.fixes = []

    def resolve_head(self, pr):
        self.events.append(("resolve", pr))
        return self.head

    def run_predone(self, pr, sha, round_no):
        self.events.append(("predone", pr, sha, round_no))
        res = self.predone_result
        if callable(res):
            res = res(pr, sha, round_no)
        if isinstance(res, Exception):
            raise res
        return res

    def run_reviewer(self, reviewer, pr, sha, round_no):
        self.events.append(("review", reviewer, sha, round_no))
        spec = self.reviews.get(sha, {}).get(reviewer, PASS)
        if callable(spec):
            spec = spec(pr, sha, round_no)
        if spec == PASS:
            return "REVIEW: PASS"
        if spec == FAIL:
            return "REVIEW: FIX"
        return spec

    def apply_fix(self, reviewer, pr, sha, findings, fix_round):
        self.events.append(("fix", reviewer, sha, tuple(findings), fix_round))
        self.fixes.append({"reviewer": reviewer, "sha": sha, "findings": tuple(findings),
                           "round": fix_round})
        shas = {"1" * 40: SHA2, "2" * 40: SHA3}
        self.head = shas.get(sha, self.head)
        return FixOutcome(sha=self.head, findings_fixed=len(findings))

    def merge(self, pr, sha):
        self.events.append(("merge", pr, sha))
        self.merges.append((pr, sha))
        return self.merge_result

    def loop(self, pr=12, **kwargs):
        kw = dict(
            pr=pr,
            resolve_head=self.resolve_head,
            run_reviewer=self.run_reviewer,
            apply_fix=self.apply_fix,
            merge=self.merge,
            run_predone=self.run_predone,
            max_fix_rounds=self.max_fix_rounds,
        )
        kw.update(kwargs)
        return ReviewLoop(**kw)


class OrderEnforced(unittest.TestCase):
    def test_happy_path_runs_predone_then_deepseek_then_sonnet_on_same_sha(self):
        h = OrderHarness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}})
        res = h.loop(pr=50).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(order_of(h.events), [
            ("predone", "predone", SHA1),
            ("review", DEEPSEEK, SHA1),
            ("review", SONNET, SHA1),
        ])
        first = next(e for e in h.events if e[0] in ("predone", "review"))
        self.assertEqual(first[0], "predone")
        self.assertEqual(h.merges, [(50, SHA1)])

    def test_wrong_reviewer_order_sonnet_first_is_rejected(self):
        h = OrderHarness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}})
        with self.assertRaises(ValueError) as ctx:
            h.loop(reviewers=(SONNET, DEEPSEEK))
        self.assertIn("predone then deepseek-1214 then sonnet-5.6", str(ctx.exception))
        self.assertEqual(h.events, [])
        self.assertEqual(h.merges, [])

    def test_missing_predone_step_is_rejected(self):
        h = OrderHarness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}})
        with self.assertRaises(ValueError) as ctx:
            ReviewLoop(pr=51, resolve_head=h.resolve_head, run_reviewer=h.run_reviewer,
                       apply_fix=h.apply_fix, merge=h.merge)
        self.assertIn("predone", str(ctx.exception))
        self.assertEqual(h.events, [])
        self.assertEqual(h.merges, [])

    def test_deepseek_fail_sends_back_to_fix_then_restarts_at_predone(self):
        h = OrderHarness({
            SHA1: {DEEPSEEK: ReviewOutcome(FAIL, ("bug one",))},
            SHA2: {DEEPSEEK: PASS, SONNET: PASS},
        })
        res = h.loop(pr=52).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(order_of(h.events), [
            ("predone", "predone", SHA1),
            ("review", DEEPSEEK, SHA1),
            ("predone", "predone", SHA2),
            ("review", DEEPSEEK, SHA2),
            ("review", SONNET, SHA2),
        ])
        self.assertEqual(len(h.fixes), 1)
        self.assertEqual(h.fixes[0]["reviewer"], DEEPSEEK)
        self.assertEqual(h.merges, [(52, SHA2)])

    def test_sonnet_fail_sends_back_to_fix_then_restarts_at_predone(self):
        h = OrderHarness({
            SHA1: {DEEPSEEK: PASS, SONNET: ReviewOutcome(FAIL, ("typo",))},
            SHA2: {DEEPSEEK: PASS, SONNET: PASS},
        })
        res = h.loop(pr=53).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(order_of(h.events), [
            ("predone", "predone", SHA1),
            ("review", DEEPSEEK, SHA1),
            ("review", SONNET, SHA1),
            ("predone", "predone", SHA2),
            ("review", DEEPSEEK, SHA2),
            ("review", SONNET, SHA2),
        ])
        self.assertEqual(len(h.fixes), 1)
        self.assertEqual(h.fixes[0]["reviewer"], SONNET)
        self.assertEqual(h.merges, [(53, SHA2)])


class PredoneGuards(unittest.TestCase):
    def test_predone_not_ready_blocks_before_any_reviewer(self):
        h = OrderHarness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}},
                         predone_result=PredoneOutcome(False, "report missing"))
        res = h.loop(pr=54).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("predone step not ready", res.report_line)
        self.assertEqual([e for e in h.events if e[0] == "review"], [])
        self.assertEqual(h.merges, [])

    def test_predone_exception_blocks_before_any_reviewer(self):
        h = OrderHarness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}},
                         predone_result=RuntimeError("predone broke"))
        res = h.loop(pr=55).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("predone step failed", res.report_line)
        self.assertEqual([e for e in h.events if e[0] == "review"], [])
        self.assertEqual(h.merges, [])

    def test_head_moved_after_predone_blocks_before_any_reviewer(self):
        h = OrderHarness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}})

        def move_during_predone(pr, sha, round_no):
            h.head = SHA2
            return PredoneOutcome(True, "ready")

        h.predone_result = move_during_predone
        res = h.loop(pr=56).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("head moved", res.report_line)
        self.assertIn("after predone", res.report_line)
        self.assertEqual([e for e in h.events if e[0] == "review"], [])
        self.assertEqual(h.merges, [])

    def test_head_moved_after_deepseek_pass_blocks_before_sonnet(self):
        h = OrderHarness({SHA1: {DEEPSEEK: PASS, SONNET: PASS},
                          SHA2: {DEEPSEEK: PASS, SONNET: PASS}})
        inner = h.run_reviewer

        def move_after_deepseek(reviewer, pr, sha, round_no):
            out = inner(reviewer, pr, sha, round_no)
            if reviewer == DEEPSEEK:
                h.head = SHA2
            return out

        h.run_reviewer = move_after_deepseek
        res = h.loop(pr=57).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("head moved", res.report_line)
        reviews = [e[1] for e in h.events if e[0] == "review"]
        self.assertEqual(reviews, [DEEPSEEK])
        self.assertEqual(h.merges, [])


if __name__ == "__main__":
    unittest.main()
