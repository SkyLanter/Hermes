#!/usr/bin/env python3
"""Tests for the automatic review-chain routing (orchestrator/review_chain.py).

Run from the repo root:
    python -m unittest tests/test_review_chain.py -v

Pinned behavior:
- A ready piece goes DeepSeek 1214 review, then Sonnet 5.6 review on the same
  head SHA, then merge, and only with an explicit boss_ok naming the exact head SHA.
- The review signature gate requires reviewer, model+version, time PT, sha and
  verdict, and both reviewers must pass on the same head SHA before any merge.
- A conflicting PR is sent back and never merged; unknown mergeable state waits.
- A failed review is sent back; a moved head restarts at DeepSeek 1214.
- A piece reaching ready-for-qa is routed even when it is not on the priority
  roster (review_chain.on_piece_ready).
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH = ROOT / "orchestrator"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import review_chain as rc  # noqa: E402
import review_loop  # noqa: E402
import workflow_auto as wa  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40
DS = "deepseek-1214"
SN = "sonnet-5.6"


def ds_sig(sha=SHA, verdict="PASS", **over):
    sig = rc.parse_signature(rc.make_signature(DS, sha, verdict, now=0))
    sig.update(over)
    return sig


def sn_sig(sha=SHA, verdict="PASS", **over):
    sig = rc.parse_signature(rc.make_signature(SN, sha, verdict, now=0))
    sig.update(over)
    return sig


def piece(**over):
    p = {"number": 77, "state": "OPEN", "isDraft": False, "baseRefName": "main",
         "headRefOid": SHA, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
         "boss_ok": True, "boss_ok_sha": SHA,
         "files": ["orchestrator/x.py"], "checks": [{"conclusion": "SUCCESS"}]}
    p.update(over)
    return p


class SignatureGateTests(unittest.TestCase):
    def test_canonical_signatures_pass_both_reviewers(self):
        self.assertTrue(rc.signature_ok(ds_sig(), SHA, DS))
        self.assertTrue(rc.signature_ok(sn_sig(), SHA, SN))
        self.assertEqual(rc.all_reviews_pass([ds_sig(), sn_sig()], SHA), [])
        # Human-style model spelling with a version also matches Sonnet 5.6.
        self.assertTrue(rc.signature_ok(sn_sig(model="Sonnet 5.6"), SHA, SN))

    def test_every_required_field_is_enforced(self):
        for key in ("reviewer", "model", "commit", "date", "verdict", "signed_off"):
            bad = ds_sig()
            bad[key] = ""
            self.assertFalse(rc.signature_ok(bad, SHA, DS), key)
        self.assertFalse(rc.signature_ok(ds_sig(reviewer="TBD"), SHA, DS))
        self.assertFalse(rc.signature_ok(ds_sig(commit="<sha>"), SHA, DS))

    def test_model_needs_a_version(self):
        self.assertFalse(rc.signature_ok(ds_sig(model="deepseek"), SHA, DS))
        self.assertFalse(rc.signature_ok(sn_sig(model="claude"), SHA, SN))
        self.assertFalse(rc.signature_ok(ds_sig(model="Sonnet 5.6"), SHA, DS))

    def test_time_must_be_pt_format(self):
        self.assertFalse(rc.signature_ok(ds_sig(date="2026-12-26 03:00"), SHA, DS))
        self.assertFalse(rc.signature_ok(ds_sig(date="2026-13-40 99:00 PT"), SHA, DS))
        self.assertTrue(rc.signature_ok(ds_sig(date="2026-12-26 03:00 PT"), SHA, DS))

    def test_sha_must_match_head_and_verdict_must_be_pass(self):
        self.assertFalse(rc.signature_ok(ds_sig(commit=OTHER), SHA, DS))
        self.assertTrue(rc.signature_ok(ds_sig(commit=SHA[:12]), SHA, DS))
        self.assertFalse(rc.signature_ok(ds_sig(verdict="FAIL"), SHA, DS))
        self.assertFalse(rc.signature_ok(sn_sig(verdict="FAIL: bug"), SHA, SN))

    def test_wrong_reviewer_and_one_reviewer_only(self):
        self.assertFalse(rc.signature_ok(sn_sig(), SHA, DS))
        self.assertTrue(rc.all_reviews_pass([ds_sig()], SHA))  # sonnet missing
        self.assertTrue(rc.all_reviews_pass([sn_sig()], SHA))  # deepseek missing

    def test_pt_now_format(self):
        now = rc.pt_now(0)  # 1970-01-01 00:00 UTC is 1969-12-31 16:00 PST
        self.assertEqual(now, "1969-12-31 16:00 PT")
        self.assertRegex(rc.pt_now(1790000000), r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2} PT$")


class RoutingTests(unittest.TestCase):
    def test_deepseek_first_then_sonnet_same_sha_then_merge(self):
        self.assertEqual(rc.next_step(piece(), [])["action"], "review")
        self.assertEqual(rc.next_step(piece(), [])["reviewer"], DS)
        step = rc.next_step(piece(), [ds_sig()])
        self.assertEqual((step["action"], step["reviewer"]), ("review", SN))
        step = rc.next_step(piece(), [ds_sig(), sn_sig()])
        self.assertEqual(step["action"], "merge")
        self.assertEqual(step["sha"], SHA)

    def test_merge_requires_boss_ok_on_head_sha(self):
        step = rc.next_step(piece(boss_ok=False, boss_ok_sha=""), [ds_sig(), sn_sig()])
        self.assertEqual((step["action"], step["reason"]), ("wait", "no boss_ok"))
        step = rc.next_step(piece(boss_ok=True, boss_ok_sha=OTHER), [ds_sig(), sn_sig()])
        self.assertEqual((step["action"], step["reason"]), ("wait", "no boss_ok"))
        step = rc.next_step(piece(boss_ok=True, boss_ok_sha=SHA), [ds_sig(), sn_sig()])
        self.assertEqual(step["action"], "merge")

    def test_head_move_restarts_at_deepseek(self):
        moved = piece(headRefOid=OTHER)
        step = rc.next_step(moved, [ds_sig(), sn_sig()])
        self.assertEqual((step["action"], step["reviewer"], step["sha"]), ("review", DS, OTHER))

    def test_failed_review_sends_back(self):
        step = rc.next_step(piece(), [ds_sig(verdict="FAIL: bug"), sn_sig()])
        self.assertEqual(step["action"], "send_back")
        self.assertEqual(step["reason"], "review_failed")
        step = rc.next_step(piece(), [ds_sig(), sn_sig(verdict="FIX")])
        self.assertEqual(step["action"], "send_back")

    def test_conflicting_pr_never_merges(self):
        for over in ({"mergeable": "CONFLICTING"}, {"mergeStateStatus": "DIRTY"}):
            step = rc.next_step(piece(**over), [ds_sig(), sn_sig()])
            self.assertEqual(step["action"], "send_back", over)
            self.assertEqual(step["reason"], "conflict")
        for over in ({"mergeable": None}, {"mergeable": "UNKNOWN"}, {"mergeStateStatus": "UNKNOWN"}):
            step = rc.next_step(piece(**over), [ds_sig(), sn_sig()])
            self.assertEqual(step["action"], "wait", over)

    def test_draft_closed_and_non_main_skip(self):
        for over in ({"isDraft": True}, {"state": "CLOSED"}, {"state": "MERGED"},
                     {"baseRefName": "develop"}, {"headRefOid": "abc"}):
            self.assertEqual(rc.next_step(piece(**over), [ds_sig(), sn_sig()])["action"], "skip", over)

    def test_checks_not_green_waits(self):
        step = rc.next_step(piece(), [ds_sig(), sn_sig()], checks=[{"conclusion": "FAILURE"}])
        self.assertEqual(step["action"], "wait")

    def test_route_piece_runs_ops_and_is_idempotent(self):
        class Ops:
            def __init__(self):
                self.calls = []

            def review(self, reviewer, number, sha):
                self.calls.append(("review", reviewer, number, sha))

            def send_back(self, number, sha, reason):
                self.calls.append(("send_back", number, sha, reason))

            def merge(self, number, sha):
                self.calls.append(("merge", number, sha))
                return {"merged": True, "sha": "c" * 40}

        ops, st = Ops(), {}
        out = rc.route_piece(piece(), [], st, ops, repo="SkyLanter/Hermes")
        self.assertEqual(out["action"], "review")
        self.assertEqual(ops.calls[0], ("review", DS, 77, SHA))
        out2 = rc.route_piece(piece(), [ds_sig(), sn_sig()], st, ops, repo="SkyLanter/Hermes")
        self.assertEqual(out2["action"], "merge")
        self.assertEqual(ops.calls[-1], ("merge", 77, SHA))
        # Same merge recorded again is not repeated.
        out3 = rc.route_piece(piece(), [ds_sig(), sn_sig()], st, ops, repo="SkyLanter/Hermes")
        self.assertFalse(out3["done"])
        self.assertEqual(ops.calls.count(("merge", 77, SHA)), 1)

        conflict_ops, st2 = Ops(), {}
        out = rc.route_piece(piece(mergeable="CONFLICTING"), [ds_sig(), sn_sig()], st2,
                             conflict_ops, repo="SkyLanter/Hermes")
        self.assertEqual(out["action"], "send_back")
        self.assertFalse(any(c[0] == "merge" for c in conflict_ops.calls))


class RoutePieceReviewIdempotencyTests(unittest.TestCase):
    class Ops:
        def __init__(self):
            self.calls = []

        def review(self, reviewer, number, sha):
            self.calls.append(("review", reviewer, number, sha))

        def send_back(self, number, sha, reason):
            self.calls.append(("send_back", number, sha, reason))

        def merge(self, number, sha):
            self.calls.append(("merge", number, sha))
            return {"merged": True, "sha": sha}

    def _key(self, sha=SHA):
        return rc.state_key("SkyLanter/Hermes", 77, sha)

    def test_repeated_ticks_on_same_sha_dispatch_review_once(self):
        ops, st = self.Ops(), {}
        out1 = rc.route_piece(piece(), [], st, ops, repo="SkyLanter/Hermes", now=1)
        self.assertTrue(out1["done"])
        self.assertEqual(out1["action"], "review")
        for tick in range(2, 6):
            out = rc.route_piece(piece(), [], st, ops, repo="SkyLanter/Hermes", now=tick)
            self.assertEqual(out["action"], "review")
            self.assertFalse(out["done"])
            self.assertEqual(out["reason"], "review in flight")
        self.assertEqual(ops.calls, [("review", DS, 77, SHA)])
        rec = st["chain"][self._key()]
        self.assertEqual(rec["status"], "reviewing")
        self.assertEqual(rec["reviewer"], DS)
        self.assertEqual(rec["attempts"], 1)
        self.assertEqual(len(rec["history"]), 1)

    def test_new_sha_redispatches_review(self):
        ops, st = self.Ops(), {}
        rc.route_piece(piece(), [], st, ops, repo="SkyLanter/Hermes", now=1)
        out = rc.route_piece(piece(headRefOid=OTHER), [], st, ops, repo="SkyLanter/Hermes", now=2)
        self.assertTrue(out["done"])
        self.assertEqual(out["sha"], OTHER)
        self.assertEqual(ops.calls, [("review", DS, 77, SHA), ("review", DS, 77, OTHER)])
        self.assertEqual(st["chain"][self._key(OTHER)]["attempts"], 1)
        self.assertEqual(st["chain"][self._key(SHA)]["attempts"], 1)

    def test_review_finish_dispatches_next_and_fail_sends_back(self):
        ops, st = self.Ops(), {}
        rc.route_piece(piece(), [], st, ops, repo="SkyLanter/Hermes", now=1)
        # DeepSeek PASS finishes its review: Sonnet is dispatched once, then in flight.
        out = rc.route_piece(piece(), [ds_sig()], st, ops, repo="SkyLanter/Hermes", now=2)
        self.assertTrue(out["done"])
        self.assertEqual((out["action"], out["reviewer"]), ("review", SN))
        out = rc.route_piece(piece(), [ds_sig()], st, ops, repo="SkyLanter/Hermes", now=3)
        self.assertFalse(out["done"])
        self.assertEqual(out["reason"], "review in flight")
        self.assertEqual(ops.calls, [("review", DS, 77, SHA), ("review", SN, 77, SHA)])
        self.assertEqual(st["chain"][self._key()]["attempts"], 2)

        # A FAIL finishes the review and sends back once; later ticks do not repeat it.
        fail_ops, fail_st = self.Ops(), {}
        rc.route_piece(piece(), [], fail_st, fail_ops, repo="SkyLanter/Hermes", now=1)
        out = rc.route_piece(piece(), [ds_sig(verdict="FAIL: bug")], fail_st, fail_ops,
                             repo="SkyLanter/Hermes", now=2)
        self.assertEqual(out["action"], "send_back")
        out = rc.route_piece(piece(), [ds_sig(verdict="FAIL: bug")], fail_st, fail_ops,
                             repo="SkyLanter/Hermes", now=3)
        self.assertFalse(out["done"])
        self.assertEqual([c[0] for c in fail_ops.calls], ["review", "send_back"])


class OnPieceReadyTests(unittest.TestCase):
    def test_routes_non_priority_pr_through_hook(self):
        launched = []

        def launcher(argv, cwd, log_path, timeout_s=None):
            launched.append((argv, log_path))
            return {"pid": os.getpid(), "rc": None, "log": log_path}

        with tempfile.TemporaryDirectory() as tmp:
            # Plan opened_prs entries carry "num" (not "number").
            pr = {"num": 987, "repo": "SkyLanter/Hermes", "headRefOid": SHA,
                  "title": "ready piece", "headRefName": "feat/auto-review-chain"}
            res = rc.on_piece_ready(tmp, pr, repo_dir=str(ROOT), state_root=tmp,
                                    launcher=launcher)
            self.assertTrue(res["triggered"], res)
            self.assertEqual(res["reason"], "launched")
            self.assertEqual(len(launched), 1)
            self.assertIn("review_loop.py", " ".join(launched[0][0]))
            # Second call for the same head does not launch again.
            res2 = rc.on_piece_ready(tmp, pr, repo_dir=str(ROOT), state_root=tmp,
                                     launcher=launcher)
            self.assertFalse(res2["triggered"])
            self.assertEqual(res2["reason"], "already triggered")


class ReviewLoopSignatureGateTests(unittest.TestCase):
    def test_default_reviewers_are_deepseek_then_sonnet(self):
        self.assertEqual(review_loop.REVIEWERS, (DS, SN))
        self.assertIn("claude-sonnet-5-6", review_loop.DEFAULT_REVIEWER_CMD_2)

    def test_pass_without_valid_signature_never_merges(self):
        merged = []
        loop = review_loop.ReviewLoop(
            pr=5,
            resolve_head=lambda pr: SHA,
            run_reviewer=lambda reviewer, pr, sha, rnd: review_loop.ReviewOutcome(
                review_loop.PASS, (), model="no-version-model"),
            apply_fix=lambda *a: None,
            merge=lambda pr, sha: merged.append((pr, sha)) or "c" * 40,
        )
        res = loop.run()
        self.assertEqual(res.status, "failed")
        self.assertIn("signature", res.report_line)
        self.assertEqual(merged, [])


class WorkflowAutoGateTests(unittest.TestCase):
    def test_signature_must_have_pt_time_and_model_version(self):
        good = rc.make_signature(DS, SHA, "PASS", now=0)
        sig = wa.parse_signature(good)
        sn = wa.parse_signature(rc.make_signature(SN, SHA, "PASS", now=0))
        # One signature never passes; the pair from both required reviewers does.
        self.assertFalse(wa.review_passed(sig, SHA))
        self.assertTrue(wa.review_passed([sig, sn], SHA))
        self.assertFalse(wa.review_passed([rc.parse_signature(good.replace(" PT", "")), sn], SHA))
        self.assertFalse(wa.review_passed([rc.parse_signature(good.replace(
            "deepseek-v4.1-flash-1214", "deepseek")), sn], SHA))

    def test_merge_gate_blocks_conflict_and_requires_boss_ok(self):
        pr = dict(piece(number=12), boss_ok=True, boss_ok_sha=SHA)
        pair = [wa.parse_signature(rc.make_signature(DS, SHA, "PASS", now=0)),
                wa.parse_signature(rc.make_signature(SN, SHA, "PASS", now=0))]
        checks = [{"conclusion": "SUCCESS"}]
        self.assertIsNone(wa.merge_block_reason(pr, {}, pair, checks, now=100))
        # Two valid signatures alone never merge to main without boss_ok for this head sha.
        self.assertEqual(wa.merge_block_reason(piece(number=12, boss_ok=False, boss_ok_sha=""), {}, pair, checks, now=100), "no boss_ok")
        self.assertEqual(wa.merge_block_reason(dict(pr, boss_ok_sha=OTHER), {}, pair, checks, now=100),
                         "no boss_ok")
        self.assertEqual(wa.merge_block_reason(dict(pr, mergeable="CONFLICTING"), {}, pair, checks, now=100),
                         "merge conflict")
        self.assertEqual(wa.merge_block_reason(dict(pr, mergeStateStatus="DIRTY"), {}, pair, checks, now=100),
                         "merge conflict")
        self.assertEqual(wa.merge_block_reason(dict(pr, mergeable=None), {}, pair, checks, now=100),
                         "mergeability unknown")


if __name__ == "__main__":
    unittest.main(verbosity=2)
