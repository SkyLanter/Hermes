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

    # 3. conflict -> send back to fix and re-review, never merge even with both PASS
    def test_conflict_sends_back_and_reports_even_when_both_pass(self):
        for bad in ({"mergeable": False}, {"mergeable": "CONFLICTING"},
                    {"mergeStateStatus": "DIRTY"}, {"mergeStateStatus": "CONFLICTING"},
                    {"has_conflicts": True}):
            res = p.evaluate(piece(), pr(**bad), {"64": both()}, GREEN)
            self.assertEqual(res["action"], "send_back", bad)
            self.assertEqual(res["reason"], "merge conflict", bad)
            self.assertFalse(res["merge"], bad)
            self.assertTrue(res["report"], bad)
        ops, reports = Ops(), []
        bad_pr = pr(mergeable=False)
        out = p.run_tick([{"piece": piece(), "pr": bad_pr}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN, report=reports.append)
        self.assertEqual(out["merged"], [])
        self.assertEqual(ops.calls, [])
        self.assertEqual(out["sent_back"][0]["event"], "review_failed")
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

    def test_conflicting_pr_routes_to_fix_and_relaunch(self):
        import review_loop_hook as hook
        calls = []

        def launcher(*a, **k):
            calls.append(a)
            return {"pid": None, "rc": None, "log": "x"}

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
                                   launcher=launcher)
        # A merge conflict is not a dead end: the auto chain launches to fix and re-review.
        self.assertTrue(res["triggered"], res)
        self.assertEqual(len(calls), 1)
        import json
        state = json.loads((self.root / "hook-state.json").read_text(encoding="utf-8"))
        self.assertIn("merge conflict", state["holds"]["skylanter/hermes#65"]["reason"])
        self.assertIn("fix and re-review", state["holds"]["skylanter/hermes#65"]["reason"])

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




class FakeOps:
    """Scripted real-ops stand-in for ready_for_qa_pipeline.drive."""

    def __init__(self, verdicts, merge_conflict_once=False):
        self.verdicts = list(verdicts)
        self.merge_conflict_once = merge_conflict_once
        self.calls = []
        self.sha = SHA
        self.merged = False

    def review(self, number, sha, reviewer):
        verdict = self.verdicts.pop(0)
        self.calls.append(("review", reviewer, sha, verdict))
        who = "deepseek-1214" if reviewer == "deepseek" else "sonnet-5.6"
        model = "deepseek-v4.1-flash-1214" if reviewer == "deepseek" else "claude-sonnet-5-6"
        date = "2026-12-27 10:0%d PT" % (len(self.calls) % 10)
        return wf.parse_signature("Reviewer: %s\nModel: %s\nCommit reviewed: %s\n"
                                  "Date (PT): %s\nVerdict: %s\nSigned-off: %s\n"
                                  % (who, model, sha, date, verdict, who))

    def fix(self, number, sha, findings):
        self.calls.append(("fix", findings))
        self.sha = "%040x" % (int(self.sha, 16) + 1)
        return self.sha

    def merge(self, number, sha):
        self.calls.append(("merge", sha))
        if self.merge_conflict_once:
            self.merge_conflict_once = False
            return {"merged": False, "reason": "merge conflict detected at merge"}
        self.merged = True
        return {"merged": True, "merged_sha": "d" * 40}

    def get_pr(self, number):
        if self.merged:
            return {"state": "MERGED", "merged": True}
        return {"state": "OPEN", "merged": False, "isDraft": False, "baseRefName": "main",
                "headRefOid": self.sha, "mergeable": "MERGEABLE", "files": ["x.py"]}


class DriveTests(unittest.TestCase):
    GREEN = [{"conclusion": "SUCCESS"}]

    def test_pass_chain_deepseek_then_sonnet_same_sha_then_merge(self):
        ops = FakeOps(["PASS", "PASS"])
        res = p.drive(piece(), pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls], ["review", "review", "merge"])
        self.assertEqual(ops.calls[0][1], "deepseek")
        self.assertEqual(ops.calls[1][1], "sonnet")
        self.assertEqual(ops.calls[0][2], ops.calls[1][2])  # same head SHA

    def test_deepseek_fail_fixes_and_re_reviews_new_sha(self):
        ops = FakeOps(["FAIL: bug", "PASS", "PASS"])
        res = p.drive(piece(), pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls],
                         ["review", "fix", "review", "review", "merge"])
        self.assertNotEqual(ops.calls[0][2], ops.calls[2][2])

    def test_sonnet_fail_fixes_and_re_reviews_from_deepseek(self):
        ops = FakeOps(["PASS", "FAIL: tests", "PASS", "PASS"])
        res = p.drive(piece(), pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls],
                         ["review", "review", "fix", "review", "review", "merge"])
        self.assertEqual(ops.calls[3][1], "deepseek")

    def test_conflict_routes_back_to_fix_and_re_review(self):
        ops = FakeOps(["PASS", "PASS"])
        res = p.drive(piece(), pr(mergeable=False), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls], ["fix", "review", "review", "merge"])

    def test_merge_step_conflict_fixes_and_re_reviews(self):
        ops = FakeOps(["PASS", "PASS", "PASS", "PASS"], merge_conflict_once=True)
        res = p.drive(piece(), pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls],
                         ["review", "review", "merge", "fix", "review", "review", "merge"])

    def test_auto_chain_flag_selects_sonnet_and_no_boss_ok(self):
        import review_loop as rl
        self.assertEqual(rl.AUTO_REVIEWERS, ("deepseek-1214", "sonnet-5.6"))
        self.assertIn("claude-sonnet-5-6", rl.DEFAULT_REVIEWER_CMD_2_SONNET)
        self.assertIn("opus-5.6", rl.REVIEWERS)  # legacy default untouched




class AutoChainConflictTests(unittest.TestCase):
    def test_review_loop_auto_chain_conflict_fixes_and_re_reviews(self):
        import review_loop as rl
        state = {"sha": "b" * 40, "conflicts": 1, "calls": []}

        def resolve(pr):
            return state["sha"]

        def reviewer(name, pr, sha, rnd):
            state["calls"].append(("review", name, sha))
            return rl.ReviewOutcome(rl.PASS, ())

        def fixer(name, pr, sha, findings, rnd):
            state["calls"].append(("fix", list(findings)))
            state["sha"] = "%040x" % (int(state["sha"], 16) + 1)
            return rl.FixOutcome(sha=state["sha"], findings_fixed=1)

        def merge(pr, sha):
            state["calls"].append(("merge", sha))
            return rl.MergeOutcome(True, "e" * 40, "")

        def conflict(pr, sha):
            if state["conflicts"]:
                state["conflicts"] -= 1
                return "PR conflicts with main"
            return None

        loop = rl.ReviewLoop(pr=7, resolve_head=resolve, run_reviewer=reviewer,
                             apply_fix=fixer, merge=merge, reviewers=rl.AUTO_REVIEWERS,
                             auto_chain=True, conflict_reason_fn=conflict, max_fix_rounds=2)
        res = loop.run()
        self.assertEqual(res.status, "merged")
        kinds = [c[0] for c in state["calls"]]
        self.assertEqual(kinds, ["review", "review", "fix", "review", "review", "merge"])
        shas = [c[2] for c in state["calls"] if c[0] == "review"]
        self.assertEqual(shas[0], shas[1])
        self.assertNotEqual(shas[0], shas[2])
        self.assertEqual(shas[2], shas[3])


if __name__ == "__main__":
    unittest.main()
