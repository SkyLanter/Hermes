"""Unit tests for the automatic PR review-fix loop engine (orchestrator/pr_review_loop.py).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_pr_review_loop.py" -v

All reviewer, fixer, merge and PR data come from a scripted fake adapter, so the tests
run offline on any host and exercise the real state machine and state persistence.
"""
import copy
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORCH = HERE.parent
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import pr_review_loop as eng  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40


def _sig_body(sha):
    return ("## Review signature\n\nReviewer: DeepSeek 1214 + Sonnet 5.6\n"
            "Model: deepseek-v4.1-flash-1214 + sonnet-5.6\n"
            f"Commit reviewed: {sha}\nDate (PT): 2026-12-27 15:00 PT\n"
            "Verdict: PASS\nSigned-off: DeepSeek 1214 + Sonnet 5.6\n")


def _pr(sha, number=12):
    return {
        "number": number, "title": "Test PR", "state": "OPEN", "isDraft": False,
        "headRefOid": sha, "merged": False, "checks": [{"name": "ci", "conclusion": "SUCCESS"}],
        "boss_ok": True, "boss_ok_sha": sha, "body": _sig_body(sha), "mergeable": "MERGEABLE",
    }


class FakeAdapters:
    """Scripted adapters. Queue items are dicts, Exceptions (raised) or callables(fake, number, sha)."""

    def __init__(self, sha=SHA_A, number=12):
        self.prs = {number: _pr(sha, number)}
        self.review_q = {"deepseek": [], "sonnet": []}
        self.fix_q = {"deepseek": [], "sonnet": []}
        self.merge_q = []
        self.sign_q = []
        self.calls = []
        self.report_calls = []

    # script helpers
    def pass_at(self, reviewer, sha=None):
        item = {"verdict": "pass"}
        if sha:
            item["sha"] = sha
        self.review_q[reviewer].append(item)

    def fail_at(self, reviewer, sha=None, notes="fix these"):
        item = {"verdict": "fail", "detail": notes}
        if sha:
            item["sha"] = sha
        self.review_q[reviewer].append(item)

    def push_to(self, new_sha, approve=True):
        def _do(fake, number, sha):
            fake.prs[number]["headRefOid"] = new_sha
            fake.prs[number]["body"] = _sig_body(new_sha)
            if approve:
                fake.prs[number]["boss_ok_sha"] = new_sha
            return {"pushed": True, "new_sha": new_sha}
        return _do

    # adapter methods
    def get_pr(self, number):
        pr = self.prs.get(number)
        return copy.deepcopy(pr) if pr else None

    def review(self, reviewer, number, sha, pr):
        self.calls.append(("review", reviewer, number, sha))
        q = self.review_q[reviewer]
        item = q.pop(0) if q else {"verdict": "error", "why": "no scripted review"}
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(self, number, sha)
        out = dict(item)
        out.setdefault("sha", sha)
        return out

    def fix(self, reviewer, number, sha, notes, pr):
        self.calls.append(("fix", reviewer, number, sha, notes))
        q = self.fix_q[reviewer]
        item = q.pop(0) if q else {"pushed": False, "error": "no scripted fix"}
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(self, number, sha)
        if isinstance(item, dict) and item.get("pushed") and item.get("new_sha"):
            self.prs[number]["headRefOid"] = item["new_sha"]
            self.prs[number]["body"] = _sig_body(item["new_sha"])
            if item.get("approve", True):
                self.prs[number]["boss_ok_sha"] = item["new_sha"]
        return dict(item)

    def merge(self, number, sha, pr):
        self.calls.append(("merge", number, sha))
        item = self.merge_q.pop(0) if self.merge_q else {"merged": True, "merge_sha": sha}
        if isinstance(item, Exception):
            raise item
        if item.get("merged"):
            self.prs[number].update(state="MERGED", merged=True, mergedAt="2026-12-26T00:00:00Z",
                                    headRefOid=item.get("merge_sha", sha))
        return dict(item)

    def sign_review(self, number, sha, rec, pr):
        self.calls.append(("sign_review", number, sha))
        item = self.sign_q.pop(0) if self.sign_q else {"ok": True}
        if isinstance(item, Exception):
            raise item
        self.prs[number]["body"] = _sig_body(sha)
        return {"ok": True}

    def report(self, payload):
        self.report_calls.append(dict(payload))


class LoopTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "loop-state.json"
        self.fake = FakeAdapters()
        self.cfg = {"repo": "SkyLanter/Hermes", "priority_prs": [12]}
        self.now = [1000.0]

    def tearDown(self):
        self.tmp.cleanup()

    def make_loop(self, **cfg_over):
        cfg = dict(self.cfg)
        cfg.update(cfg_over)
        return eng.PrReviewLoop(self.state_path, self.fake, cfg, now=lambda: self.now[0])

    def step(self, loop, number=12):
        return loop.tick([number])["prs"][0]

    def run_until(self, loop, number=12, max_ticks=12):
        last = None
        for _ in range(max_ticks):
            last = self.step(loop, number)
            if last["stage"] in ("done", "blocked"):
                return last
        self.fail(f"loop did not settle in {max_ticks} ticks: {last}")

    def reviews(self, reviewer=None):
        return [c for c in self.fake.calls if c[0] == "review" and (reviewer is None or c[1] == reviewer)]

    def merges(self):
        return [c for c in self.fake.calls if c[0] == "merge"]


class HappyPathTests(LoopTestBase):
    def test_pass_both_reviewers_same_sha_then_merge_and_report(self):
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        loop = self.make_loop()
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(res["status"], "done")
        self.assertEqual(self.reviews("deepseek"), [("review", "deepseek", 12, SHA_A)])
        self.assertEqual(self.reviews("sonnet"), [("review", "sonnet", 12, SHA_A)])
        self.assertEqual(self.merges(), [("merge", 12, SHA_A)])
        self.assertEqual(len(self.fake.report_calls), 1)
        self.assertEqual(self.fake.report_calls[0]["event"], "merged")
        self.assertEqual(self.fake.report_calls[0]["merged_sha"], SHA_A)

    def test_deepseek_fail_fix_push_re_review_then_pass(self):
        self.fake.fail_at("deepseek", notes="rename the helper")
        self.fake.fix_q["deepseek"].append(self.fake.push_to(SHA_B))
        self.fake.pass_at("deepseek")  # on SHA_B
        self.fake.pass_at("sonnet")      # on SHA_B
        loop = self.make_loop()
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.reviews("deepseek"), [
            ("review", "deepseek", 12, SHA_A), ("review", "deepseek", 12, SHA_B)])
        self.assertEqual(self.reviews("sonnet"), [("review", "sonnet", 12, SHA_B)])
        fixes = [c for c in self.fake.calls if c[0] == "fix"]
        self.assertEqual(len(fixes), 1)
        self.assertEqual(fixes[0][1:4], ("deepseek", 12, SHA_A))
        self.assertIn("rename the helper", fixes[0][4])
        self.assertEqual(self.merges(), [("merge", 12, SHA_B)])
        self.assertEqual(res["head_sha"], SHA_B)

    def test_sonnet_fail_fix_pushes_new_sha_and_returns_to_deepseek(self):
        self.fake.pass_at("deepseek")   # SHA_A
        self.fake.fail_at("sonnet", notes="whoops")
        self.fake.fix_q["sonnet"].append(self.fake.push_to(SHA_B))
        self.fake.pass_at("deepseek")   # SHA_B
        self.fake.pass_at("sonnet")       # SHA_B
        loop = self.make_loop()
        # tick 1: deepseek pass A; tick 2: sonnet fail A -> sonnet_fix; tick 3: fix pushes B -> deepseek_review
        self.step(loop)  # deepseek pass
        self.step(loop)  # sonnet fail -> sonnet_fix
        self.assertEqual(loop.state["prs"]["12"]["stage"], "sonnet_fix")
        self.step(loop)  # fix push B
        rec = loop.state["prs"]["12"]
        self.assertEqual(rec["stage"], "deepseek_review")
        self.assertIsNone(rec["deepseek"]["verdict"])  # old PASS on SHA_A is invalidated
        self.assertEqual(rec["deepseek"]["sha"], None)
        self.assertEqual(rec["head_sha"], SHA_B)
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.reviews("deepseek"), [
            ("review", "deepseek", 12, SHA_A), ("review", "deepseek", 12, SHA_B)])
        self.assertEqual(self.reviews("sonnet"), [
            ("review", "sonnet", 12, SHA_A), ("review", "sonnet", 12, SHA_B)])
        self.assertEqual(self.merges(), [("merge", 12, SHA_B)])


class SameShaTests(LoopTestBase):
    def test_verdict_for_other_sha_is_stale_and_never_recorded(self):
        self.fake.pass_at("deepseek", sha="f" * 40)
        self.fake.pass_at("deepseek", sha=SHA_A)
        self.fake.pass_at("sonnet")
        loop = self.make_loop()
        first = self.step(loop)
        self.assertEqual(first["step"]["event"], "stale_review")
        rec = loop.state["prs"]["12"]
        self.assertIsNone(rec["deepseek"]["verdict"])
        self.assertEqual(rec["stage"], "deepseek_review")
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.merges(), [("merge", 12, SHA_A)])

    def test_head_change_before_sonnet_resets_and_rereviews_deepseek(self):
        self.fake.pass_at("deepseek")  # SHA_A
        loop = self.make_loop()
        self.step(loop)
        self.assertEqual(loop.state["prs"]["12"]["stage"], "sonnet_review")
        self.fake.prs[12]["headRefOid"] = SHA_B
        self.fake.prs[12]["body"] = _sig_body(SHA_B)
        self.fake.prs[12]["boss_ok_sha"] = SHA_B
        self.fake.pass_at("deepseek")  # SHA_B
        self.fake.pass_at("sonnet")      # SHA_B
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.reviews("deepseek"), [
            ("review", "deepseek", 12, SHA_A), ("review", "deepseek", 12, SHA_B)])
        self.assertEqual(self.reviews("sonnet"), [("review", "sonnet", 12, SHA_B)])
        self.assertEqual(self.merges(), [("merge", 12, SHA_B)])
        events = [h["event"] for h in loop.state["prs"]["12"]["history"]]
        self.assertIn("head_changed", events)

    def test_merge_blocked_when_sonnet_pass_is_for_wrong_sha(self):
        loop = self.make_loop()
        rec = eng.new_record("SkyLanter/Hermes", 12)
        rec["head_sha"] = SHA_A
        rec["stage"] = "merge"
        rec["deepseek"].update(sha=SHA_A, verdict="pass")
        rec["sonnet"].update(sha=SHA_B, verdict="pass")
        loop.state["prs"]["12"] = rec
        self.fake.pass_at("deepseek")
        res = self.step(loop)
        self.assertEqual(res["step"]["event"], "merge_reroute")
        self.assertEqual(self.merges(), [])
        self.assertEqual(res["stage"], "deepseek_review")

    def test_merge_blocked_when_deepseek_not_passed_on_head_sha(self):
        loop = self.make_loop()
        rec = eng.new_record("SkyLanter/Hermes", 12)
        rec["head_sha"] = SHA_A
        rec["stage"] = "merge"
        rec["deepseek"].update(sha=SHA_B, verdict="pass")
        rec["sonnet"].update(sha=SHA_A, verdict="pass")
        loop.state["prs"]["12"] = rec
        self.fake.pass_at("deepseek")
        res = self.step(loop)
        self.assertEqual(res["step"]["event"], "merge_reroute")
        self.assertEqual(self.merges(), [])
        self.assertEqual(res["stage"], "deepseek_review")

    def test_stale_review_cap_blocks(self):
        for _ in range(3):
            self.fake.pass_at("deepseek", sha="e" * 40)
        loop = self.make_loop()
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("stale review cap", res["blocked_reason"])
        self.assertEqual(self.merges(), [])


class MergeGatingTests(LoopTestBase):
    def _advance_to_merge(self, loop):
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        self.step(loop)
        self.step(loop)
        rec = loop.state["prs"]["12"]
        self.assertEqual(rec["stage"], "merge")
        return rec

    def test_draft_waits_and_does_not_merge(self):
        self.fake.prs[12]["isDraft"] = True
        loop = self.make_loop()
        self._advance_to_merge(loop)
        for _ in range(3):
            res = self.step(loop)
            self.assertEqual(res["status"], "waiting")
            self.assertEqual(res["step"]["detail"], "draft")
        self.assertEqual(self.merges(), [])
        self.fake.prs[12]["isDraft"] = False
        res = self.step(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.merges(), [("merge", 12, SHA_A)])

    def test_red_or_missing_checks_wait(self):
        loop = self.make_loop()
        rec = self._advance_to_merge(loop)
        self.fake.prs[12]["checks"] = [{"name": "ci", "conclusion": "FAILURE"}]
        res = self.step(loop)
        self.assertEqual(res["step"]["detail"], "checks not green")
        self.fake.prs[12]["checks"] = []
        res = self.step(loop)
        self.assertEqual(res["step"]["detail"], "checks not green")
        self.assertEqual(self.merges(), [])
        self.assertEqual(rec["stage"], "merge")
        self.fake.prs[12]["checks"] = [{"conclusion": "SUCCESS"}, {"conclusion": "SKIPPED"}]
        res = self.step(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len(self.merges()), 1)

    def test_boss_ok_required_for_same_sha(self):
        loop = self.make_loop(merge_policy="boss_ok")
        self._advance_to_merge(loop)
        self.fake.prs[12]["boss_ok"] = False
        res = self.step(loop)
        self.assertEqual(res["step"]["detail"], "no boss ok on head sha")
        self.fake.prs[12]["boss_ok"] = True
        self.fake.prs[12]["boss_ok_sha"] = SHA_B
        res = self.step(loop)
        self.assertEqual(res["step"]["detail"], "no boss ok on head sha")
        self.assertEqual(self.merges(), [])
        self.fake.prs[12]["boss_ok_sha"] = SHA_A
        res = self.step(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.merges(), [("merge", 12, SHA_A)])

    def test_two_reviewers_policy_is_refused_and_never_merges(self):
        loop = self.make_loop(merge_policy="two_reviewers")
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("unknown merge policy", res["blocked_reason"])
        self.assertEqual(self.merges(), [])

    def test_conflicting_pr_blocks_at_merge_gate(self):
        loop = self.make_loop(merge_policy="boss_ok")
        self._advance_to_merge(loop)
        self.fake.prs[12]["mergeable"] = "CONFLICTING"
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("merge conflict", res["blocked_reason"])
        self.assertEqual(self.merges(), [])

    def test_unknown_mergeable_waits_then_merges(self):
        loop = self.make_loop(merge_policy="boss_ok")
        self._advance_to_merge(loop)
        for val in ("UNKNOWN", "unknown", "", None):
            self.fake.prs[12]["mergeable"] = val
            res = self.step(loop)
            self.assertEqual(res["stage"], "merge", f"mergeable={val!r} must wait, not block")
            self.assertEqual(res["status"], "waiting")
            self.assertEqual(res["step"]["detail"], "mergeable status unknown")
        self.assertEqual(self.merges(), [])
        self.fake.prs[12]["mergeable"] = "MERGEABLE"
        res = self.step(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len(self.merges()), 1)

    def test_sign_review_retry_then_success_same_tick(self):
        loop = self.make_loop(merge_policy="boss_ok")
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        self.fake.sign_q = [RuntimeError("gh pr edit failed"), RuntimeError("gh pr edit failed")]
        res = self.step(loop)
        self.assertEqual(res["stage"], "sonnet_review")
        res = self.step(loop)
        self.assertEqual(res["stage"], "merge")
        res = self.step(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "sign_review"]), 3)

    def test_sign_review_failure_waits_then_retries_without_second_review(self):
        loop = self.make_loop(merge_policy="boss_ok")
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        self.fake.sign_q = [RuntimeError("gh pr edit failed")] * 3
        self.step(loop)  # deepseek pass
        res = self.step(loop)  # sonnet pass, 3 sign failures -> waiting, not blocked
        self.assertEqual(res["stage"], "sonnet_review")
        self.assertEqual(res["status"], "waiting")
        self.assertEqual(res["step"]["event"], "review_sign_error")
        self.assertEqual(self.merges(), [])
        res = self.step(loop)  # retries signing only
        self.assertEqual(res["stage"], "merge")
        res = self.step(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len(self.reviews("sonnet")), 1)
        self.assertEqual(len(self.merges()), 1)

    def test_sign_review_total_cap_blocks_when_signing_keeps_failing(self):
        loop = self.make_loop(merge_policy="boss_ok", max_sign_attempts=1,
                              max_sign_total_attempts=2)
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        self.fake.sign_q = [RuntimeError("gh pr edit failed")] * 5
        self.step(loop)  # deepseek pass
        res = self.step(loop)  # sonnet pass, 1 sign failure (total 1) -> waiting
        self.assertEqual(res["stage"], "sonnet_review")
        self.assertEqual(res["status"], "waiting")
        res = self.step(loop)  # second failure hits total cap (2) -> blocked, no endless retry
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("sign attempts cap", res["blocked_reason"])
        self.assertEqual(self.merges(), [])

    def test_unknown_merge_policy_blocks_before_mergeable_or_signature_checks(self):
        loop = self.make_loop(merge_policy="two_reviewers")
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        self.fake.prs[12]["mergeable"] = None
        self.fake.prs[12]["body"] = ""
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("unknown merge policy two_reviewers", res["blocked_reason"])

    def test_blank_or_missing_signature_blocks_at_merge_gate(self):
        loop = self.make_loop(merge_policy="boss_ok")
        self._advance_to_merge(loop)
        self.fake.prs[12]["body"] = "## Review signature\n\nReviewer:\nModel:\n"
        # signing cannot repair the blank block: the merge gate blocks on the bad signature
        self.fake.sign_q = [RuntimeError("gh pr edit failed")] * 3
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("review signature", res["blocked_reason"])
        self.assertEqual(self.merges(), [])
        self.fake.prs[12]["body"] = ""
        self.fake.sign_q = [RuntimeError("gh pr edit failed")] * 3
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertEqual(self.merges(), [])

    def test_signature_for_wrong_commit_blocks_at_merge_gate(self):
        loop = self.make_loop(merge_policy="boss_ok")
        self._advance_to_merge(loop)
        self.fake.prs[12]["body"] = _sig_body(SHA_B)
        self.fake.sign_q = [RuntimeError("gh pr edit failed")] * 3
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("review signature commit does not match", res["blocked_reason"])
        self.assertEqual(self.merges(), [])

    def test_per_pr_merge_policy_override_is_explicit(self):
        loop = self.make_loop(merge_policy="boss_ok", merge_policy_overrides={"12": "two_reviewers"})
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("unknown merge policy two_reviewers", res["blocked_reason"])
        self.assertEqual(self.merges(), [])

    def test_per_pr_override_can_pin_boss_ok_under_other_run_policy(self):
        loop = self.make_loop(merge_policy="two_reviewers", merge_policy_overrides={"12": "boss_ok"})
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.merges(), [("merge", 12, SHA_A)])

    def test_auto_policy_is_refused_and_blocks_without_merge(self):
        loop = self.make_loop(merge_policy="auto")
        self._advance_to_merge(loop)
        self.fake.prs[12]["boss_ok"] = False
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("unknown merge policy", res["blocked_reason"])
        self.assertEqual(self.merges(), [])
        self.assertEqual(self.reviews("deepseek"), [("review", "deepseek", 12, SHA_A)])
        self.assertEqual(self.reviews("sonnet"), [("review", "sonnet", 12, SHA_A)])

    def test_unknown_policy_blocks_on_first_tick_without_any_calls(self):
        loop = self.make_loop(merge_policy="auto")
        rec = eng.new_record("SkyLanter/Hermes", 12)
        rec["head_sha"] = SHA_A
        rec["stage"] = "merge"
        rec["deepseek"].update(sha=SHA_A, verdict="pass")
        rec["sonnet"].update(sha=SHA_A, verdict="pass")
        loop.state["prs"]["12"] = rec
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("unknown merge policy", res["blocked_reason"])
        self.assertEqual(self.merges(), [])
        self.assertEqual(self.reviews(), [])

    def test_merge_failure_retried_then_cap_blocks(self):
        loop = self.make_loop()
        self._advance_to_merge(loop)
        self.fake.merge_q = [RuntimeError("gh down"), {"merged": False, "error": "not confirmed"},
                             {"merged": False, "error": "still not confirmed"}]
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("merge attempts cap", res["blocked_reason"])
        self.assertEqual(len(self.merges()), 3)
        self.assertEqual(len(self.fake.report_calls), 1)
        self.assertEqual(self.fake.report_calls[0]["event"], "blocked")

    def test_merge_failure_then_success(self):
        loop = self.make_loop()
        self._advance_to_merge(loop)
        self.fake.merge_q = [{"merged": False, "error": "transient"}, {"merged": True}]
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len(self.merges()), 2)


class ConcurrencyTests(LoopTestBase):
    def test_second_tick_is_busy_while_first_tick_holds_lock(self):
        loop1 = self.make_loop()
        loop2 = self.make_loop()
        seen = {}

        def deeps(fake, number, sha):
            r = loop2.tick([12])
            seen["busy"] = r.get("busy")
            seen["event"] = r["prs"][0]["step"]["event"]
            return {"verdict": "pass"}

        self.fake.review_q["deepseek"].append(deeps)
        self.fake.pass_at("sonnet")
        res = self.run_until(loop1)
        self.assertEqual(seen.get("busy"), True)
        self.assertEqual(seen.get("event"), "busy")
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.merges(), [("merge", 12, SHA_A)])
        self.assertFalse(Path(str(self.state_path) + ".lock").exists())

    def test_stale_lock_is_taken_over_and_lock_is_released(self):
        lock = Path(str(self.state_path) + ".lock")
        lock.write_text(json.dumps({"pid": 999, "at": 1000.0}), encoding="utf-8")
        loop = self.make_loop(lock_stale_s=100)
        self.fake.pass_at("deepseek")
        self.now[0] = 1050.0
        res = self.step(loop)
        self.assertEqual(res["step"]["event"], "busy")
        self.assertEqual(self.reviews("deepseek"), [])
        self.now[0] = 1200.0
        res = self.step(loop)
        self.assertEqual(res["step"]["event"], "deepseek_pass")
        self.assertFalse(lock.exists())

    def test_tick_reads_fresh_state_under_lock(self):
        loop1 = self.make_loop()
        self.fake.prs[12].update(state="CLOSED")
        self.step(loop1)  # another writer marks the PR closed in the saved state
        loop2 = self.make_loop()
        loop2.state["prs"].pop("12", None)  # stale in-memory view
        res = self.step(loop2)
        self.assertEqual(res["status"], "closed")

    def test_lock_is_refreshed_between_pr_steps(self):
        lock = Path(str(self.state_path) + ".lock")
        self.fake.prs[13] = _pr(SHA_A, 13)
        seen = {}

        def deeps12(fake, number, sha):
            self.now[0] = 1500.0
            return {"verdict": "pass"}

        def deeps13(fake, number, sha):
            seen["at"] = json.loads(lock.read_text(encoding="utf-8"))["at"]
            return {"verdict": "pass"}

        self.fake.review_q["deepseek"] = [deeps12, deeps13]
        loop = self.make_loop(priority_prs=[12, 13])
        loop.tick([12, 13])
        self.assertEqual(seen.get("at"), 1500.0)

    def test_unreadable_fresh_lock_is_busy_not_stolen(self):
        lock = Path(str(self.state_path) + ".lock")
        lock.write_text("not json", encoding="utf-8")
        loop = self.make_loop(lock_stale_s=100)
        self.fake.pass_at("deepseek")
        res = self.step(loop)
        self.assertEqual(res["step"]["event"], "busy")
        self.assertEqual(self.reviews("deepseek"), [])

    def test_old_unreadable_lock_is_taken_over_by_mtime(self):
        lock = Path(str(self.state_path) + ".lock")
        lock.write_text("not json", encoding="utf-8")
        old = time.time() - 500
        os.utime(lock, (old, old))
        loop = self.make_loop(lock_stale_s=100)
        self.fake.pass_at("deepseek")
        res = self.step(loop)
        self.assertEqual(res["step"]["event"], "deepseek_pass")
        self.assertFalse(lock.exists())

    def test_head_change_after_review_error_resets_attempts(self):
        self.fake.review_q["deepseek"] = [RuntimeError("once")]
        loop = self.make_loop(max_review_attempts=2)
        first = self.step(loop)
        self.assertEqual(first["step"]["event"], "deepseek_review_error")
        self.assertEqual(loop.state["prs"]["12"]["deepseek"]["attempts"], 1)
        self.fake.prs[12]["headRefOid"] = SHA_B
        self.fake.prs[12]["body"] = _sig_body(SHA_B)
        self.fake.prs[12]["boss_ok_sha"] = SHA_B
        self.fake.pass_at("deepseek")  # SHA_B
        self.fake.pass_at("sonnet")      # SHA_B
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(res["deepseek"]["attempts"], 1)  # attempts restarted for the new SHA
        self.assertEqual(res["deepseek"]["sha"], SHA_B)

    def test_reset_takes_state_lock_and_rereads(self):
        loop = self.make_loop(max_review_attempts=1)
        self.fake.review_q["deepseek"] = [RuntimeError("boom")]
        self.run_until(loop)
        lock = Path(str(self.state_path) + ".lock")
        lock.write_text(json.dumps({"pid": 999, "at": 1000.0}), encoding="utf-8")
        with self.assertRaises(eng.StateError):
            loop.reset(12)
        self.assertEqual(json.loads(self.state_path.read_text(encoding="utf-8"))["prs"]["12"]["stage"], "blocked")
        lock.unlink()
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        saved["prs"]["12"]["blocked_reason"] = "edited elsewhere"
        self.state_path.write_text(json.dumps(saved), encoding="utf-8")
        out = loop.reset(12)
        self.assertEqual(out["stage"], "deepseek_review")
        self.assertIsNone(out["blocked_reason"])
        self.assertFalse(lock.exists())


class ReportRetryTests(LoopTestBase):
    def test_failed_merged_report_is_retried_on_next_tick(self):
        calls = []
        orig = self.fake.report

        def flaky(payload):
            calls.append(payload)
            if len(calls) == 1:
                raise RuntimeError("disk full")
            orig(payload)

        self.fake.report = flaky
        loop = self.make_loop()
        self.fake.prs[12].update(state="MERGED", merged=True, mergedAt="2026-12-26T00:00:00Z")
        first = self.step(loop)
        self.assertEqual(first["stage"], "done")
        rec = loop.state["prs"]["12"]
        self.assertFalse(rec["reported"]["merged"])
        self.assertEqual(len(self.fake.report_calls), 0)
        self.step(loop)
        rec = loop.state["prs"]["12"]
        self.assertTrue(rec["reported"]["merged"])
        self.assertEqual(len(self.fake.report_calls), 1)
        self.assertIsNone(rec.get("last_report_error"))

    def test_failed_blocked_report_is_retried_on_next_tick(self):
        calls = []
        orig = self.fake.report

        def flaky(payload):
            calls.append(payload)
            if len(calls) == 1:
                raise RuntimeError("disk full")
            orig(payload)

        self.fake.report = flaky
        loop = self.make_loop(max_review_attempts=1)
        self.fake.review_q["deepseek"] = [RuntimeError("boom")]
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertEqual(len(self.fake.report_calls), 0)
        self.step(loop)
        self.assertEqual(len(self.fake.report_calls), 1)
        self.assertEqual(self.fake.report_calls[0]["event"], "blocked")


class GetPrRetryTests(LoopTestBase):
    def test_transient_get_pr_errors_retried_then_recovered(self):
        orig = self.fake.get_pr
        n = {"c": 0}

        def flaky(number):
            n["c"] += 1
            if n["c"] <= 2:
                raise RuntimeError("network")
            return orig(number)

        self.fake.get_pr = flaky
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        loop = self.make_loop(max_transient_errors=5)
        first = self.step(loop)
        self.assertEqual(first["step"]["event"], "get_pr_error")
        self.assertEqual(first["stage"], "deepseek_review")
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")

    def test_get_pr_errors_block_at_cap(self):
        def always(number):
            raise RuntimeError("down")

        self.fake.get_pr = always
        loop = self.make_loop(max_transient_errors=2)
        first = self.step(loop)
        self.assertEqual(first["step"]["event"], "get_pr_error")
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("get_pr failed 2 times", res["blocked_reason"])


class LiveAdapterTests(unittest.TestCase):
    def setUp(self):
        import pr_review_loop_cli as cli
        self.cli = cli
        self.cfg = {"boss_login": "SkyLanter", "reviewers": {}, "fix_commands": {}, "report_file": ""}
        self.ad = cli.LiveAdapters("SkyLanter/Hermes", self.cfg)

    def _pr_json(self, body="", author="SkyLanter", comments=None):
        return json.dumps({"number": 42, "title": "T", "state": "OPEN", "isDraft": False,
                           "headRefOid": SHA_A, "mergedAt": None, "body": body,
                           "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                           "author": {"login": author}, "comments": comments or [],
                           "statusCheckRollup": []})

    def _get_pr(self, payload):
        from unittest import mock
        with mock.patch.object(self.cli, "_gh", lambda args, timeout=90: payload):
            return self.ad.get_pr(42)

    def test_boss_ok_from_boss_comment_counts(self):
        pr = self._get_pr(self._pr_json(comments=[{"author": {"login": "SkyLanter"},
                                                   "body": f"Boss OK: {SHA_A}"}]))
        self.assertTrue(pr["boss_ok"])
        self.assertEqual(pr["boss_ok_sha"], SHA_A)

    def test_boss_ok_from_non_boss_comment_is_ignored(self):
        pr = self._get_pr(self._pr_json(comments=[{"author": {"login": "random-bot"},
                                                   "body": f"Boss OK: {SHA_A}"}]))
        self.assertFalse(pr["boss_ok"])
        self.assertEqual(pr["boss_ok_sha"], "")

    def test_boss_ok_in_body_only_for_boss_author(self):
        pr = self._get_pr(self._pr_json(body=f"Boss OK: {SHA_A}", author="someone-else"))
        self.assertFalse(pr["boss_ok"])
        pr = self._get_pr(self._pr_json(body=f"Boss OK: {SHA_A}", author="SkyLanter"))
        self.assertTrue(pr["boss_ok"])

    def test_review_refuses_diff_over_cap(self):
        ad = self.cli.LiveAdapters("SkyLanter/Hermes", {"reviewers": {
            "deepseek": {"provider": "custom:openkodo", "model": "deepseek-v4.1-flash-1214", "cli": "hermes"}}})
        from unittest import mock
        with mock.patch.object(self.cli, "_gh", lambda args, timeout=90: "x" * (self.cli.DIFF_CAP + 1)):
            res = ad.review("deepseek", 42, SHA_A, {"title": "T", "body": ""})
        self.assertEqual(res["verdict"], "error")
        self.assertEqual(res["sha"], SHA_A)
        self.assertIn("over the", res["why"])

    def test_review_cleans_prompt_dir_when_command_fails(self):
        import tempfile as tf
        ad = self.cli.LiveAdapters("SkyLanter/Hermes", {"reviewers": {
            "sonnet": {"provider": "custom:openkodo", "model": "sonnet-5.6", "cli": "claude"}}})
        before = set(Path(tf.gettempdir()).glob("prloop-*"))
        from unittest import mock
        with mock.patch.object(self.cli, "_gh", lambda args, timeout=90: "diff"):
            with self.assertRaises(self.cli.AdapterError):
                ad.review("sonnet", 42, SHA_A, {"title": "T", "body": ""})
        after = set(Path(tf.gettempdir()).glob("prloop-*"))
        self.assertEqual(after - before, set())

    def test_long_pr_body_round_trip_not_truncated_on_sign(self):
        from unittest import mock
        marker = "TAIL-MARKER-" + "z" * 40
        body = "x" * 25000 + "\n" + marker + "\n"
        self.assertGreater(len(body), 20000)
        pr = self._get_pr(self._pr_json(body=body))
        self.assertEqual(pr["body"], body)
        seen = {}

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        def fake_run(argv, timeout, cwd=None, stdin_text=None, env=None):
            seen["argv"] = argv
            seen["stdin"] = stdin_text
            return R()

        pre_calls = {"n": 0}

        def fake_gh(args, timeout=90):
            if "body,headRefOid" in args:
                pre_calls["n"] += 1
                if pre_calls["n"] == 1:
                    return json.dumps({"body": body, "headRefOid": SHA_A})
                return json.dumps({"body": seen.get("stdin") or "", "headRefOid": SHA_A})
            return json.dumps({"headRefOid": SHA_A})

        with mock.patch.object(self.cli, "_gh", fake_gh), \
                mock.patch.object(self.cli, "_run", fake_run):
            res = self.ad.sign_review(42, SHA_A, {"verdict": "pass"}, pr)
        self.assertTrue(res["signed"])
        signed = seen["stdin"]
        self.assertEqual(seen["argv"][:3], ["gh", "pr", "edit"])
        self.assertIn(body, signed)
        self.assertIn("Verdict: PASS", signed)
        self.assertIsNone(self.cli.engine.review_signature_problem(signed, SHA_A))

    def test_sign_review_keeps_body_edit_made_after_tick_start(self):
        from unittest import mock
        stale = "Body captured at tick start\n"
        fresh = stale + f"Boss OK: {SHA_A}\n"
        pr = self._get_pr(self._pr_json(body=stale, author="SkyLanter"))
        seen = {}

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        def fake_run(argv, timeout, cwd=None, stdin_text=None, env=None):
            seen["stdin"] = stdin_text
            return R()

        calls = {"n": 0}

        def fake_gh(args, timeout=90):
            if "body,headRefOid" in args:
                calls["n"] += 1
                if calls["n"] == 1:
                    return json.dumps({"body": fresh, "headRefOid": SHA_A})
                return json.dumps({"body": seen.get("stdin") or "", "headRefOid": SHA_A})
            return json.dumps({"headRefOid": SHA_A})

        with mock.patch.object(self.cli, "_gh", fake_gh), \
                mock.patch.object(self.cli, "_run", fake_run):
            res = self.ad.sign_review(42, SHA_A, {"verdict": "pass"}, pr)
        self.assertTrue(res["signed"])
        signed = seen["stdin"]
        self.assertIn("Boss OK: " + SHA_A, signed)
        self.assertIsNone(self.cli.engine.review_signature_problem(signed, SHA_A))

    def test_sign_review_long_fresh_body_signature_found(self):
        from unittest import mock
        fresh = "y" * 25000 + "\nTAIL-AFTER-CAP\n"
        self.assertGreater(len(fresh), 20000)
        pr = self._get_pr(self._pr_json(body="short stale body"))
        seen = {}

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        def fake_run(argv, timeout, cwd=None, stdin_text=None, env=None):
            seen["stdin"] = stdin_text
            return R()

        calls = {"n": 0}

        def fake_gh(args, timeout=90):
            if "body,headRefOid" in args:
                calls["n"] += 1
                if calls["n"] == 1:
                    return json.dumps({"body": fresh, "headRefOid": SHA_A})
                return json.dumps({"body": seen.get("stdin") or "", "headRefOid": SHA_A})
            return json.dumps({"headRefOid": SHA_A})

        with mock.patch.object(self.cli, "_gh", fake_gh), \
                mock.patch.object(self.cli, "_run", fake_run):
            res = self.ad.sign_review(42, SHA_A, {"verdict": "pass"}, pr)
        self.assertTrue(res["signed"])
        signed = seen["stdin"]
        self.assertGreater(len(signed), 20000)
        self.assertIn("TAIL-AFTER-CAP", signed)
        self.assertIsNone(self.cli.engine.review_signature_problem(signed, SHA_A))

    def test_review_prompt_gets_capped_body_copy(self):
        import sys as _sys
        import types
        from unittest import mock
        body = "y" * 25000 + "ENDMARK"
        captured = {}
        fake_rr = types.ModuleType("review_runner")

        def command(settings, prompt_file):
            captured["prompt"] = Path(prompt_file).read_text(encoding="utf-8")
            return (["python", "-c", "pass"], None)

        fake_rr.command = command
        ad = self.cli.LiveAdapters("SkyLanter/Hermes", {"reviewers": {
            "deepseek": {"provider": "custom", "model": "m", "cli": "hermes"}}})

        def fake_gh(args, timeout=90):
            if args[:2] == ["pr", "view"]:
                return json.dumps({"headRefOid": SHA_A})
            return "diff"

        class R:
            returncode = 0
            stdout = "REVIEW: PASS"
            stderr = ""

        def fake_run(argv, timeout, cwd=None, stdin_text=None, env=None):
            return R()

        old = _sys.modules.get("review_runner")
        _sys.modules["review_runner"] = fake_rr
        try:
            with mock.patch.object(self.cli, "_gh", fake_gh), \
                    mock.patch.object(self.cli, "_run", fake_run):
                res = ad.review("deepseek", 42, SHA_A, {"title": "T", "body": body})
        finally:
            if old is None:
                _sys.modules.pop("review_runner", None)
            else:
                _sys.modules["review_runner"] = old
        self.assertEqual(res["verdict"], "pass")
        prompt = captured["prompt"]
        self.assertIn("y" * self.cli.REVIEW_BODY_CAP, prompt)
        self.assertNotIn("y" * (self.cli.REVIEW_BODY_CAP + 1), prompt)
        self.assertNotIn("ENDMARK", prompt)

    def test_fix_removes_notes_dir(self):
        seen = {}
        ad = self.cli.LiveAdapters("SkyLanter/Hermes", {
            "fix_commands": {"default": ["python", "-c", "pass", "{notes_file}"]},
            "fix_timeout_s": 30, "report_file": ""})
        from unittest import mock

        class R:
            returncode = 0
            stdout = ""
            stderr = ""

        def fake_run(argv, timeout, cwd=None, stdin_text=None, env=None):
            seen["notes_file"] = argv[-1]
            seen["exists_during"] = Path(argv[-1]).exists()
            return R()

        with mock.patch.object(self.cli, "_run", fake_run), \
                mock.patch.object(self.cli, "_gh", lambda args, timeout=90: json.dumps({"headRefOid": SHA_A})):
            res = ad.fix("deepseek", 42, SHA_A, "notes", {"title": "T"})
        self.assertTrue(seen["exists_during"])
        self.assertFalse(Path(seen["notes_file"]).exists())
        self.assertFalse(Path(seen["notes_file"]).parent.exists())
        self.assertFalse(res["pushed"])


class RetryCapTests(LoopTestBase):
    def test_fix_rounds_cap_blocks_after_max_pushes(self):
        loop = self.make_loop(max_fix_rounds=2, max_fix_attempts=2)
        self.fake.review_q["deepseek"] = [
            {"verdict": "fail", "detail": "still bad"},
            {"verdict": "fail", "detail": "still bad"},
            {"verdict": "fail", "detail": "still bad"},
        ]
        self.fake.fix_q["deepseek"] = [self.fake.push_to(SHA_B), self.fake.push_to(SHA_C)]
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("deepseek fix rounds cap (2)", res["blocked_reason"])
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "fix"]), 2)
        self.assertEqual(len(self.reviews("deepseek")), 3)
        self.assertEqual(self.merges(), [])

    def test_fixer_failure_retried_then_cap_blocks(self):
        loop = self.make_loop(max_fix_attempts=2)
        self.fake.fail_at("deepseek")
        self.fake.fix_q["deepseek"] = [
            {"pushed": False, "error": "tests did not pass"},
            {"pushed": False, "error": "tests did not pass"},
        ]
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("deepseek fix attempts cap (2)", res["blocked_reason"])
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "fix"]), 2)
        self.assertEqual(len(self.reviews("deepseek")), 1)

    def test_fixer_unavailable_blocks_without_retry(self):
        loop = self.make_loop()
        self.fake.fail_at("deepseek")
        self.fake.fix_q["deepseek"] = [eng.FixerUnavailable("no fix command configured for deepseek")]
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("fixer unavailable", res["blocked_reason"])
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "fix"]), 1)

    def test_review_error_cap_blocks(self):
        loop = self.make_loop(max_review_attempts=3)
        self.fake.review_q["deepseek"] = [RuntimeError("cli crashed")] * 3
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("deepseek review attempts cap (3)", res["blocked_reason"])
        self.assertEqual(len(self.reviews("deepseek")), 3)

    def test_two_review_errors_then_pass_still_completes(self):
        loop = self.make_loop(max_review_attempts=3)
        self.fake.review_q["deepseek"] = [RuntimeError("once"), {"verdict": "error", "why": "twice"},
                                          {"verdict": "pass"}]
        self.fake.pass_at("sonnet")
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len(self.reviews("deepseek")), 3)

    def test_sonnet_fix_rounds_cap_blocks(self):
        loop = self.make_loop(max_fix_rounds=1)
        self.fake.review_q["deepseek"] = [{"verdict": "pass"}, {"verdict": "pass"}]
        self.fake.review_q["sonnet"] = [
            {"verdict": "fail", "detail": "bad"},
            {"verdict": "fail", "detail": "still bad"},
        ]
        self.fake.fix_q["sonnet"] = [self.fake.push_to(SHA_B)]
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("sonnet fix rounds cap (1)", res["blocked_reason"])
        self.assertEqual(len([c for c in self.fake.calls if c[0] == "fix" and c[1] == "sonnet"]), 1)
        self.assertEqual(self.merges(), [])


class PersistenceTests(LoopTestBase):
    def test_legacy_opus_state_is_migrated_to_sonnet_slot(self):
        self.state_path.write_text(json.dumps({
            "schema": eng.STATE_SCHEMA, "version": 1, "updated_at": "2026-12-26T00:00:00Z",
            "prs": {"12": {
                "repo": "SkyLanter/Hermes", "number": 12, "title": "old", "head_sha": SHA_A,
                "stage": "opus_review", "status": "pending", "blocked_reason": None,
                "deepseek": {"sha": SHA_A, "verdict": "pass", "attempts": 1, "fix_rounds": 0,
                             "fix_attempts": 0, "notes": "", "last_error": None},
                "opus": {"sha": None, "verdict": None, "attempts": 0, "fix_rounds": 0,
                         "fix_attempts": 0, "notes": "", "last_error": None},
                "merge": {"attempts": 0, "last_error": None, "merged_sha": None},
                "lease": {"stage": "opus_review", "sha": SHA_A, "at": 0},
                "transient_errors": 0, "reported": {"merged": False, "blocked": False},
                "history": [{"at": "x", "stage": "opus_review", "event": "opus_pass", "detail": ""}],
                "created_at": "x", "updated_at": "x",
            }},
        }), encoding="utf-8")
        loaded = eng.load_state(self.state_path)
        rec = loaded["prs"]["12"]
        self.assertNotIn("opus", rec)
        self.assertIn("sonnet", rec)
        self.assertEqual(rec["stage"], "sonnet_review")
        self.assertEqual(rec["lease"]["stage"], "sonnet_review")
        self.assertEqual(rec["history"][0]["stage"], "sonnet_review")
        self.assertEqual(rec["history"][0]["event"], "sonnet_pass")

    def test_legacy_opus_pass_is_cleared_and_sent_back_for_sonnet_review(self):
        state = eng.empty_state()
        rec = eng.new_record("SkyLanter/Hermes", 12, "old")
        rec.update(head_sha=SHA_A, stage="merge", status="pending")
        rec["deepseek"].update(sha=SHA_A, verdict="pass")
        rec.pop("sonnet")
        rec["opus"] = {"sha": SHA_A, "verdict": "pass", "attempts": 1, "fix_rounds": 0,
                       "fix_attempts": 0, "notes": "opus notes", "last_error": None}
        state["prs"]["12"] = rec
        eng.save_state(self.state_path, state)
        loaded = eng.load_state(self.state_path)
        got = loaded["prs"]["12"]
        self.assertNotIn("opus", got)
        self.assertIsNone(got["sonnet"]["sha"])
        self.assertIsNone(got["sonnet"]["verdict"])
        self.assertEqual(got["sonnet"]["notes"], "")
        self.assertEqual(got["stage"], "deepseek_review")
        self.fake.pass_at("deepseek")   # SHA_A
        self.fake.pass_at("sonnet")       # SHA_A (fresh Sonnet review required)
        loop = self.make_loop()
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len(self.reviews("sonnet")), 1)

    def test_no_signature_without_both_reviewers_passing_same_sha(self):
        state = eng.empty_state()
        rec = eng.new_record("SkyLanter/Hermes", 12, "T")
        rec.update(head_sha=SHA_A, stage="sonnet_review", status="pending")
        rec["deepseek"].update(sha=SHA_B, verdict="pass")
        rec["sonnet"].update(sha=SHA_A, verdict="pass")
        state["prs"]["12"] = rec
        eng.save_state(self.state_path, state)
        loop = self.make_loop()
        res = self.step(loop)
        self.assertEqual(res["stage"], "deepseek_review")
        self.assertEqual([c for c in self.fake.calls if c[0] == "sign_review"], [])
        self.assertEqual(self.fake.prs[12]["body"], _sig_body(SHA_A))

    def test_description_labels_above_heading_are_preserved_and_body_without_heading_gets_one(self):
        body = "Model: keep me\nVerdict: keep this too\n\nDescription text."
        signed = eng.render_review_signature(body, "DeepSeek 1214 + Sonnet 5.6",
                                             "deepseek-v4.1-flash-1214 + sonnet-5.6", SHA_A)
        self.assertIn("Model: keep me", signed)
        self.assertIn("Verdict: keep this too", signed)
        self.assertIn("## Review signature", signed)
        self.assertIsNone(eng.review_signature_problem(signed, SHA_A))
        empty = eng.render_review_signature("", "DeepSeek 1214 + Sonnet 5.6",
                                            "deepseek-v4.1-flash-1214 + sonnet-5.6", SHA_A)
        self.assertIn("## Review signature", empty)
        self.assertIsNone(eng.review_signature_problem(empty, SHA_A))

    def test_explicit_fix_verdict_is_not_overwritten_at_merge_stage(self):
        state = eng.empty_state()
        rec = eng.new_record("SkyLanter/Hermes", 12, "T")
        rec.update(head_sha=SHA_A, stage="merge", status="pending")
        rec["deepseek"].update(sha=SHA_A, verdict="pass")
        rec["sonnet"].update(sha=SHA_A, verdict="pass")
        state["prs"]["12"] = rec
        eng.save_state(self.state_path, state)
        self.fake.prs[12]["body"] = _sig_body(SHA_A).replace("PASS", "FIX")
        loop = self.make_loop(merge_policy="boss_ok")
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("verdict is not PASS", res["blocked_reason"])
        self.assertEqual([c for c in self.fake.calls if c[0] == "sign_review"], [])
        self.assertEqual(self.merges(), [])

    def test_legacy_opus_fix_stage_goes_back_to_review(self):
        state = eng.empty_state()
        rec = eng.new_record("SkyLanter/Hermes", 12, "old")
        rec.update(head_sha=SHA_A, stage="opus_fix", status="pending")
        rec["deepseek"].update(sha=SHA_A, verdict="fail")
        rec.pop("sonnet")
        rec["opus"] = {"sha": SHA_A, "verdict": None, "attempts": 1, "fix_rounds": 0,
                       "fix_attempts": 0, "notes": "", "last_error": None}
        state["prs"]["12"] = rec
        eng.save_state(self.state_path, state)
        got = eng.load_state(self.state_path)["prs"]["12"]
        self.assertEqual(got["stage"], "deepseek_review")
        self.assertEqual(got["status"], "pending")

    def test_state_file_written_and_resumed_without_repeating_review(self):
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        loop1 = self.make_loop()
        self.step(loop1)
        self.assertTrue(self.state_path.exists())
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["schema"], eng.STATE_SCHEMA)
        self.assertEqual(saved["prs"]["12"]["stage"], "sonnet_review")
        self.assertEqual(saved["prs"]["12"]["deepseek"]["verdict"], "pass")
        self.assertEqual(saved["prs"]["12"]["deepseek"]["sha"], SHA_A)
        self.assertEqual(len(self.reviews("deepseek")), 1)

        loop2 = self.make_loop()  # fresh engine, same file
        res = self.run_until(loop2)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len(self.reviews("deepseek")), 1)  # not re-run after resume
        self.assertEqual(len(self.reviews("sonnet")), 1)
        self.assertEqual(self.merges(), [("merge", 12, SHA_A)])

    def test_counters_persist_across_restart(self):
        loop1 = self.make_loop(max_review_attempts=3)
        self.fake.review_q["deepseek"] = [RuntimeError("x"), RuntimeError("y")]
        self.step(loop1)
        self.step(loop1)
        self.assertEqual(loop1.state["prs"]["12"]["deepseek"]["attempts"], 2)
        loop2 = self.make_loop(max_review_attempts=3)
        res = self.run_until(loop2)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("review attempts cap", res["blocked_reason"])
        self.assertEqual(len(self.reviews("deepseek")), 3)

    def test_corrupt_state_file_is_refused_and_not_overwritten(self):
        self.state_path.write_text("{broken", encoding="utf-8")
        with self.assertRaises(eng.StateError):
            self.make_loop()
        self.assertEqual(self.state_path.read_text(encoding="utf-8"), "{broken")

    def test_wrong_schema_is_refused(self):
        self.state_path.write_text(json.dumps({"schema": "something-else", "prs": {}}), encoding="utf-8")
        with self.assertRaises(eng.StateError):
            self.make_loop()

    def test_stale_lease_is_skipped_then_recovered_after_timeout(self):
        loop = self.make_loop(stale_lease_s=100)
        rec = eng.new_record("SkyLanter/Hermes", 12)
        rec["head_sha"] = SHA_A
        rec["stage"] = "deepseek_review"
        rec["status"] = "running"
        rec["lease"] = {"stage": "deepseek_review", "sha": SHA_A, "at": 1000.0}
        loop.state["prs"]["12"] = rec
        self.fake.pass_at("deepseek")
        res = self.step(loop)
        self.assertEqual(res["step"]["event"], "busy")
        self.assertEqual(self.reviews("deepseek"), [])
        self.now[0] = 1200.0
        self.fake.pass_at("sonnet")
        res = self.step(loop)
        self.assertEqual(res["step"]["event"], "deepseek_pass")
        rec = loop.state["prs"]["12"]
        self.assertEqual(rec["deepseek"]["attempts"], 2)  # 1 for crashed lease, 1 for the re-run
        self.assertIn("lease_expired", [h["event"] for h in rec["history"]])
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(len(self.merges()), 1)

    def test_lease_expired_on_last_attempt_blocks(self):
        loop = self.make_loop(stale_lease_s=100, max_review_attempts=1)
        rec = eng.new_record("SkyLanter/Hermes", 12)
        rec["head_sha"] = SHA_A
        rec["stage"] = "deepseek_review"
        rec["lease"] = {"stage": "deepseek_review", "sha": SHA_A, "at": 1000.0}
        rec["deepseek"]["attempts"] = 0
        loop.state["prs"]["12"] = rec
        self.now[0] = 1200.0
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("review attempts cap (1)", res["blocked_reason"])
        self.assertEqual(self.reviews("deepseek"), [])


class LifecycleTests(LoopTestBase):
    def test_closed_pr_is_done_closed_without_review(self):
        self.fake.prs[12]["state"] = "CLOSED"
        loop = self.make_loop()
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(res["status"], "closed")
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(self.fake.report_calls, [])

    def test_already_merged_pr_reports_once(self):
        self.fake.prs[12].update(state="MERGED", merged=True, mergedAt="2026-12-26T00:00:00Z")
        loop = self.make_loop()
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(res["status"], "done")
        self.assertEqual(self.fake.calls, [])
        self.assertEqual(len(self.fake.report_calls), 1)
        self.step(loop)
        self.assertEqual(len(self.fake.report_calls), 1)

    def test_already_merged_uses_merge_commit_oid_when_present(self):
        self.fake.prs[12].update(state="MERGED", merged=True,
                                 mergedAt="2026-12-26T00:00:00Z", merge_commit=SHA_C)
        loop = self.make_loop()
        res = self.run_until(loop)
        self.assertEqual(res["merge"]["merged_sha"], SHA_C)
        self.assertEqual(self.fake.report_calls[0]["merged_sha"], SHA_C)

    def test_blocked_report_once_and_tick_noop(self):
        loop = self.make_loop(max_review_attempts=1)
        self.fake.review_q["deepseek"] = [RuntimeError("boom")]
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertEqual(len(self.reviews("deepseek")), 1)
        self.step(loop)
        self.step(loop)
        self.assertEqual(len(self.reviews("deepseek")), 1)
        self.assertEqual(len(self.fake.report_calls), 1)
        self.assertEqual(self.fake.report_calls[0]["event"], "blocked")

    def test_reset_unblocks_and_restarts_clean(self):
        loop = self.make_loop(max_review_attempts=1)
        self.fake.review_q["deepseek"] = [RuntimeError("boom")]
        self.assertEqual(self.run_until(loop)["stage"], "blocked")
        out = loop.reset(12)
        self.assertEqual(out["stage"], "deepseek_review")
        self.assertIsNone(out["blocked_reason"])
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        res = self.run_until(loop)
        self.assertEqual(res["stage"], "done")
        self.assertEqual(self.merges(), [("merge", 12, SHA_A)])
        self.assertEqual(len(self.fake.report_calls), 2)  # blocked, then merged

    def test_multiple_prs_are_independent(self):
        self.fake.prs[13] = _pr(SHA_A, 13)
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        loop = self.make_loop(priority_prs=[12, 13])
        # only PR 12 has a scripted pass; PR 13 errors and eventually blocks
        res = loop.tick([12, 13])
        by_num = {p["number"]: p for p in res["prs"]}
        self.assertEqual(by_num[12]["stage"], "sonnet_review")
        self.assertEqual(by_num[13]["stage"], "deepseek_review")
        self.assertEqual(by_num[13]["deepseek"]["attempts"], 1)
        rec13 = loop.state["prs"]["13"]
        rec13["deepseek"]["attempts"] = 99
        loop._save()
        out = self.step(loop, 13)
        self.assertEqual(out["stage"], "blocked")
        # PR 12 is unaffected and can still finish
        self.fake.pass_at("sonnet")
        res = self.run_until(loop, 12)
        self.assertEqual(res["stage"], "done")

    def test_get_pr_missing_blocks(self):
        self.fake.prs.clear()
        loop = self.make_loop()
        res = self.step(loop)
        self.assertEqual(res["stage"], "blocked")
        self.assertIn("PR not found", res["blocked_reason"])

    def test_tick_output_summary_fields(self):
        self.fake.pass_at("deepseek")
        loop = self.make_loop()
        res = self.step(loop)
        for key in ("number", "repo", "stage", "status", "head_sha", "blocked_reason",
                    "deepseek", "sonnet", "merge", "step"):
            self.assertIn(key, res)
        self.assertEqual(res["repo"], "SkyLanter/Hermes")
        self.assertEqual(res["deepseek"]["sha"], SHA_A)
        self.assertEqual(res["deepseek"]["verdict"], "pass")


class CliContractTests(LoopTestBase):
    def setUp(self):
        super().setUp()
        import pr_review_loop_cli as cli
        self.cli = cli

    def test_default_config_reads_reviewer_json_names(self):
        cfg = self.cli.default_config(ORCH)
        self.assertIn("deepseek", cfg.get("reviewers", {}))
        self.assertIn("sonnet", cfg.get("reviewers", {}))
        self.assertEqual(cfg["reviewers"]["deepseek"]["model"], "deepseek-v4.1-flash-1214")
        self.assertEqual(cfg["reviewers"]["sonnet"]["model"], "sonnet-5.6")
        self.assertEqual(cfg["reviewers"]["sonnet"]["provider"], "claude-cli")
        self.assertEqual(cfg["merge_policy"], "boss_ok")
        self.assertIn(12, cfg["priority_prs"])

    def test_default_config_ignores_merge_policy_in_reviewer_json(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "reviewer.json").write_text(json.dumps({
                "reviewers": [{"name": "deepseek-1214", "model": "deepseek-v4.1-flash-1214"}],
                "merge_policy": "two_reviewers"}), encoding="utf-8")
            cfg = self.cli.default_config(d)
        self.assertEqual(cfg["merge_policy"], "boss_ok")

    def test_tick_merge_policy_flag_is_explicit_per_run_override(self):
        parser_cfg = self.cli.load_cfg(type("A", (), {
            "config": "", "repo": "SkyLanter/Hermes", "state": "", "merge_policy": "boss_ok"})())
        self.assertEqual(parser_cfg["merge_policy"], "boss_ok")

    def test_status_reads_saved_state(self):
        self.fake.pass_at("deepseek")
        loop = self.make_loop()
        self.step(loop)
        code = self.cli.main(["status", "--state", str(self.state_path)])
        self.assertEqual(code, 0)

    def test_reset_command_unblocks(self):
        loop = self.make_loop(max_review_attempts=1)
        self.fake.review_q["deepseek"] = [RuntimeError("boom")]
        self.run_until(loop)
        code = self.cli.main(["reset", "--state", str(self.state_path), "--pr", "12"])
        self.assertEqual(code, 0)
        saved = json.loads(self.state_path.read_text(encoding="utf-8"))["prs"]["12"]
        self.assertEqual(saved["stage"], "deepseek_review")
        self.assertIsNone(saved["blocked_reason"])

    def test_status_missing_corrupt_state_exits_1(self):
        self.state_path.write_text("not json", encoding="utf-8")
        self.assertEqual(self.cli.main(["status", "--state", str(self.state_path)]), 1)

    def test_merge_gate_reason_direct(self):
        rec = eng.new_record("r", 1)
        rec["head_sha"] = SHA_A
        rec["deepseek"].update(sha=SHA_A, verdict="pass")
        rec["sonnet"].update(sha=SHA_A, verdict="pass")
        pr = _pr(SHA_A)
        cfg = {"require_checks": True, "merge_policy": "boss_ok"}
        self.assertIsNone(eng.merge_gate_reason(rec, pr, SHA_A, cfg))
        self.assertEqual(eng.merge_gate_reason(rec, pr, SHA_B, cfg), "head sha mismatch")
        rec["sonnet"]["sha"] = SHA_B
        self.assertEqual(eng.merge_gate_reason(rec, pr, SHA_A, cfg), "no sonnet pass on head sha")
        rec["sonnet"].update(sha=SHA_A, verdict="fail")
        self.assertEqual(eng.merge_gate_reason(rec, pr, SHA_A, cfg), "no sonnet pass on head sha")
        rec["sonnet"].update(sha=SHA_A, verdict="pass")
        self.assertEqual(eng.merge_gate_reason(rec, pr, SHA_A, {"require_checks": True, "merge_policy": "weird"}),
                         "unknown merge policy weird")
        self.assertEqual(eng.merge_gate_reason(rec, pr, SHA_A,
                                               {"require_checks": True, "merge_policy": "two_reviewers"}),
                         "unknown merge policy two_reviewers")
        pr_noboss = dict(pr, boss_ok=False, boss_ok_sha="")
        self.assertEqual(eng.merge_gate_reason(rec, pr_noboss, SHA_A,
                                               {"require_checks": True, "merge_policy": "boss_ok"}),
                         "no boss ok on head sha")
        pr_conflict = dict(pr, mergeable="CONFLICTING")
        self.assertEqual(eng.merge_gate_reason(rec, pr_conflict, SHA_A, cfg),
                         "merge conflict: PR is not mergeable")
        pr_unknown = dict(pr, mergeable="")
        self.assertEqual(eng.merge_gate_reason(rec, pr_unknown, SHA_A, cfg), "mergeable status unknown")
        for val in ("UNKNOWN", "unknown", None):
            self.assertEqual(eng.merge_gate_reason(rec, dict(pr, mergeable=val), SHA_A, cfg),
                             "mergeable status unknown")
        self.assertEqual(eng.merge_gate_reason(rec, dict(pr, mergeable=True), SHA_A, cfg), None)
        self.assertEqual(eng.merge_gate_reason(rec, dict(pr, mergeable=False), SHA_A, cfg),
                         "merge conflict: PR is not mergeable")
        self.assertEqual(eng.merge_gate_reason(rec, dict(pr, mergeStateStatus="UNKNOWN"), SHA_A, cfg),
                         "mergeable status unknown")
        self.assertEqual(eng.merge_gate_reason(rec, dict(pr, mergeStateStatus="DIRTY"), SHA_A, cfg),
                         "mergeable status unknown")
        # short SHA prefixes never satisfy the signature check: the full 40 character SHA is required
        self.assertEqual(eng.review_signature_problem(_sig_body(SHA_A[:7]), SHA_A),
                         "review signature commit does not match head sha")
        self.assertEqual(eng.review_signature_problem(_sig_body(SHA_A[:39]), SHA_A),
                         "review signature commit does not match head sha")
        self.assertEqual(eng.review_signature_problem(_sig_body(SHA_A[:12]), SHA_A),
                         "review signature commit does not match head sha")
        self.assertIsNone(eng.review_signature_problem(_sig_body(SHA_A), SHA_A))
        pr_blank = dict(pr, body="## Review signature\n\nReviewer:\nModel:\n")
        self.assertEqual(eng.merge_gate_reason(rec, pr_blank, SHA_A, cfg),
                         "review signature incomplete: Reviewer")
        self.assertEqual(eng.merge_gate_reason(rec, dict(pr, body=""), SHA_A, cfg),
                         "review signature missing")
        self.assertEqual(eng.merge_gate_reason(rec, dict(pr, body=_sig_body(SHA_B)), SHA_A, cfg),
                         "review signature commit does not match head sha")
        self.assertEqual(eng.merge_gate_reason(rec, dict(pr, body=_sig_body(SHA_A).replace("PASS", "FIX")),
                                               SHA_A, cfg), "review signature verdict is not PASS")
        self.assertIsNone(eng.merge_gate_reason(rec, pr, SHA_A, {"require_checks": True, "merge_policy": "boss_ok"}))
        self.assertEqual(eng.merge_gate_reason(
            rec, pr, SHA_A, {"require_checks": True, "merge_policy": "boss_ok",
                             "merge_policy_overrides": {"1": "two_reviewers"}}),
            "unknown merge policy two_reviewers")
        rec["sonnet"]["sha"] = SHA_B
        self.assertEqual(eng.merge_gate_reason(rec, pr, SHA_A, cfg), "no sonnet pass on head sha")


class CliTickTests(unittest.TestCase):
    def setUp(self):
        import contextlib
        import io
        import pr_review_loop_cli as cli
        from unittest import mock  # noqa: F401
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "loop-state.json"
        self.cli = cli
        self.fake = FakeAdapters()
        self.out = io.StringIO()
        self.ctx = contextlib.redirect_stdout(self.out)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv, fake):
        from unittest import mock
        patcher = mock.patch.object(self.cli, "LiveAdapters", lambda repo, cfg: fake)
        patcher.start()
        try:
            with self.ctx:
                return self.cli.main(argv)
        finally:
            patcher.stop()

    def test_tick_exit_0_when_progressing(self):
        self.fake.pass_at("deepseek")
        self.fake.pass_at("sonnet")
        code = self.run_cli(["tick", "--repo", "SkyLanter/Hermes", "--state", str(self.state_path),
                             "--prs", "12"], self.fake)
        self.assertEqual(code, 0)
        data = json.loads(self.out.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(data["blocked"], [])
        self.assertEqual(data["prs"][0]["stage"], "sonnet_review")

    def test_tick_exit_2_when_blocked(self):
        self.fake.review_q["deepseek"] = [RuntimeError("x")] * 3
        argv = ["tick", "--repo", "SkyLanter/Hermes", "--state", str(self.state_path), "--prs", "12"]
        self.assertEqual(self.run_cli(argv, self.fake), 0)  # attempt 1
        self.assertEqual(self.run_cli(argv, self.fake), 0)  # attempt 2
        self.out.seek(0)
        self.out.truncate(0)
        self.assertEqual(self.run_cli(argv, self.fake), 2)  # attempt 3 hits the cap
        data = json.loads(self.out.getvalue())
        self.assertEqual(data["blocked"], [12])
        self.assertIn("review attempts cap", data["prs"][0]["blocked_reason"])

    def test_parse_prs_default_and_list(self):
        cfg = {"priority_prs": [12, 13, 15]}
        self.assertEqual(self.cli.parse_prs("", cfg), [12, 13, 15])
        self.assertEqual(self.cli.parse_prs("15, 12,12", cfg), [12, 15])

    def test_tick_without_repo_exits_1(self):
        old = self.cli.default_config
        try:
            self.cli.default_config = lambda d: dict(eng.DEFAULT_CONFIG)
            code = self.run_cli(["tick", "--state", str(self.state_path), "--prs", "12"], self.fake)
        finally:
            self.cli.default_config = old
        self.assertEqual(code, 1)
        self.assertIn("repo is required", json.loads(self.out.getvalue())["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)