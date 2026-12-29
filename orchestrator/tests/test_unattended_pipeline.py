"""Tests for orchestrator/unattended_pipeline.py (zero-human review/merge gate + queue drain dry run).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_unattended_pipeline.py" -v
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import unattended_pipeline as up  # noqa: E402

SHA = "a" * 40
SHA2 = "b" * 40
DS = "deepseek-1214"
SN = "sonnet-5.6"
DS_MODEL = "deepseek-v4.1-flash-1214"
SN_MODEL = "claude-sonnet-5-6"


def sig(reviewer=DS, model=None, sha=SHA, verdict="PASS", time_pt="2026-12-27 14:30 PT"):
    if model is None:
        model = DS_MODEL if reviewer == DS else SN_MODEL
    return {"reviewer": reviewer, "model": model, "time_pt": time_pt, "sha": sha, "verdict": verdict}


def pr(number=1, sha=SHA, **kw):
    base = {"number": number, "state": "OPEN", "isDraft": False, "headRefOid": sha,
            "mergeable": True, "mergeable_state": "clean"}
    base.update(kw)
    return base


class FakeReview:
    def __init__(self, reviewer, verdict="PASS", model=None, sha=None, time_pt="2026-12-27 14:30 PT"):
        self.reviewer = reviewer
        self.verdict = verdict
        self.model = model or (DS_MODEL if reviewer == DS else SN_MODEL)
        self.sha = sha
        self.time_pt = time_pt
        self.calls = []

    def __call__(self, pr_, sha):
        self.calls.append((self.reviewer, pr_.get("number"), sha))
        return {"reviewer": self.reviewer, "model": self.model, "sha": sha,
                "reviewed_sha": self.sha or sha, "time_pt": self.time_pt, "verdict": self.verdict}


class FakeMerge:
    def __init__(self):
        self.calls = []
        self.state = {}

    def __call__(self, number, sha):
        self.calls.append((number, sha))
        self.state[number] = {"number": number, "state": "MERGED", "merged": True, "headRefOid": sha}
        return {"merged": True, "merge_sha": "c" * 40}

    def get_pr(self, number):
        return self.state.get(number)


class TestSignatureGate(unittest.TestCase):
    def test_both_signatures_in_order_pass(self):
        ok, why = up.verify_signatures([sig(DS), sig(SN)], SHA)
        self.assertTrue(ok, why)

    def test_one_signature_refused(self):
        ok, why = up.verify_signatures([sig(DS)], SHA)
        self.assertFalse(ok)
        self.assertIn("2 review signatures", why)

    def test_wrong_order_refused(self):
        ok, why = up.verify_signatures([sig(SN), sig(DS)], SHA)
        self.assertFalse(ok)
        self.assertIn("order", why)

    def test_wrong_sha_refused(self):
        ok, why = up.verify_signatures([sig(DS), sig(SN, sha=SHA2)], SHA)
        self.assertFalse(ok)
        self.assertIn("does not match head sha", why)

    def test_non_pass_verdict_refused(self):
        ok, why = up.verify_signatures([sig(DS, verdict="FAIL"), sig(SN)], SHA)
        self.assertFalse(ok)
        self.assertIn("not PASS", why)

    def test_wrong_model_refused(self):
        ok, why = up.verify_signatures([sig(DS, model=SN_MODEL), sig(SN)], SHA)
        self.assertFalse(ok)
        self.assertIn("does not match reviewer", why)

    def test_missing_pt_refused(self):
        ok, why = up.verify_signatures([sig(DS, time_pt="2026-12-27 14:30"), sig(SN)], SHA)
        self.assertFalse(ok)
        self.assertIn("PT", why)

    def test_placeholder_value_refused(self):
        ok, why = up.verify_signatures([sig(DS, sha="TBD"), sig(SN)], SHA)
        self.assertFalse(ok)
        self.assertIn("missing sha", why)

    def test_parse_signature_round_trip_and_drops_placeholders(self):
        text = up.format_signature(sig(DS)) + "\n"
        parsed = up.parse_signature(text)
        self.assertTrue(up.validate_signature(parsed, SHA)[0])
        bad = up.parse_signature("Reviewer: deepseek-1214\nModel: TBD\nTime PT: 2026-12-27 14:30 PT\n"
                                 "SHA: " + SHA + "\nVerdict: PASS\n")
        self.assertNotIn("model", bad)


class TestConflictGate(unittest.TestCase):
    def test_clean_pr_allows_merge(self):
        self.assertIsNone(up.conflict_reason(pr()))

    def test_conflicting_flag_refused(self):
        for extra in ({"mergeable": "CONFLICTING"}, {"mergeable": False},
                      {"mergeable_state": "dirty"}, {"merge_conflict": True}, {"has_conflicts": True}):
            p = pr(**extra)
            self.assertIsNotNone(up.conflict_reason(p), extra)
            reason = up.merge_gate_reason(p, SHA, [sig(DS), sig(SN)], [{"conclusion": "SUCCESS"}])
            self.assertIn("conflict", reason.lower(), extra)

    def test_unknown_mergeable_state_refused(self):
        p = {"number": 2, "state": "OPEN", "isDraft": False, "headRefOid": SHA}
        self.assertIn("unknown", up.conflict_reason(p))

    def test_draft_head_mismatch_and_checks_refused(self):
        good = [sig(DS), sig(SN)]
        self.assertEqual(up.merge_gate_reason(pr(isDraft=True), SHA, good, [{"conclusion": "SUCCESS"}]), "PR is draft")
        self.assertEqual(up.merge_gate_reason(pr(), SHA2, good, [{"conclusion": "SUCCESS"}]), "head sha mismatch")
        self.assertEqual(up.merge_gate_reason(pr(), SHA, good, [{"conclusion": "FAILURE"}]), "checks not green")
        self.assertEqual(up.merge_gate_reason(pr(), SHA, good, []), "checks not green")
        self.assertIsNone(up.merge_gate_reason(pr(), SHA, good, [{"conclusion": "SUCCESS"}]))


class TestUnattendedGate(unittest.TestCase):
    def test_clean_pr_reviews_in_order_then_merges_with_zero_human_steps(self):
        merge = FakeMerge()
        ds, sn = FakeReview(DS), FakeReview(SN)
        gate = up.UnattendedGate(ds, sn, merge, get_pr=merge.get_pr)
        res = gate.process(pr(101), SHA, checks=[{"conclusion": "SUCCESS"}])
        self.assertTrue(res["merged"])
        self.assertIsNone(res["blocked"])
        self.assertEqual([c[0] for c in ds.calls + sn.calls], [DS, SN])
        self.assertEqual(ds.calls[0][2], SHA)
        self.assertEqual(sn.calls[0][2], SHA)
        self.assertEqual(gate.human_steps, 0)
        self.assertEqual(merge.calls, [(101, SHA)])

    def test_deepseek_fail_never_calls_sonnet_or_merge(self):
        merge = FakeMerge()
        ds, sn = FakeReview(DS, verdict="FAIL"), FakeReview(SN)
        gate = up.UnattendedGate(ds, sn, merge, get_pr=merge.get_pr)
        res = gate.process(pr(102), SHA, checks=[{"conclusion": "SUCCESS"}])
        self.assertFalse(res["merged"])
        self.assertIn("deepseek", res["blocked"])
        self.assertEqual(sn.calls, [])
        self.assertEqual(merge.calls, [])

    def test_sonnet_wrong_sha_blocks_merge(self):
        merge = FakeMerge()
        ds, sn = FakeReview(DS), FakeReview(SN, sha=SHA2)
        gate = up.UnattendedGate(ds, sn, merge, get_pr=merge.get_pr)
        res = gate.process(pr(103), SHA, checks=[{"conclusion": "SUCCESS"}])
        self.assertFalse(res["merged"])
        self.assertEqual(merge.calls, [])

    def test_conflict_blocks_before_any_review_call(self):
        merge = FakeMerge()
        ds, sn = FakeReview(DS), FakeReview(SN)
        gate = up.UnattendedGate(ds, sn, merge, get_pr=merge.get_pr)
        res = gate.process(pr(104, mergeable="CONFLICTING"), SHA, checks=[{"conclusion": "SUCCESS"}])
        self.assertFalse(res["merged"])
        self.assertIn("conflict", res["blocked"].lower())
        self.assertEqual(ds.calls + sn.calls, [])
        self.assertEqual(merge.calls, [])

    def test_merge_readback_not_merged_blocks(self):
        class NoMerge(FakeMerge):
            def __call__(self, number, sha):
                self.calls.append((number, sha))
                self.state[number] = {"number": number, "state": "OPEN", "merged": False}
                return {"merged": True, "merge_sha": "c" * 40}
        merge = NoMerge()
        gate = up.UnattendedGate(FakeReview(DS), FakeReview(SN), merge, get_pr=merge.get_pr)
        res = gate.process(pr(105), SHA, checks=[{"conclusion": "SUCCESS"}])
        self.assertFalse(res["merged"])
        self.assertIn("not confirmed", res["blocked"])


class TestDryRun(unittest.TestCase):
    def test_dry_run_drains_queue_through_both_workers_and_merges_unattended(self):
        tr = up.run_dry_run(9)
        self.assertTrue(tr["overall_ok"])
        self.assertTrue(tr["dispatch_ok"])
        self.assertTrue(tr["pr_gate_ok"])
        self.assertEqual(tr["queue"]["drained"], 9)
        self.assertEqual(tr["queue"]["queued_at_end"], 0)
        self.assertEqual(set(tr["dispatch"]["hostnames"]), {"nuc2", "nuc3"})
        self.assertGreater(tr["dispatch"]["queued_after_first_tick"], 0)
        self.assertTrue(tr["dispatch"]["waited_then_launched"])
        self.assertTrue(tr["dispatch"]["reserve_block_observed"])
        self.assertTrue(tr["dispatch"]["ram_gate_block_observed"])
        self.assertEqual(tr["pr_gate"]["merged_prs"], [101])
        self.assertEqual(tr["pr_gate"]["refused_prs"], [102, 103, 104])
        self.assertEqual(tr["pr_gate"]["human_steps_total"], 0)

    def test_dry_run_writes_transcript_file(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "t.json"
            tr = up.run_dry_run(9, str(out))
            self.assertTrue(out.exists())
            loaded = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(loaded["overall_ok"], tr["overall_ok"])
            self.assertEqual(loaded["dispatch"]["hostnames"], ["nuc2", "nuc3"])


if __name__ == "__main__":
    unittest.main()
