"""Tests for workflow_auto. Run: python -m unittest tests.test_workflow_auto -v"""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import workflow_auto as w

SHA, NEW = "a" * 40, "b" * 40
SIG = "Reviewer: opus-5.6\nModel: opus\nCommit reviewed: {sha}\nDate (PT): 2026-12-26 03:00 PT\nVerdict: PASS\nSigned-off: opus"
def pr(num=12, sha=SHA, **kw):
    d = {"number": num, "state": "OPEN", "isDraft": False, "headRefOid": sha}; d.update(kw); return d
def sig(sha=SHA): return w.parse_signature(SIG.format(sha=sha))
def plan(wid="W-1", **kw):
    d = {"work_id": wid, "state": "blocked", "note": "worker timed out"}; d.update(kw); return d

class Ops:  # fake GitHub + plan store
    def __init__(self, merged_ok=True, running_ok=True):
        self.calls, self.merged_ok, self.running_ok = [], merged_ok, running_ok
    def review(self, n, s): self.calls.append(("review", n, s))
    def merge(self, n, s):
        self.calls.append(("merge", n, s))
        if not self.merged_ok: raise RuntimeError("boom")
    def get_pr(self, n): return {"state": "MERGED" if self.merged_ok else "OPEN", "merged": self.merged_ok}
    def relaunch(self, wid, p): self.calls.append(("relaunch", wid))
    def get_plan(self, wid): return {"state": "running" if self.running_ok else "blocked"}
class Tests(unittest.TestCase):
    def test_signature_parse_and_pass(self):
        self.assertTrue(w.review_passed(sig(), SHA))
        self.assertFalse(w.review_passed(sig(), NEW))
        self.assertFalse(w.review_passed(w.parse_signature(SIG.format(sha=SHA).replace("opus", "TODO")), SHA))
        self.assertFalse(w.review_passed(dict(sig(), verdict="FAIL"), SHA))
        self.assertEqual(sig()["signed_off"], "opus")
    def test_review_once_per_head_draft_skip_new_head(self):
        ops, st = Ops(), {}
        self.assertEqual(w.auto_review([pr(12), pr(13, isDraft=True), pr(14, state="CLOSED")], st, ops.review), [12])
        self.assertEqual(w.auto_review([pr(12)], st, ops.review), [])
        self.assertEqual(w.auto_review([pr(12, sha=NEW)], st, ops.review), [12])
        self.assertEqual(ops.calls, [("review", 12, SHA), ("review", 12, NEW)])
    def test_review_error_recorded_then_retried(self):
        st = {}; self.assertEqual(w.auto_review([pr(12)], st, lambda n, s: 1 / 0), [])
        self.assertEqual(st["reviews"]["12"]["status"], "error")
        self.assertEqual(w.auto_review([pr(12)], st, lambda n, s: None), [12])
    def test_merge_priority_pass_green(self):
        ops, st = Ops(), {}
        self.assertEqual(w.auto_merge([pr(12)], {"12": sig()}, st, ops, lambda n, s: [{"conclusion": "SUCCESS"}], now=100), [12])
        self.assertEqual(st["merges"]["12"]["status"], "merged")
    def test_merge_gates_block(self):
        cases = [(pr(9), sig(), None), (pr(12, sha=NEW), sig(), None), (pr(12), sig(), lambda n, x: [{"conclusion": "FAILURE"}]),
                 (pr(12), sig(), lambda n, x: []), (pr(12, isDraft=True), sig(), None), (pr(12), {}, None)]
        for p, sg, cf in cases:
            ops, st = Ops(), {}
            self.assertEqual(w.auto_merge([p], {"12": sg}, st, ops, cf, now=100), [])
            self.assertEqual(ops.calls, [])
    def test_merge_readback_failure_cooldown_then_retry(self):
        ops, st = Ops(merged_ok=False), {}
        self.assertEqual(w.auto_merge([pr(12)], {"12": sig()}, st, ops, now=100), [])
        self.assertEqual(st["merges"]["12"]["status"], "error")
        self.assertEqual(w.auto_merge([pr(12)], {"12": sig()}, st, Ops(), now=200), [])
        self.assertEqual(w.auto_merge([pr(12)], {"12": sig()}, st, Ops(), now=100 + w.MERGE_RETRY_COOLDOWN_S), [12])
    def test_relaunch_transient_limit_cooldown_readback(self):
        ops, st = Ops(), {}
        self.assertEqual(w.relaunch_blocked([plan()], st, ops.relaunch, ops.get_plan, now=100), ["W-1"])
        self.assertEqual(w.relaunch_blocked([plan()], st, ops.relaunch, ops.get_plan, now=200), [])
        self.assertEqual(w.relaunch_blocked([plan()], st, ops.relaunch, ops.get_plan, now=100 + w.RELAUNCH_COOLDOWN_S), ["W-1"])
        self.assertEqual(w.relaunch_blocked([plan()], st, ops.relaunch, ops.get_plan, now=5000), [])
        bops, bst = Ops(running_ok=False), {}
        self.assertEqual(w.relaunch_blocked([plan("W-2")], bst, bops.relaunch, bops.get_plan, now=100), [])
        self.assertEqual(bst["relaunches"]["W-2"].get("count", 0), 0)
    def test_relaunch_sticky_unknown_not_blocked_never(self):
        cases = [plan(note="review could not run"), plan(reviewer={"status": "exhausted"}, note="worker failed"),
                 plan(hold="review said no"), plan(note="plan was dropped"), plan(note="mystery"), plan(state="running")]
        for p in cases:
            ops, st = Ops(), {}
            self.assertEqual(w.relaunch_blocked([p], st, ops.relaunch, ops.get_plan, now=100), [])
            self.assertEqual(ops.calls, [])
    def test_tick_does_all_three(self):
        ops, st = Ops(), {}
        out = w.run_tick([pr(12), pr(13)], [plan()], {"12": sig()}, st, ops, lambda n, s: [{"conclusion": "SUCCESS"}], now=100)
        self.assertEqual(out, {"reviewed": [12, 13], "merged": [12], "relaunched": ["W-1"]})