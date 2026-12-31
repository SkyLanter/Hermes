#!/usr/bin/env python3
"""Audit tests for the review loop gate (o-9efc1da76662-p1s5r1).

Covers the gate defects:
- merge conflict must never reach merge (workflow_auto + pr_review_loop)
- review order: DeepSeek 1214 first, then the Claude reviewer (Sonnet 5.6) on the same head SHA
- FAIL sends the PR back to fix
- signature check before merge (signature gate + workflow_auto)
- review signature gate: dismissed reviews and field stitching never pass
- pr_review_loop_cli maps a sonnet-5.6 reviewer entry into the Claude slot

Run: python -m unittest tests/test_review_loop_gate_audit.py -v
"""
import copy
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH = ROOT / "orchestrator"
for p in (str(ROOT), str(ORCH)):
    if p not in sys.path:
        sys.path.insert(0, p)

import workflow_auto as wa  # noqa: E402
import pr_review_loop as eng  # noqa: E402
import pr_review_loop_cli as cli  # noqa: E402

SHA_A = "a1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0"
SHA_B = "b1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0"
GATE_JS = ROOT / ".github" / "scripts" / "review_signature_gate.js"

SIG = "\n".join([
    "Reviewer: DeepSeek 1214",
    "Model: DeepSeek V4.1 Flash 1214",
    "Commit reviewed: " + SHA_A,
    "Date (PT): 2026-12-27 12:00 PT",
    "Verdict: PASS",
    "Signed-off: DeepSeek 1214",
])

NODE_RUN = (
    "const g = require(process.env.GATE_JS);"
    "const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
    "process.stdout.write(JSON.stringify(g.decide(input)));"
)


def run_gate(payload):
    proc = subprocess.run(
        ["node", "-e", NODE_RUN], input=json.dumps(payload),
        capture_output=True, text=True, env=dict(os.environ, GATE_JS=str(GATE_JS)), timeout=60)
    if proc.returncode != 0:
        raise AssertionError("node helper failed: " + proc.stderr[:500])
    return json.loads(proc.stdout)


def pr_obj(sha=SHA_A, **extra):
    pr = {
        "number": 20, "state": "OPEN", "isDraft": False, "merged": False,
        "headRefOid": sha, "baseRefName": "main", "files": ["orchestrator/x.py"],
        "boss_ok": True, "boss_ok_sha": sha,
        "mergeable": True, "mergeStateStatus": "CLEAN",
    }
    pr.update(extra)
    return pr


SIG_PASS_DICT = wa.parse_signature(SIG)


class WorkflowAutoConflictTests(unittest.TestCase):
    def checks(self):
        return [{"conclusion": "SUCCESS"}]

    def test_mergeable_false_blocks_merge(self):
        self.assertEqual(
            wa.merge_block_reason(pr_obj(mergeable=False), {}, SIG_PASS_DICT, self.checks(), now=1000),
            "merge conflict")

    def test_dirty_merge_state_blocks_merge(self):
        self.assertEqual(
            wa.merge_block_reason(pr_obj(mergeStateStatus="DIRTY"), {}, SIG_PASS_DICT, self.checks(), now=1000),
            "merge conflict")

    def test_mergeable_state_dirty_blocks_merge(self):
        self.assertEqual(
            wa.merge_block_reason(pr_obj(mergeable_state="dirty"), {}, SIG_PASS_DICT, self.checks(), now=1000),
            "merge conflict")

    def test_mergeable_true_still_passes(self):
        self.assertIsNone(
            wa.merge_block_reason(pr_obj(mergeable=True, mergeStateStatus="CLEAN"), {}, SIG_PASS_DICT,
                                  self.checks(), now=1000))

    def test_mergeable_conflicting_string_blocks_merge(self):
        # Live gh pr view --json mergeable returns the string enum, not a bool.
        self.assertEqual(
            wa.merge_block_reason(pr_obj(mergeable="CONFLICTING", mergeStateStatus="CLEAN"), {},
                                  SIG_PASS_DICT, self.checks(), now=1000),
            "merge conflict")
        self.assertTrue(wa.merge_conflict({"mergeable": "CONFLICTING"}))
        self.assertTrue(wa.merge_conflict({"mergeable": " conflicting "}))
        self.assertTrue(eng.merge_conflict({"mergeable": "CONFLICTING"}))
        self.assertTrue(eng.merge_conflict({"mergeable": False}))
        self.assertFalse(eng.merge_conflict({"mergeable": "MERGEABLE"}))
        self.assertFalse(eng.merge_conflict({"mergeable": "UNKNOWN"}))

    def test_unknown_mergeability_waits_instead_of_merging(self):
        cases = []
        for extra in (
            {"mergeable": None, "mergeStateStatus": ""},
            {"mergeable": None, "mergeStateStatus": "UNKNOWN"},
            {"mergeable": "UNKNOWN", "mergeStateStatus": "UNKNOWN"},
            {"mergeable": "UNKNOWN", "mergeStateStatus": ""},
            {"mergeStateStatus": ""},               # mergeable key missing
            {"mergeable": "", "mergeStateStatus": "UNKNOWN"},
        ):
            pr = pr_obj(**extra)
            if "mergeable" not in extra:
                pr.pop("mergeable", None)
            cases.append((extra, pr))
        for extra, pr in cases:
            reason = wa.merge_block_reason(pr, {}, SIG_PASS_DICT, self.checks(), now=1000)
            self.assertEqual(reason, "mergeability unknown", (extra, reason))
            self.assertTrue(wa.mergeability_unknown(pr), extra)
            self.assertTrue(eng.mergeability_unknown(pr), extra)

    def test_record_without_mergeability_fields_is_blocked(self):
        # A record with no mergeability keys at all (an older producer that
        # never fetched them) is unknown, not safe: missing data must never be
        # treated as mergeable, so the gate waits and auto-merge never fires.
        pr = pr_obj()
        for key in ("mergeable", "mergeStateStatus", "mergeable_state", "mergeableStatus"):
            pr.pop(key, None)
        self.assertTrue(wa.mergeability_unknown(pr))
        self.assertTrue(eng.mergeability_unknown(pr))
        self.assertEqual(wa.merge_block_reason(pr, {}, SIG_PASS_DICT, self.checks(), now=1000),
                         "mergeability unknown")

        class GH:
            def __init__(self):
                self.calls = []
            def merge(self, number, sha):
                self.calls.append((number, sha))
            def get_pr(self, number):
                return {"state": "MERGED", "merged": True}
        gh = GH()
        merged = wa.auto_merge([pr], {"20": SIG_PASS_DICT}, {}, gh,
                               checks_for=lambda n, s: self.checks(), now=1000)
        self.assertEqual(merged, [])
        self.assertEqual(gh.calls, [])

    def test_legacy_record_with_conflict_flag_still_blocks(self):
        pr = pr_obj()
        for key in ("mergeable", "mergeStateStatus"):
            pr.pop(key, None)
        pr["has_conflict"] = True
        self.assertEqual(wa.merge_block_reason(pr, {}, SIG_PASS_DICT, self.checks(), now=1000),
                         "merge conflict")

    def test_known_merge_state_with_unknown_mergeable_still_waits(self):
        for state in ("CLEAN", "BLOCKED"):
            self.assertEqual(
                wa.merge_block_reason(pr_obj(mergeable=None, mergeStateStatus=state), {},
                                      SIG_PASS_DICT, self.checks(), now=1000),
                "mergeability unknown")
            self.assertEqual(
                wa.merge_block_reason(pr_obj(mergeable="UNKNOWN", mergeStateStatus=state), {},
                                      SIG_PASS_DICT, self.checks(), now=1000),
                "mergeability unknown")

    def test_auto_merge_never_calls_merge_on_conflict(self):
        class GH:
            def __init__(self):
                self.calls = []
            def merge(self, number, sha):
                self.calls.append((number, sha))
            def get_pr(self, number):
                return {"state": "MERGED", "merged": True}
        gh = GH()
        sigs = {"20": SIG_PASS_DICT}
        merged = wa.auto_merge([pr_obj(mergeable=False)], sigs, {}, gh, checks_for=lambda n, s: self.checks(), now=1000)
        self.assertEqual(merged, [])
        self.assertEqual(gh.calls, [])

    def test_auto_merge_never_calls_merge_on_conflicting_string(self):
        class GH:
            def __init__(self):
                self.calls = []
            def merge(self, number, sha):
                self.calls.append((number, sha))
            def get_pr(self, number):
                return {"state": "MERGED", "merged": True}
        gh = GH()
        sigs = {"20": SIG_PASS_DICT}
        merged = wa.auto_merge([pr_obj(mergeable="CONFLICTING", mergeStateStatus="CLEAN")], sigs, {}, gh,
                               checks_for=lambda n, s: self.checks(), now=1000)
        self.assertEqual(merged, [])
        self.assertEqual(gh.calls, [])

    def test_auto_merge_waits_on_unknown_mergeability(self):
        class GH:
            def __init__(self):
                self.calls = []
            def merge(self, number, sha):
                self.calls.append((number, sha))
            def get_pr(self, number):
                return {"state": "MERGED", "merged": True}
        for extra in ({"mergeable": None, "mergeStateStatus": "UNKNOWN"},
                      {"mergeable": "UNKNOWN", "mergeStateStatus": ""},
                      {"mergeable": None, "mergeStateStatus": ""}):
            gh = GH()
            sigs = {"20": SIG_PASS_DICT}
            merged = wa.auto_merge([pr_obj(**extra)], sigs, {}, gh,
                                   checks_for=lambda n, s: self.checks(), now=1000)
            self.assertEqual(merged, [], extra)
            self.assertEqual(gh.calls, [], extra)


class _FakeAdapters:
    """Minimal scripted adapter for the real state machine."""
    def __init__(self):
        self.pr = {"number": 20, "title": "t", "state": "OPEN", "isDraft": False,
                   "headRefOid": SHA_A, "merged": False, "mergeable": True,
                   "mergeStateStatus": "CLEAN", "checks": [{"name": "ci", "conclusion": "SUCCESS"}],
                   "boss_ok": True, "boss_ok_sha": SHA_A, "body": ""}
        self.reviews = []
        self.fixes = []
        self.merges = []
        self.review_q = {"deepseek": [], "opus": []}

    def get_pr(self, number):
        return copy.deepcopy(self.pr)

    def review(self, reviewer, number, sha, pr):
        self.reviews.append((reviewer, sha))
        if not self.review_q[reviewer]:
            return {"verdict": "error", "sha": sha, "why": "no script"}
        return copy.deepcopy(self.review_q[reviewer].pop(0))

    def fix(self, reviewer, number, sha, notes, pr):
        self.fixes.append((reviewer, sha))
        self.pr["headRefOid"] = SHA_B
        self.pr["boss_ok_sha"] = SHA_B
        return {"pushed": True, "new_sha": SHA_B}

    def merge(self, number, sha, pr):
        self.merges.append((number, sha))
        self.pr["state"] = "MERGED"
        self.pr["merged"] = True
        return {"merged": True, "merge_sha": sha}

    def report(self, payload):
        pass


class ReviewLoopGateTests(unittest.TestCase):
    def make(self):
        tmp = tempfile.mkdtemp(prefix="rlgate-")
        ad = _FakeAdapters()
        loop = eng.PrReviewLoop(Path(tmp) / "state.json", ad,
                                {"require_checks": True, "merge_policy": "boss_ok"}, now=1000)
        return loop, ad, tmp

    def test_deepseek_first_then_claude_same_sha(self):
        loop, ad, _ = self.make()
        ad.review_q["deepseek"].append({"verdict": "pass", "sha": SHA_A})
        ad.review_q["opus"].append({"verdict": "pass", "sha": SHA_A})
        for _ in range(6):
            loop.tick([20])
        self.assertEqual([r[0] for r in ad.reviews], ["deepseek", "opus"])
        self.assertTrue(all(r[1] == SHA_A for r in ad.reviews))
        self.assertEqual(ad.merges, [(20, SHA_A)])

    def test_opus_pass_on_other_sha_is_rejected(self):
        loop, ad, _ = self.make()
        ad.review_q["deepseek"].append({"verdict": "pass", "sha": SHA_A})
        ad.review_q["opus"].append({"verdict": "pass", "sha": SHA_B})
        res = loop.tick([20])
        self.assertEqual(res["prs"][0]["stage"], "opus_review")
        for _ in range(3):
            res = loop.tick([20])
        self.assertIn("opus", [r[0] for r in ad.reviews])
        self.assertEqual(ad.merges, [])
        self.assertNotEqual(res["prs"][0]["status"], "done")

    def test_fail_sends_back_to_fix_and_restarts_on_new_sha(self):
        loop, ad, _ = self.make()
        ad.review_q["deepseek"].append({"verdict": "fail", "sha": SHA_A, "detail": "bug"})
        res = loop.tick([20])
        self.assertEqual(res["prs"][0]["stage"], "deepseek_fix")
        res = loop.tick([20])
        self.assertEqual(ad.fixes, [("deepseek", SHA_A)])
        self.assertEqual(res["prs"][0]["stage"], "deepseek_review")
        self.assertEqual(res["prs"][0]["head_sha"], SHA_B)
        self.assertEqual([r for r in ad.reviews if r[0] == "opus"], [])

    def test_conflict_blocks_merge_engine(self):
        loop, ad, _ = self.make()
        ad.pr["mergeable"] = False
        ad.pr["mergeStateStatus"] = "DIRTY"
        ad.review_q["deepseek"].append({"verdict": "pass", "sha": SHA_A})
        ad.review_q["opus"].append({"verdict": "pass", "sha": SHA_A})
        loop.tick([20])
        loop.tick([20])
        res = loop.tick([20])
        self.assertEqual(ad.merges, [])
        self.assertEqual(res["prs"][0]["status"], "waiting")
        hist = loop.status()  # no history in status view; read saved state for the gate reason
        saved = json.loads((loop.state_path).read_text(encoding="utf-8"))
        self.assertIn("merge conflict", json.dumps(saved["prs"]["20"]["history"]))

    def test_no_signature_blocks_merge(self):
        self.assertEqual(
            wa.merge_block_reason(pr_obj(mergeable=True), {}, {}, [{"conclusion": "SUCCESS"}], now=1000),
            "no review")

    def test_conflicting_string_blocks_merge_engine(self):
        loop, ad, _ = self.make()
        ad.pr["mergeable"] = "CONFLICTING"
        ad.pr["mergeStateStatus"] = "CLEAN"
        ad.review_q["deepseek"].append({"verdict": "pass", "sha": SHA_A})
        ad.review_q["opus"].append({"verdict": "pass", "sha": SHA_A})
        loop.tick([20])
        loop.tick([20])
        res = loop.tick([20])
        self.assertEqual(ad.merges, [])
        self.assertEqual(res["prs"][0]["status"], "waiting")
        saved = json.loads((loop.state_path).read_text(encoding="utf-8"))
        self.assertIn("merge conflict", json.dumps(saved["prs"]["20"]["history"]))

    def test_unknown_mergeability_waits_engine(self):
        for mergeable, state in ((None, "UNKNOWN"), ("UNKNOWN", ""), (None, "")):
            loop, ad, _ = self.make()
            ad.pr["mergeable"] = mergeable
            ad.pr["mergeStateStatus"] = state
            ad.review_q["deepseek"].append({"verdict": "pass", "sha": SHA_A})
            ad.review_q["opus"].append({"verdict": "pass", "sha": SHA_A})
            loop.tick([20])
            loop.tick([20])
            res = loop.tick([20])
            self.assertEqual(ad.merges, [], (mergeable, state))
            self.assertEqual(res["prs"][0]["status"], "waiting", (mergeable, state))
            saved = json.loads((loop.state_path).read_text(encoding="utf-8"))
            self.assertIn("mergeability unknown", json.dumps(saved["prs"]["20"]["history"]))


class SignatureGateTests(unittest.TestCase):
    def test_valid_signature_passes(self):
        out = run_gate({"eventName": "workflow_dispatch", "mode": "enforce",
                        "pr": {"number": 1, "draft": False, "labels": [], "head": {"sha": SHA_A}},
                        "body": SIG, "comments": [], "reviews": []})
        self.assertEqual(out["exitCode"], 0, out)

    def test_dismissed_review_does_not_count(self):
        out = run_gate({"eventName": "pull_request_review", "mode": "enforce",
                        "pr": {"number": 1, "draft": False, "labels": ["ready-to-merge"], "head": {"sha": SHA_A}},
                        "body": "", "comments": [],
                        "reviews": [{"body": SIG, "state": "DISMISSED"}]})
        self.assertEqual(out["exitCode"], 1, out)

    def test_stale_pass_cannot_be_rebound_by_later_commit_comment(self):
        stale = SIG.replace(SHA_A, SHA_B)
        out = run_gate({"eventName": "workflow_dispatch", "mode": "enforce",
                        "pr": {"number": 1, "draft": False, "labels": [], "head": {"sha": SHA_A}},
                        "body": stale, "comments": [{"body": "Commit reviewed: " + SHA_A}], "reviews": []})
        self.assertEqual(out["exitCode"], 1, out)

    def test_partial_verdict_comment_does_not_inherit_body_fields(self):
        out = run_gate({"eventName": "workflow_dispatch", "mode": "enforce",
                        "pr": {"number": 1, "draft": False, "labels": [], "head": {"sha": SHA_A}},
                        "body": SIG, "comments": [{"body": "Verdict: PASS"}], "reviews": []})
        self.assertEqual(out["exitCode"], 1, out)

    def test_full_newer_signature_for_head_passes(self):
        out = run_gate({"eventName": "workflow_dispatch", "mode": "enforce",
                        "pr": {"number": 1, "draft": False, "labels": [], "head": {"sha": SHA_A}},
                        "body": "", "comments": [{"body": SIG}], "reviews": []})
        self.assertEqual(out["exitCode"], 0, out)


class CliConfigTests(unittest.TestCase):
    def test_sonnet_reviewer_maps_to_claude_slot(self):
        d = Path(tempfile.mkdtemp(prefix="rvcfg-"))
        (d / "reviewer.json").write_text(json.dumps({
            "enabled": False, "require_all": True,
            "reviewers": [
                {"name": "deepseek-1214", "provider": "custom:openkodo",
                 "model": "deepseek-v4.1-flash-1214", "cli": "hermes"},
                {"name": "sonnet-5.6", "provider": "claude-cli",
                 "model": "sonnet-5.6", "cli": "claude"},
            ],
        }), encoding="utf-8")
        cfg = cli.default_config(str(d))
        self.assertEqual(cfg["reviewers"]["deepseek"]["model"], "deepseek-v4.1-flash-1214")
        self.assertIn("opus", cfg["reviewers"], cfg["reviewers"])
        self.assertEqual(cfg["reviewers"]["opus"]["model"], "sonnet-5.6")

    def test_live_get_pr_requests_mergeable(self):
        ad = cli.LiveAdapters("SkyLanter/Hermes", {"boss_login": "SkyLanter"})
        seen = {}
        def fake_gh(args, timeout=90):
            seen["args"] = args
            return json.dumps({
                "number": 20, "title": "t", "state": "OPEN", "isDraft": False,
                "headRefOid": SHA_A, "mergedAt": None, "mergeCommit": None,
                "mergeable": "CONFLICTING", "mergeStateStatus": "CLEAN",
                "body": "", "author": {"login": "someone"}, "comments": [],
                "statusCheckRollup": [],
            })
        ad._gh = fake_gh
        orig = cli._gh
        cli._gh = fake_gh
        try:
            pr = ad.get_pr(20)
        finally:
            cli._gh = orig
        self.assertIn("mergeable", seen["args"][-1])
        self.assertEqual(pr.get("mergeable"), "CONFLICTING")
        self.assertEqual(pr.get("mergeStateStatus"), "CLEAN")
        # The gate must treat the live string shape as a conflict.
        self.assertTrue(wa.merge_conflict(pr))
        self.assertTrue(eng.merge_conflict(pr))


if __name__ == "__main__":
    unittest.main()
