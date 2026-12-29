#!/usr/bin/env python3
"""Unit tests for the workflow_auto two-reviewer merge gate and the boss_ok gate.

Run from the repo root:
    python tests/test_workflow_auto_signatures.py -v

Rules pinned here (PR #104 review notes 1 and 4):
- review_passed, merge_block_reason and auto_merge never call signature_problems with
  reviewer=None: reviewer identity and model are checked against deepseek-1214 and
  sonnet-5.6.
- A model that only loosely contains a digit (for example "Opus 5.6" or "deepseek-v9")
  never matches.
- BOTH a DeepSeek 1214 PASS signature and a Sonnet 5.6 PASS signature on the SAME head
  SHA are required before a merge; one signature, a wrong reviewer, a wrong model or a
  mismatched SHA never merges.
- auto_merge refuses to merge to main without an explicit boss_ok for the head SHA.
"""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH = ROOT / "orchestrator"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import review_chain as rc  # noqa: E402
import workflow_auto as w  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
DS = "deepseek-1214"
SN = "sonnet-5.6"
GO = [{"conclusion": "SUCCESS"}]


def sig(name, sha=SHA, verdict="PASS", model=None, reviewer=None, now=0, **over):
    text = rc.make_signature(name, sha, verdict, now=now, model=model)
    parsed = w.parse_signature(text)
    if reviewer is not None:
        parsed["reviewer"] = reviewer
    parsed.update(over)
    return parsed


def pair(sha=SHA, **over):
    return [sig(DS, sha, **over), sig(SN, sha, **over)]


def pr(n=12, sha=SHA, **k):
    d = {"number": n, "state": "OPEN", "isDraft": False, "headRefOid": sha,
         "baseRefName": "main", "files": ["orchestrator/x.py"], "mergeable": "MERGEABLE",
         "mergeStateStatus": "CLEAN", "boss_ok": True, "boss_ok_sha": sha}
    d.update(k)
    return d


class Ops:
    def __init__(self, m=True):
        self.calls, self.m = [], m

    def merge(self, n, s):
        self.calls.append(("merge", n, s))
        if not self.m:
            raise RuntimeError("boom")

    def get_pr(self, n):
        return {"state": "MERGED" if self.m else "OPEN", "merged": self.m}


class ReviewPassedTests(unittest.TestCase):
    def test_happy_path_both_signatures_same_sha(self):
        self.assertTrue(w.review_passed(pair(), SHA))
        # Any accepted container shape works: reviewer-keyed map and int-keyed sigs map.
        self.assertTrue(w.review_passed({DS: sig(DS), SN: sig(SN)}, SHA))
        self.assertTrue(w.review_passed({"signatures": pair()}, SHA))

    def test_single_signature_never_passes(self):
        self.assertFalse(w.review_passed(sig(DS), SHA))
        self.assertFalse(w.review_passed([sig(DS)], SHA))
        self.assertFalse(w.review_passed(sig(SN), SHA))
        self.assertFalse(w.review_passed([sig(SN)], SHA))
        self.assertFalse(w.review_passed({}, SHA))
        self.assertFalse(w.review_passed(None, SHA))

    def test_wrong_reviewer_never_passes(self):
        bad = sig(DS, reviewer="someone-else")
        self.assertFalse(w.review_passed([bad, sig(SN)], SHA))
        # A Sonnet model signed under the DeepSeek reviewer name is rejected too.
        swapped = sig(SN, reviewer=DS)
        self.assertFalse(w.review_passed([swapped, sig(SN)], SHA))
        # The reviewer field can carry the model alias ("DeepSeek 1214") and still pass.
        self.assertTrue(w.review_passed([sig(DS, reviewer="DeepSeek 1214"), sig(SN)], SHA))
        self.assertTrue(w.review_passed([sig(DS), sig(SN, reviewer="Sonnet 5.6")], SHA))

    def test_wrong_model_never_passes(self):
        for bad_model in ("claude-opus-5-6", "deepseek-v9", "model-1", "deepseek", "1214", "sonnet-9"):
            bad = sig(DS, model=bad_model)
            self.assertFalse(w.review_passed([bad, sig(SN)], SHA), bad_model)
        for bad_model in ("claude-opus-5-6", "sonnet-5.5", "claude-sonnet-5-6-preview", "1"):
            bad = sig(SN, model=bad_model)
            self.assertFalse(w.review_passed([sig(DS), bad], SHA), bad_model)
        self.assertFalse(w.review_passed([sig(DS, model="claude-sonnet-5-6"), sig(SN)], SHA))

    def test_mismatched_shas_never_pass(self):
        self.assertFalse(w.review_passed([sig(DS, SHA), sig(SN, OTHER)], SHA))
        self.assertFalse(w.review_passed([sig(DS, OTHER), sig(SN, SHA)], SHA))
        self.assertFalse(w.review_passed(pair(OTHER), SHA))
        # A 7+ char prefix of the head sha is accepted, the wrong prefix is not.
        self.assertTrue(w.review_passed([sig(DS, SHA[:12]), sig(SN, SHA[:8])], SHA))
        self.assertFalse(w.review_passed([sig(DS, SHA[:12]), sig(SN, OTHER[:12])], SHA))

    def test_fail_or_placeholder_never_passes(self):
        self.assertFalse(w.review_passed([sig(DS), sig(SN, verdict="FAIL: fix it")], SHA))
        self.assertFalse(w.review_passed([sig(DS, date="TBD"), sig(SN)], SHA))
        self.assertFalse(w.review_passed([sig(DS), sig(SN, signed_off="")], SHA))
        # A newer FAIL from the same reviewer at the same sha overrides the earlier PASS.
        self.assertFalse(w.review_passed([sig(DS), sig(SN, now=0), sig(SN, verdict="FAIL", now=1)], SHA))


class MergeGateTests(unittest.TestCase):
    def test_happy_path_both_signatures_and_boss_ok_merges(self):
        self.assertIsNone(w.merge_block_reason(pr(), {}, pair(), GO, now=100))
        self.assertIsNone(w.merge_block_reason(pr(boss_ok=True, boss_ok_sha=SHA.upper()), {}, pair(), GO, now=100))
        o = Ops()
        self.assertEqual(w.auto_merge([pr()], {"12": pair()}, {}, o, lambda n, s: GO, now=100), [12])
        self.assertEqual(o.calls, [("merge", 12, SHA)])

    def test_single_signature_blocks_merge(self):
        for payload in (sig(DS), sig(SN), [sig(DS)], [sig(SN)]):
            self.assertEqual(w.merge_block_reason(pr(), {}, payload, GO, now=100), "no review")
            o = Ops()
            self.assertEqual(w.auto_merge([pr()], {"12": payload}, {}, o, lambda n, s: GO, now=100), [])
            self.assertEqual(o.calls, [])

    def test_wrong_reviewer_or_model_blocks_merge(self):
        wrong_reviewer = [sig(DS, reviewer="r1"), sig(SN)]
        wrong_model = [sig(DS), sig(SN, model="claude-opus-5-6")]
        loose_digit = [sig(DS, model="deepseek-v9"), sig(SN)]
        for payload in (wrong_reviewer, wrong_model, loose_digit):
            self.assertEqual(w.merge_block_reason(pr(), {}, payload, GO, now=100), "no review")
            o = Ops()
            self.assertEqual(w.auto_merge([pr()], {"12": payload}, {}, o, lambda n, s: GO, now=100), [])
            self.assertEqual(o.calls, [])

    def test_mismatched_shas_block_merge(self):
        stale = [sig(DS, OTHER), sig(SN, SHA)]
        self.assertEqual(w.merge_block_reason(pr(), {}, stale, GO, now=100), "no review")
        self.assertEqual(w.merge_block_reason(pr(sha=OTHER), {}, pair(SHA), GO, now=100), "no review")
        o = Ops()
        self.assertEqual(w.auto_merge([pr()], {"12": stale}, {}, o, lambda n, s: GO, now=100), [])
        self.assertEqual(o.calls, [])

    def test_boss_ok_required_for_auto_merge(self):
        for boss_fields in ({}, {"boss_ok": False, "boss_ok_sha": SHA},
                            {"boss_ok": "true", "boss_ok_sha": SHA},
                            {"boss_ok": True, "boss_ok_sha": OTHER},
                            {"boss_ok": True},
                            {"boss_ok": True, "boss_ok_sha": ""}):
            p = pr()
            p.pop("boss_ok")
            p.pop("boss_ok_sha")
            p.update(boss_fields)
            self.assertEqual(w.merge_block_reason(p, {}, pair(), GO, now=100), "no boss_ok")
            o = Ops()
            self.assertEqual(w.auto_merge([p], {"12": pair()}, {}, o, lambda n, s: GO, now=100), [])
            self.assertEqual(o.calls, [])

    def test_conflict_and_red_checks_still_block_even_with_boss_ok(self):
        self.assertEqual(
            w.merge_block_reason(pr(mergeable="CONFLICTING"), {}, pair(), GO, now=100), "merge conflict")
        self.assertEqual(
            w.merge_block_reason(pr(), {}, pair(), [{"conclusion": "FAILURE"}], now=100),
            "checks red")


if __name__ == "__main__":
    unittest.main(verbosity=2)
