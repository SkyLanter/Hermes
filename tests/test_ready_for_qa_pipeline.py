"""Tests for the ready-for-qa automatic review-to-merge pipeline.

Covers the four required cases: pass-both, one-fail, conflict and missing-signature,
plus same-SHA, reviewer order and auto-merge with no Boss OK.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import ready_for_qa_pipeline as p  # noqa: E402
import workflow_auto as wf  # noqa: E402

SHA = "a" * 40
NEW = "b" * 40
GREEN = [{"conclusion": "SUCCESS"}]


def sig_text(reviewer="deepseek-1214", model="deepseek-v4.1-flash-1214",
             sha=SHA, date="2026-12-27 10:00 PT", verdict="PASS", signed="bot"):
    return (f"Reviewer: {reviewer}\nModel: {model}\nCommit reviewed: {sha}\n"
            f"Date (PT): {date}\nVerdict: {verdict}\nSigned-off: {signed}\n")


def ds(sha=SHA, verdict="PASS", date="2026-12-27 10:00 PT", **k):
    return wf.parse_signature(sig_text("deepseek-1214", "deepseek-v4.1-flash-1214", sha, date, verdict, **k))


def sn(sha=SHA, verdict="PASS", date="2026-12-27 10:10 PT", **k):
    return wf.parse_signature(sig_text("sonnet-5.6", "claude-sonnet-5-6", sha, date, verdict, **k))


def both(sha=SHA):
    return {"deepseek": ds(sha), "sonnet": sn(sha)}


def piece(**k):
    d = {"state": "ready-for-qa", "pr_number": 64}
    d.update(k)
    return d


def pr(n=64, sha=SHA, **k):
    d = {"number": n, "state": "OPEN", "isDraft": False, "headRefOid": sha,
         "baseRefName": "main", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}
    d.update(k)
    return d


class Ops:
    def __init__(self, confirm=True):
        self.calls, self.confirm = [], confirm

    def merge(self, n, sha):
        self.calls.append(("merge", n, sha))
        return {"merged": self.confirm}

    def get_pr(self, n):
        return {"state": "MERGED" if self.confirm else "OPEN", "merged": self.confirm}


class ReadyForQaPipelineTests(unittest.TestCase):
    # 1. pass-both -> automatic merge, no Boss OK required
    def test_pass_both_merges_automatically(self):
        res = p.evaluate(piece(), pr(), {"64": both()}, GREEN)
        self.assertEqual(res["action"], "merge")
        self.assertTrue(res["merge"])
        self.assertIsNone(res["reason"])
        ops, reports = Ops(), []
        out = p.run_tick([{"piece": piece(), "pr": pr()}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN, report=reports.append)
        self.assertEqual(out["merged"], [64])
        self.assertEqual(ops.calls, [("merge", 64, SHA)])
        self.assertEqual(reports[0]["event"], "merged")
        # no boss_ok field anywhere on the PR
        self.assertNotIn("boss_ok", pr())

    def test_signature_mapping_accepts_list_and_single(self):
        self.assertTrue(p.merge_check(pr(), {"64": [ds(), sn()]}, GREEN)[0])
        # single signature text is assigned by reviewer identity
        self.assertTrue(p.merge_check(pr(), {"64": sig_text()}, GREEN)[0] is False)
        self.assertEqual(p.evaluate(piece(), pr(), {"64": {"deepseek": ds()}}, GREEN)["action"], "run_review")

    # 2. one-fail -> send back, never merge
    def test_deepseek_fail_sends_back_and_never_merges(self):
        sigs = {"deepseek": ds(verdict="FAIL: bug"), "sonnet": sn()}
        res = p.evaluate(piece(), pr(), {"64": sigs}, GREEN)
        self.assertEqual(res["action"], "send_back")
        self.assertEqual(res["reviewer"], "deepseek")
        self.assertFalse(res["merge"])
        ops, reports = Ops(), []
        out = p.run_tick([{"piece": piece(), "pr": pr()}], {"64": sigs}, ops,
                         checks_for=lambda n, s: GREEN, report=reports.append)
        self.assertEqual(out["merged"], [])
        self.assertEqual(ops.calls, [])
        self.assertEqual(reports[0]["event"], "review_failed")

    def test_sonnet_fail_sends_back_and_never_merges(self):
        sigs = {"deepseek": ds(), "sonnet": sn(verdict="FAIL: tests red")}
        res = p.evaluate(piece(), pr(), {"64": sigs}, GREEN)
        self.assertEqual(res["action"], "send_back")
        self.assertEqual(res["reviewer"], "sonnet")
        self.assertFalse(res["merge"])
        ops = Ops()
        p.run_tick([{"piece": piece(), "pr": pr()}], {"64": sigs}, ops,
                   checks_for=lambda n, s: GREEN)
        self.assertEqual(ops.calls, [])

    # 3. conflict -> hold and report, never merge even with both PASS
    def test_conflict_holds_and_reports_even_when_both_pass(self):
        for bad in ({"mergeable": False}, {"mergeable": "CONFLICTING"},
                    {"mergeStateStatus": "DIRTY"}, {"mergeStateStatus": "CONFLICTING"},
                    {"has_conflicts": True}):
            res = p.evaluate(piece(), pr(**bad), {"64": both()}, GREEN)
            self.assertEqual(res["action"], "hold_conflict", bad)
            self.assertFalse(res["merge"], bad)
            self.assertTrue(res["report"], bad)
        ops, reports = Ops(), []
        bad_pr = pr(mergeable=False)
        out = p.run_tick([{"piece": piece(), "pr": bad_pr}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN, report=reports.append)
        self.assertEqual(out["merged"], [])
        self.assertEqual(ops.calls, [])
        self.assertEqual(out["held"][0]["event"], "conflict_hold")
        self.assertEqual(reports[0]["reason"], "merge conflict")

    # 4. missing-signature -> never merges; asks for the review
    def test_missing_signature_never_merges(self):
        # no signature at all
        res = p.evaluate(piece(), pr(), {}, GREEN)
        self.assertEqual(res["action"], "run_review")
        self.assertEqual(res["reviewer"], "deepseek")
        self.assertFalse(res["merge"])
        # DeepSeek pass, Sonnet missing -> Sonnet review next
        res2 = p.evaluate(piece(), pr(), {"64": {"deepseek": ds()}}, GREEN)
        self.assertEqual(res2["action"], "run_review")
        self.assertEqual(res2["reviewer"], "sonnet")
        self.assertFalse(res2["merge"])
        self.assertFalse(p.merge_check(pr(), {}, GREEN)[0])
        self.assertFalse(p.merge_check(pr(), {"64": {"deepseek": ds()}}, GREEN)[0])

    def test_placeholder_or_incomplete_signature_never_merges(self):
        bad = wf.parse_signature("Reviewer: deepseek-1214\nModel: deepseek-v4.1-flash-1214\n"
                                 "Commit reviewed: <sha>\nDate (PT): TBD\nVerdict: PASS\nSigned-off: bot\n")
        res = p.evaluate(piece(), pr(), {"64": {"deepseek": bad, "sonnet": sn()}}, GREEN)
        self.assertEqual(res["action"], "run_review")
        self.assertFalse(res["merge"])
        # missing Signed-off
        incomplete = dict(ds())
        incomplete["signed_off"] = ""
        res2 = p.evaluate(piece(), pr(), {"64": {"deepseek": incomplete, "sonnet": sn()}}, GREEN)
        self.assertFalse(res2["merge"])

    def test_wrong_model_and_stale_sha_never_merge(self):
        # Opus 5.6 in the Sonnet slot must not count
        opus = wf.parse_signature(sig_text("opus-5.6", "claude-opus-5-6", SHA, "2026-12-27 10:10 PT"))
        res = p.evaluate(piece(), pr(), {"64": {"deepseek": ds(), "sonnet": opus}}, GREEN)
        self.assertEqual(res["action"], "run_review")
        self.assertFalse(res["merge"])
        # DeepSeek verdict names the old SHA -> stale, never merges
        res2 = p.evaluate(piece(), pr(), {"64": {"deepseek": ds(SHA), "sonnet": sn(SHA)}}, GREEN, )
        self.assertTrue(res2["merge"])  # control: same SHA is fine
        res3 = p.evaluate(piece(), pr(sha=NEW), {"64": {"deepseek": ds(SHA), "sonnet": sn(SHA)}}, GREEN)
        self.assertEqual(res3["action"], "run_review")
        self.assertFalse(res3["merge"])

    def test_review_order_deepseek_before_sonnet(self):
        reversed_sigs = {"deepseek": ds(date="2026-12-27 10:30 PT"),
                         "sonnet": sn(date="2026-12-27 10:00 PT")}
        res = p.evaluate(piece(), pr(), {"64": reversed_sigs}, GREEN)
        self.assertEqual(res["action"], "hold_invalid_signature")
        self.assertFalse(res["merge"])
        self.assertTrue(res["report"])
        ops = Ops()
        p.run_tick([{"piece": piece(), "pr": pr()}], {"64": reversed_sigs}, ops,
                   checks_for=lambda n, s: GREEN)
        self.assertEqual(ops.calls, [])

    def test_not_ready_for_qa_and_draft_and_checks_red_wait(self):
        self.assertEqual(p.evaluate({"state": "running"}, pr(), {"64": both()}, GREEN)["action"], "wait")
        self.assertEqual(p.evaluate(piece(), pr(isDraft=True), {"64": both()}, GREEN)["action"], "wait")
        res = p.evaluate(piece(), pr(), {"64": both()}, [{"conclusion": "FAILURE"}])
        self.assertEqual(res["action"], "wait")
        self.assertFalse(res["merge"])
        # unconfirmed merge is not reported as merged
        ops = Ops(confirm=False)
        out = p.run_tick([{"piece": piece(), "pr": pr()}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN)
        self.assertEqual(out["merged"], [])
        self.assertEqual(out["held"][0]["action"], "wait")

    def test_conflict_helper(self):
        self.assertTrue(p.merge_conflict({"mergeable": False}))
        self.assertTrue(p.merge_conflict({"mergeStateStatus": "DIRTY"}))
        self.assertTrue(p.merge_conflict({"has_conflicts": True}))
        self.assertFalse(p.merge_conflict(pr()))
        self.assertFalse(p.merge_conflict({"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}))


class WiringTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "orchestrator").mkdir(parents=True, exist_ok=True)
        (self.root / "orchestrator" / "pr_review_loop_cli.py").write_text("# stub\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_ready_for_qa_pr_not_in_stale_roster_triggers_chain(self):
        import review_loop_hook as hook
        calls = []

        def launcher(argv, cwd=None, log_path=None, timeout_s=None):
            calls.append(argv)
            return {"pid": None, "rc": None, "log": log_path}

        roster = {"schema": "hermes-priority-review-roster/1", "repo": "skylanter/hermes",
                  "priority_prs": [12], "named_streams": []}
        cfg = {"schema": "hermes-priority-review-workflow/1", "enabled": True,
               "events": ["pr_opened", "job_done"], "state_file": "hook-state.json",
               "loop_cli": [{"engine": "pr_review_loop_cli", "script": "orchestrator/pr_review_loop_cli.py",
                             "command": ["{python}", "orchestrator/pr_review_loop_cli.py", "tick",
                                         "--repo", "{repo}", "--prs", "{pr}"]}],
               "timeout_s": 60}
        res = hook.on_ready_for_qa(self.root, {"number": 64, "repo": "SkyLanter/Hermes",
                                               "headRefOid": SHA}, repo_dir=self.root,
                                   roster=roster, config=cfg, launcher=launcher)
        self.assertTrue(res["triggered"], res)
        self.assertEqual(len(calls), 1)
        self.assertIn("64", calls[0])

    def test_conflicting_pr_is_held_not_launched(self):
        import review_loop_hook as hook
        calls = []
        roster = {"schema": "hermes-priority-review-roster/1", "repo": "skylanter/hermes",
                  "priority_prs": [12], "named_streams": []}
        cfg = {"schema": "hermes-priority-review-workflow/1", "enabled": True,
               "events": ["pr_opened", "job_done"], "state_file": "hook-state.json",
               "loop_cli": [{"engine": "pr_review_loop_cli", "script": "orchestrator/pr_review_loop_cli.py",
                             "command": ["{python}", "orchestrator/pr_review_loop_cli.py", "tick"]}],
               "timeout_s": 60}
        res = hook.on_ready_for_qa(self.root, {"number": 65, "repo": "SkyLanter/Hermes",
                                               "headRefOid": SHA, "mergeable": "CONFLICTING"},
                                   repo_dir=self.root, roster=roster, config=cfg,
                                   launcher=lambda *a, **k: calls.append(a))
        self.assertFalse(res["triggered"])
        self.assertEqual(res["reason"], "merge conflict")
        self.assertEqual(calls, [])
        import json
        state = json.loads((self.root / "hook-state.json").read_text(encoding="utf-8"))
        self.assertEqual(state["holds"]["skylanter/hermes#65"]["reason"], "merge conflict")

    def test_workflow_auto_blocks_merge_on_conflict(self):
        good = wf.parse_signature("Reviewer: r1\nModel: deepseek-v4.1-flash-1214\n"
                                  "Commit reviewed: " + SHA + "\nDate (PT): 2026-12-27 10:00 PT\n"
                                  "Verdict: PASS\nSigned-off: r1")
        base_pr = {"number": 12, "state": "OPEN", "isDraft": False, "headRefOid": SHA,
                   "baseRefName": "main", "files": ["orchestrator/x.py"], "boss_ok": True,
                   "boss_ok_sha": SHA}
        self.assertEqual(wf.merge_block_reason(dict(base_pr, mergeable=False), {}, good, GREEN), "merge conflict")
        self.assertEqual(wf.merge_block_reason(dict(base_pr, mergeStateStatus="DIRTY"), {}, good, GREEN),
                         "merge conflict")
        self.assertIsNone(wf.merge_block_reason(dict(base_pr, mergeable="MERGEABLE"), {}, good, GREEN))


if __name__ == "__main__":
    unittest.main()
