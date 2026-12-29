"""Tests for the ready-for-qa automatic review-to-merge pipeline.

Covers pass-both (now ready-for-approval until Boss approves), one-fail, conflict and
missing-signature, same-SHA, reviewer order, base/main gate, mergeable/mergeStateStatus
wait, pre-merge re-fetch, model denylist, Pacific date normalization and error reporting.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


def approved_pr(n=64, sha=SHA, **k):
    d = pr(n, sha, boss_ok=True, boss_ok_sha=sha)
    d.update(k)
    return d


class Ops:
    def __init__(self, confirm=True, sha=SHA, pr_view=None):
        self.calls, self.confirm, self.sha = [], confirm, sha
        self.pr_view = pr_view
        self.merged = False

    def merge(self, n, sha):
        self.calls.append(("merge", n, sha))
        self.merged = bool(self.confirm)
        return {"merged": self.confirm}

    def get_pr(self, n):
        if self.merged:
            return {"state": "MERGED", "merged": True, "headRefOid": self.sha}
        if self.pr_view is not None:
            return dict(self.pr_view)
        return approved_pr(n, self.sha)


class ReadyForQaPipelineTests(unittest.TestCase):
    # 1. pass-both -> ready-for-approval (approval row), merges only after Boss approval
    def test_pass_both_requires_boss_approval(self):
        res = p.evaluate(piece(), pr(), {"64": both()}, GREEN)
        self.assertEqual(res["action"], "ready_for_approval")
        self.assertFalse(res["merge"])
        self.assertTrue(res["report"])
        self.assertEqual(res["approval"]["status"], "pending_boss_approval")
        self.assertEqual(res["approval"]["head_sha"], SHA)
        ops, reports = Ops(), []
        out = p.run_tick([{"piece": piece(), "pr": pr()}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN, report=reports.append)
        self.assertEqual(out["merged"], [])
        self.assertEqual(ops.calls, [])
        self.assertEqual(len(out["approvals"]), 1)
        self.assertEqual(out["approvals"][0]["kind"], "merge_approval")
        self.assertEqual(reports[0]["event"], "approval_needed")
        # with Boss's explicit approval on that exact SHA, the merge runs
        ok_pr = approved_pr()
        res2 = p.evaluate(piece(), ok_pr, {"64": both()}, GREEN)
        self.assertEqual(res2["action"], "merge")
        self.assertTrue(res2["merge"])
        self.assertIsNone(res2["reason"])
        ops2, reports2 = Ops(), []
        out2 = p.run_tick([{"piece": piece(), "pr": ok_pr}], {"64": both()}, ops2,
                          checks_for=lambda n, s: GREEN, report=reports2.append)
        self.assertEqual(out2["merged"], [64])
        self.assertEqual(ops2.calls, [("merge", 64, SHA)])
        self.assertEqual(reports2[0]["event"], "merged")

    def test_approval_must_name_the_reviewed_sha(self):
        stale_ok = approved_pr(boss_ok=True, boss_ok_sha=NEW)
        res = p.evaluate(piece(), stale_ok, {"64": both()}, GREEN)
        self.assertEqual(res["action"], "ready_for_approval")
        self.assertFalse(res["merge"])
        no_flag = pr(boss_ok=True)
        self.assertEqual(p.evaluate(piece(), no_flag, {"64": both()}, GREEN)["action"],
                         "ready_for_approval")

    def test_signature_mapping_accepts_list_and_single(self):
        self.assertTrue(p.merge_check(approved_pr(), {"64": [ds(), sn()]}, GREEN)[0])
        # single signature text is assigned by reviewer identity
        self.assertTrue(p.merge_check(approved_pr(), {"64": sig_text()}, GREEN)[0] is False)
        self.assertEqual(p.evaluate(piece(), pr(), {"64": {"deepseek": ds()}}, GREEN)["action"], "run_review")
        # merge_check requires approval too
        self.assertFalse(p.merge_check(pr(), {"64": both()}, GREEN)[0])

    # 2. one-fail -> send back, never merge
    def test_deepseek_fail_sends_back_and_never_merges(self):
        sigs = {"deepseek": ds(verdict="FAIL: bug"), "sonnet": sn()}
        res = p.evaluate(piece(), approved_pr(), {"64": sigs}, GREEN)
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
        res = p.evaluate(piece(), approved_pr(), {"64": sigs}, GREEN)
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
            res = p.evaluate(piece(), approved_pr(**bad), {"64": both()}, GREEN)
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
        self.assertFalse(p.merge_check(approved_pr(), {}, GREEN)[0])
        self.assertFalse(p.merge_check(approved_pr(), {"64": {"deepseek": ds()}}, GREEN)[0])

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
        # control: same SHA plus approval is fine
        res2 = p.evaluate(piece(), approved_pr(), {"64": {"deepseek": ds(SHA), "sonnet": sn(SHA)}}, GREEN)
        self.assertTrue(res2["merge"])
        # head moved after review -> stale, never merges
        res3 = p.evaluate(piece(), approved_pr(sha=NEW), {"64": {"deepseek": ds(SHA), "sonnet": sn(SHA)}}, GREEN)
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
        res = p.evaluate(piece(), approved_pr(), {"64": both()}, [{"conclusion": "FAILURE"}])
        self.assertEqual(res["action"], "wait")
        self.assertFalse(res["merge"])
        # unconfirmed merge is not reported as merged
        ops = Ops(confirm=False)
        out = p.run_tick([{"piece": piece(), "pr": approved_pr()}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN)
        self.assertEqual(out["merged"], [])
        self.assertEqual(out["held"][0]["action"], "wait")

    def test_conflict_helper(self):
        self.assertTrue(p.merge_conflict({"mergeable": False}))
        self.assertTrue(p.merge_conflict({"mergeStateStatus": "DIRTY"}))
        self.assertTrue(p.merge_conflict({"has_conflicts": True}))
        self.assertFalse(p.merge_conflict(pr()))
        self.assertFalse(p.merge_conflict({"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}))


class FixEdgeCaseTests(unittest.TestCase):
    # Finding 2: baseRefName must be exactly "main"
    def test_base_must_be_exactly_main(self):
        for bad in ({"baseRefName": None}, {"baseRefName": ""}, {"baseRefName": "master"},
                    {"baseRefName": "Main"}, {"baseRefName": "main2"}):
            res = p.evaluate(piece(), approved_pr(**bad), {"64": both()}, GREEN)
            self.assertEqual(res["action"], "hold_invalid_signature", bad)
            self.assertEqual(res["reason"], "PR base is not main", bad)
            self.assertFalse(res["merge"], bad)
            self.assertTrue(res["report"], bad)
        missing = approved_pr()
        missing.pop("baseRefName")
        self.assertEqual(p.evaluate(piece(), missing, {"64": both()}, GREEN)["action"],
                         "hold_invalid_signature")

    # Finding 3: mergeable UNKNOWN/None and mergeStateStatus UNKNOWN/None wait
    def test_merge_state_unknown_waits(self):
        for bad in ({"mergeable": "UNKNOWN"}, {"mergeable": None},
                    {"mergeStateStatus": "UNKNOWN"}, {"mergeStateStatus": None}, {"mergeStateStatus": ""}):
            for drop_mergeable in (False, True):
                view = approved_pr(**bad)
                if drop_mergeable:
                    view.pop("mergeable", None)
                res = p.evaluate(piece(), view, {"64": both()}, GREEN)
                self.assertEqual(res["action"], "wait", (bad, drop_mergeable))
                self.assertFalse(res["merge"], (bad, drop_mergeable))
                self.assertFalse(res["report"], (bad, drop_mergeable))
        no_mergeable = approved_pr()
        no_mergeable.pop("mergeable", None)
        self.assertEqual(p.evaluate(piece(), no_mergeable, {"64": both()}, GREEN)["action"], "wait")
        no_state = approved_pr()
        no_state.pop("mergeStateStatus", None)
        self.assertEqual(p.evaluate(piece(), no_state, {"64": both()}, GREEN)["action"], "wait")
        self.assertIsNotNone(p.merge_state_problem({"mergeable": "UNKNOWN"}))
        self.assertIsNotNone(p.merge_state_problem({}))
        self.assertIsNone(p.merge_state_problem(pr()))

    # Finding 3: re-fetch right before merge; head SHA moved -> hold, no merge call
    def test_premerge_refetch_rejects_moved_head(self):
        moved = approved_pr(sha=NEW, boss_ok_sha=NEW)
        ops, reports = Ops(pr_view=moved), []
        out = p.run_tick([{"piece": piece(), "pr": approved_pr()}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN, report=reports.append)
        self.assertEqual(ops.calls, [])
        self.assertEqual(out["merged"], [])
        self.assertEqual(out["held"][0]["reason"], "head sha changed before merge")
        self.assertEqual(reports[0]["action"], "wait")

    def test_premerge_refetch_conflict_or_error_holds(self):
        conflict_view = approved_pr(mergeable="CONFLICTING")
        ops = Ops(pr_view=conflict_view)
        out = p.run_tick([{"piece": piece(), "pr": approved_pr()}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN)
        self.assertEqual(ops.calls, [])
        self.assertEqual(out["held"][0]["reason"], "merge conflict")

        class BoomOps(Ops):
            def get_pr(self, n):
                raise RuntimeError("gh down")

        ops2 = BoomOps()
        out2 = p.run_tick([{"piece": piece(), "pr": approved_pr()}], {"64": both()}, ops2,
                          checks_for=lambda n, s: GREEN)
        self.assertEqual(ops2.calls, [])
        self.assertIn("pre-merge PR fetch failed", out2["held"][0]["reason"])

    # Finding 4: denylist tokens rejected in reviewer and model
    def test_banned_tokens_rejected(self):
        for token in ("uncensored", "abliterated", "heretic", "nebius", "omh-heretic"):
            for field in ("reviewer", "model"):
                sig = {"reviewer": "deepseek-1214", "model": "deepseek-v4.1-flash-1214",
                       "commit": SHA, "date": "2026-12-27 10:00 PT", "verdict": "PASS",
                       "signed_off": "bot"}
                sig[field] = sig[field] + "-" + token
                self.assertIsNotNone(p.signature_problem(sig, SHA, "deepseek"), (token, field))
                self.assertIsNone(p.verdict_at_head(sig, SHA, "deepseek"), (token, field))
                clean = dict(ds())
                clean[field] = clean[field] + "-" + token
                self.assertIsNotNone(p.signature_problem(clean, SHA, "deepseek"), (token, field))
                self.assertIsNone(p.verdict_at_head(clean, SHA, "deepseek"), (token, field))
        # banned Sonnet variant in the sonnet slot never merges
        bad_sn = wf.parse_signature(sig_text("sonnet-5.6", "claude-sonnet-5-6-uncensored", SHA,
                                             "2026-12-27 10:10 PT"))
        res = p.evaluate(piece(), approved_pr(), {"64": {"deepseek": ds(), "sonnet": bad_sn}}, GREEN)
        self.assertFalse(res["merge"])
        self.assertEqual(res["action"], "run_review")

    # Finding 5: PT marker or parseable timezone, normalized; malformed rejected
    def test_dates_need_timezone_and_normalize_to_pt(self):
        # no timezone marker -> rejected
        for bad_date in ("2026-12-27 10:00", "TBD", "2026-13-40 10:00 PT",
                         "2026-12-27 25:00 PT", "not a date"):
            self.assertIsNone(p.parse_pt_time(bad_date), bad_date)
            bad = dict(ds(), date=bad_date)
            self.assertIsNotNone(p.signature_problem(bad, SHA, "deepseek"), bad_date)
            self.assertIsNone(p.verdict_at_head(bad, SHA, "deepseek"), bad_date)
        # UTC 18:00 = 10:00 PST
        utc = p.parse_pt_time("2026-12-27 18:00 UTC")
        self.assertIsNotNone(utc)
        self.assertEqual((utc.hour, utc.minute), (10, 0))
        off = p.parse_pt_time("2026-12-27 18:00+00:00")
        self.assertEqual((off.hour, off.minute), (10, 0))
        pst = p.parse_pt_time("2026-12-27 18:00-08:00")
        self.assertEqual((pst.hour, pst.minute), (18, 0))
        self.assertIsNotNone(p.parse_pt_time("2026-12-27T18:00:00Z"))
        # order compares normalized times: DS 19:00 UTC (11:00 PT) after Sonnet 10:05 PT
        res = p.evaluate(piece(), pr(), {"64": {"deepseek": ds(date="2026-12-27 19:00 UTC"),
                                               "sonnet": sn(date="2026-12-27 10:05 PT")}}, GREEN)
        self.assertEqual(res["action"], "hold_invalid_signature")
        self.assertIn("review order violation", res["reason"])
        # DS 17:00 UTC (09:00 PT) before Sonnet 10:05 PT is fine
        res2 = p.evaluate(piece(), approved_pr(), {"64": {"deepseek": ds(date="2026-12-27 17:00 UTC"),
                                                          "sonnet": sn(date="2026-12-27 10:05 PT")}}, GREEN)
        self.assertTrue(res2["merge"])

    # Finding 6: outer exception branch reports an error payload
    def test_run_tick_exception_reports_error_payload(self):
        ops, reports = Ops(), []

        def boom(n, s):
            raise RuntimeError("checks failed")

        out = p.run_tick([{"piece": piece(), "pr": approved_pr()}], {"64": both()}, ops,
                         checks_for=boom, report=reports.append)
        self.assertEqual(out["held"][0]["action"], "error")
        self.assertEqual(out["held"][0]["reason"], "RuntimeError: checks failed")
        self.assertEqual(len(reports), 1)
        self.assertEqual(reports[0]["event"], "pipeline_error")
        self.assertEqual(reports[0]["action"], "error")
        self.assertIn("checks failed", reports[0]["reason"])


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
                "headRefOid": self.sha, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                "boss_ok": True, "boss_ok_sha": self.sha, "files": ["x.py"]}


class DriveTests(unittest.TestCase):
    GREEN = [{"conclusion": "SUCCESS"}]

    def test_pass_chain_deepseek_then_sonnet_same_sha_then_merge(self):
        ops = FakeOps(["PASS", "PASS"])
        res = p.drive(piece(), approved_pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls], ["review", "review", "merge"])
        self.assertEqual(ops.calls[0][1], "deepseek")
        self.assertEqual(ops.calls[1][1], "sonnet")
        self.assertEqual(ops.calls[0][2], ops.calls[1][2])  # same head SHA

    def test_pass_chain_without_boss_approval_stops_for_approval(self):
        ops = FakeOps(["PASS", "PASS"])
        res = p.drive(piece(), pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertFalse(res["merged"])
        self.assertEqual(res["status"], "awaiting_approval")
        self.assertEqual([c[0] for c in ops.calls], ["review", "review"])
        self.assertEqual(res["approval"]["kind"], "merge_approval")

    def test_deepseek_fail_fixes_and_re_reviews_new_sha(self):
        ops = FakeOps(["FAIL: bug", "PASS", "PASS"])
        res = p.drive(piece(), approved_pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls],
                         ["review", "fix", "review", "review", "merge"])
        self.assertNotEqual(ops.calls[0][2], ops.calls[2][2])

    def test_sonnet_fail_fixes_and_re_reviews_from_deepseek(self):
        ops = FakeOps(["PASS", "FAIL: tests", "PASS", "PASS"])
        res = p.drive(piece(), approved_pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls],
                         ["review", "review", "fix", "review", "review", "merge"])
        self.assertEqual(ops.calls[3][1], "deepseek")

    def test_conflict_routes_back_to_fix_and_re_review(self):
        ops = FakeOps(["PASS", "PASS"])
        res = p.drive(piece(), approved_pr(mergeable=False), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls], ["fix", "review", "review", "merge"])

    def test_merge_step_conflict_fixes_and_re_reviews(self):
        ops = FakeOps(["PASS", "PASS", "PASS", "PASS"], merge_conflict_once=True)
        res = p.drive(piece(), approved_pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertTrue(res["merged"])
        self.assertEqual([c[0] for c in ops.calls],
                         ["review", "review", "merge", "fix", "review", "review", "merge"])

    def test_drive_refetch_moved_head_holds(self):
        class MovedOps(FakeOps):
            def get_pr(self, number):
                if self.merged:
                    return {"state": "MERGED", "merged": True}
                return {"state": "OPEN", "merged": False, "isDraft": False, "baseRefName": "main",
                        "headRefOid": NEW, "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                        "boss_ok": True, "boss_ok_sha": NEW}

        ops = MovedOps(["PASS", "PASS"])
        res = p.drive(piece(), approved_pr(), {}, ops, checks_for=lambda n, s: self.GREEN)
        self.assertFalse(res["merged"])
        self.assertEqual(res["status"], "held")
        self.assertIn("head sha changed before merge", res["reason"])
        self.assertEqual([c[0] for c in ops.calls], ["review", "review"])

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


class ApprovalGateRound2Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store_path = Path(self.tmp.name) / "approvals.json"

    def tearDown(self):
        self.tmp.cleanup()

    def github_pr(self, number=64, sha=SHA, comments=None, author="worker-bot", body=""):
        return p.normalize_github_pr({
            "number": number, "state": "OPEN", "isDraft": False, "headRefOid": sha,
            "baseRefName": "main", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
            "mergedAt": None, "mergeCommit": None, "body": body,
            "author": {"login": author}, "comments": comments or [],
            "statusCheckRollup": [{"conclusion": "SUCCESS"}],
        })

    def store_rows(self):
        return json.loads(self.store_path.read_text(encoding="utf-8"))["rows"]

    def test_github_shaped_pr_pending_row_then_boss_approval_then_merge(self):
        store = p.ApprovalStore(self.store_path)
        view = self.github_pr()  # real gh shape: no boss_ok fields
        self.assertFalse(view["boss_ok"])
        self.assertEqual(view["boss_ok_sha"], "")
        reports = []
        ops = Ops(pr_view=view)
        ops.approval_store = store
        out = p.run_tick([{"piece": piece(), "pr": view}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN, report=reports.append)
        self.assertEqual(out["merged"], [])
        self.assertEqual(len(out["approvals"]), 1)
        self.assertEqual([r["event"] for r in reports], ["approval_needed"])
        rows = self.store_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "pending_boss_approval")
        self.assertEqual(rows[0]["head_sha"], SHA)
        self.assertEqual(str(rows[0]["pr"]), "64")
        # repeated ticks: no duplicate row and no repeated approval_needed report
        reports2 = []
        out2 = p.run_tick([{"piece": piece(), "pr": view}], {"64": both()}, ops,
                          checks_for=lambda n, s: GREEN, report=reports2.append)
        self.assertEqual(out2["approvals"], [])
        self.assertEqual(reports2, [])
        self.assertEqual(len(self.store_rows()), 1)
        # Boss approval from the store: evaluate merges though the PR has no boss_ok fields
        store2 = p.ApprovalStore(self.store_path)
        store2.record_boss_approval(64, SHA, "boss_comment")
        res = p.evaluate(piece(), view, {"64": both()}, GREEN, {"approval_store": store2})
        self.assertEqual(res["action"], "merge")
        self.assertTrue(res["merge"])
        # and the pre-merge re-fetch (github shape, still no boss_ok fields) reads the store
        reports3 = []
        ops2 = Ops(pr_view=view)
        ops2.approval_store = store2
        out3 = p.run_tick([{"piece": piece(), "pr": view}], {"64": both()}, ops2,
                          checks_for=lambda n, s: GREEN, report=reports3.append)
        self.assertEqual(out3["merged"], [64])
        self.assertEqual(ops2.calls, [("merge", 64, SHA)])
        self.assertEqual(reports3[0]["event"], "merged")

    def test_store_path_persists_across_fresh_instances_and_premerge_reads_it(self):
        # Production shape: ops carries the approval store path, not a shared live object.
        view = self.github_pr()
        ops = Ops(pr_view=view)
        ops.approval_store = str(self.store_path)
        reports = []
        out = p.run_tick([{"piece": piece(), "pr": view}], {"64": both()}, ops,
                         checks_for=lambda n, s: GREEN, report=reports.append)
        self.assertEqual(out["merged"], [])
        self.assertEqual([r["event"] for r in reports], ["approval_needed"])
        rows = self.store_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "pending_boss_approval")
        # A new tick builds a brand new ApprovalStore from the file: no duplicate row,
        # no repeated approval_needed report, and the pending row is still there.
        ops2 = Ops(pr_view=view)
        ops2.approval_store = str(self.store_path)
        reports2 = []
        out2 = p.run_tick([{"piece": piece(), "pr": view}], {"64": both()}, ops2,
                          checks_for=lambda n, s: GREEN, report=reports2.append)
        self.assertEqual(out2["approvals"], [])
        self.assertEqual(reports2, [])
        self.assertEqual(len(self.store_rows()), 1)
        # Boss approval saved to the file is read by a fresh store in evaluate and in
        # the pre-merge re-fetch, even though the GitHub-shaped PR has no boss_ok fields.
        p.ApprovalStore(self.store_path).record_boss_approval(64, SHA, "boss_approval")
        fresh_store = p.ApprovalStore(self.store_path)
        self.assertTrue(fresh_store.is_approved(64, SHA))
        res = p.evaluate(piece(), view, {"64": both()}, GREEN, {"approval_store": fresh_store})
        self.assertEqual(res["action"], "merge")
        self.assertTrue(res["merge"])
        ops3 = Ops(pr_view=view)
        ops3.approval_store = str(self.store_path)
        reports3 = []
        out3 = p.run_tick([{"piece": piece(), "pr": view}], {"64": both()}, ops3,
                          checks_for=lambda n, s: GREEN, report=reports3.append)
        self.assertEqual(out3["merged"], [64])
        self.assertEqual(ops3.calls, [("merge", 64, SHA)])
        self.assertEqual(reports3[0]["event"], "merged")
        self.assertEqual(len(self.store_rows()), 1)
        self.assertEqual(self.store_rows()[0]["status"], "boss_approved")

    def test_github_boss_ok_comment_never_approves_or_merges(self):
        # Agents run gh as SkyLanter, so a Boss-OK comment from SkyLanter (or anyone)
        # must never count as approval. Only the approval store can approve a merge.
        store = p.ApprovalStore(self.store_path)
        view = self.github_pr()
        p.run_tick([{"piece": piece(), "pr": view}], {"64": both()}, Ops(pr_view=view),
                   checks_for=lambda n, s: GREEN, cfg={"approval_store": store})
        self.assertEqual(self.store_rows()[0]["status"], "pending_boss_approval")
        texts = [
            "Boss OK: " + SHA,
            "boss-approved: " + SHA,
            "> Boss OK: " + SHA,
            "not Boss OK: " + SHA,
            "Do not merge yet. Reply Boss OK " + SHA + " to approve.",
            "Boss OK: " + SHA + "\nPosted by the pipeline bot.",
            "Boss OK: " + SHA[:7],
        ]
        for text in texts:
            approved = self.github_pr(comments=[{"author": {"login": "SkyLanter"}, "body": text}],
                                      author="SkyLanter", body=text)
            self.assertFalse(approved["boss_ok"], text)
            self.assertEqual(approved["boss_ok_sha"], "", text)
            self.assertEqual(approved["boss_source"], "", text)
            ops = Ops(pr_view=approved)
            ops.approval_store = store
            reports = []
            out = p.run_tick([{"piece": piece(), "pr": approved}], {"64": both()}, ops,
                             checks_for=lambda n, s: GREEN, report=reports.append)
            self.assertEqual(out["merged"], [], text)
            self.assertEqual(ops.calls, [], text)
            self.assertEqual(out["held"][0]["reason"], "awaiting Boss merge approval", text)
            self.assertEqual(self.store_rows()[0]["status"], "pending_boss_approval", text)
            res = p.evaluate(piece(), approved, {"64": both()}, GREEN, {"approval_store": store})
            self.assertEqual(res["action"], "ready_for_approval", text)
            self.assertFalse(res["merge"], text)
        self.assertEqual(len(self.store_rows()), 1)

    def test_approve_merge_cli_records_boss_approval_for_exact_sha(self):
        # Boss's approval reaches the store through approve_merge / the CLI only.
        rc = p.main(["approve", "--store", str(self.store_path), "--pr", "64", "--sha", SHA])
        self.assertEqual(rc, 0)
        rows = self.store_rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "boss_approved")
        self.assertTrue(rows[0]["boss_ok"])
        self.assertEqual(rows[0]["head_sha"], SHA)
        self.assertEqual(rows[0]["approval_source"], "boss_approval")
        view = self.github_pr()
        res = p.evaluate(piece(), view, {"64": both()}, GREEN,
                         {"approval_store": p.ApprovalStore(self.store_path)})
        self.assertEqual(res["action"], "merge")
        self.assertTrue(res["merge"])
        # Approval for a different head SHA never approves this one.
        other = "c" * 40
        p.approve_merge(self.store_path, 64, other)
        self.assertTrue(p.ApprovalStore(self.store_path).is_approved(64, SHA))
        self.assertTrue(p.ApprovalStore(self.store_path).is_approved(64, other))
        self.assertFalse(p.ApprovalStore(self.store_path).is_approved(64, "d" * 40))
        # A short or non-hex SHA is refused by the CLI.
        with self.assertRaises(SystemExit):
            p.main(["approve", "--store", str(self.store_path), "--pr", "64", "--sha", SHA[:7]])

    def test_real_github_adapter_requests_required_fields_and_ignores_boss_ok_comments(self):
        seen = []
        raw = {"number": 105, "state": "OPEN", "isDraft": False, "headRefOid": SHA,
               "baseRefName": "main", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
               "mergedAt": None, "mergeCommit": None, "body": "Boss OK: " + SHA,
               "author": {"login": "SkyLanter"},
               "comments": [{"author": {"login": "SkyLanter"}, "body": "Boss OK: " + SHA}]}

        def fake_gh(args, timeout=90):
            seen.append(list(args))
            return json.dumps(raw)

        with mock.patch.object(p, "_gh", fake_gh):
            got = p.GitHubOps("SkyLanter/Hermes").get_pr(105)
        self.assertEqual(len(seen), 1)
        fields = seen[0][seen[0].index("--json") + 1]
        for f in ("baseRefName", "mergeable", "mergeStateStatus", "headRefOid"):
            self.assertIn(f, fields.split(","), f)
        self.assertEqual(got["headRefOid"], SHA)
        self.assertEqual(got["baseRefName"], "main")
        self.assertEqual(got["mergeable"], "MERGEABLE")
        self.assertEqual(got["mergeStateStatus"], "CLEAN")
        self.assertFalse(got["boss_ok"])
        self.assertEqual(got["boss_ok_sha"], "")
        self.assertEqual(got["boss_source"], "")
        # non-Boss comments never count either
        raw["comments"] = [{"author": {"login": "random-bot"}, "body": "Boss OK: " + SHA}]
        self.assertFalse(p.normalize_github_pr(raw)["boss_ok"])

    def test_review_loop_live_adapter_requests_merge_fields(self):
        import pr_review_loop_cli as cli
        seen = {}

        def fake_gh(args, timeout=90):
            seen["args"] = list(args)
            return json.dumps({"number": 105, "title": "t", "state": "OPEN", "isDraft": False,
                               "headRefOid": SHA, "baseRefName": "main", "mergeable": "MERGEABLE",
                               "mergeStateStatus": "CLEAN", "mergedAt": None, "body": "",
                               "author": {"login": "x"}, "comments": [], "statusCheckRollup": []})

        with mock.patch.object(cli, "_gh", fake_gh):
            got = cli.LiveAdapters("SkyLanter/Hermes", {"boss_login": "SkyLanter"}).get_pr(105)
        fields = seen["args"][seen["args"].index("--json") + 1]
        for f in ("baseRefName", "mergeable", "mergeStateStatus", "headRefOid"):
            self.assertIn(f, fields.split(","), f)
        self.assertEqual(got["baseRefName"], "main")
        self.assertEqual(got["mergeable"], "MERGEABLE")
        self.assertEqual(got["mergeStateStatus"], "CLEAN")


class MergeStateStrictTests(unittest.TestCase):
    def test_anything_other_than_mergeable_never_reaches_approval_or_merge(self):
        for bad in ("FALSE", "false", "CONFLICTING", "UNKNOWN", "TRUE", "maybe", "", None,
                    "mergeable", "Mergeable", True):
            view = approved_pr(mergeable=bad)
            res = p.evaluate(piece(), view, {"64": both()}, GREEN)
            self.assertNotIn(res["action"], ("ready_for_approval", "merge"), bad)
            self.assertFalse(res["merge"], bad)
        self.assertEqual(p.evaluate(piece(), approved_pr(mergeable="FALSE"),
                                    {"64": both()}, GREEN)["action"], "send_back")
        self.assertIsNotNone(p.merge_state_problem({"mergeable": "FALSE", "mergeStateStatus": "CLEAN"}))
        self.assertIsNotNone(p.merge_state_problem({"mergeable": "TRUE", "mergeStateStatus": "CLEAN"}))
        self.assertIsNotNone(p.merge_state_problem({"mergeable": "mergeable", "mergeStateStatus": "CLEAN"}))

    def test_unexpected_merge_state_status_never_reaches_approval_or_merge(self):
        for bad_state in ("WEIRD", "clean", "UNKNOWN", "", None, "DRAFT", "CONFLICTING", "DIRTY"):
            view = approved_pr(mergeStateStatus=bad_state)
            res = p.evaluate(piece(), view, {"64": both()}, GREEN)
            self.assertNotIn(res["action"], ("ready_for_approval", "merge"), bad_state)
            self.assertFalse(res["merge"], bad_state)
            ops = Ops(pr_view=view)
            out = p.run_tick([{"piece": piece(), "pr": approved_pr()}], {"64": both()}, ops,
                             checks_for=lambda n, s: GREEN)
            self.assertEqual(ops.calls, [], bad_state)
            self.assertEqual(out["merged"], [], bad_state)

    def test_premerge_refetch_unexpected_mergeable_holds_no_merge(self):
        for bad, reason in (("FALSE", "merge conflict"), ("TRUE", "mergeable is TRUE")):
            ops = Ops(pr_view=approved_pr(mergeable=bad, mergeStateStatus="CLEAN"))
            out = p.run_tick([{"piece": piece(), "pr": approved_pr()}], {"64": both()}, ops,
                             checks_for=lambda n, s: GREEN)
            self.assertEqual(ops.calls, [], bad)
            self.assertEqual(out["merged"], [], bad)
            self.assertEqual(out["held"][0]["reason"], reason, bad)

    def test_premerge_fresh_pr_never_inherits_stale_boss_ok(self):
        # The initial PR record carries an injected boss_ok; the fresh real-GitHub-shaped
        # read has none, so the merge must hold for missing Boss approval.
        raw = {"number": 64, "state": "OPEN", "isDraft": False, "headRefOid": SHA,
               "baseRefName": "main", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
               "author": {"login": "worker-bot"}, "comments": []}
        normalized = p.normalize_github_pr(raw)
        self.assertFalse(normalized["boss_ok"])
        for fresh in (normalized, raw):
            ops = Ops(pr_view=fresh)
            out = p.run_tick([{"piece": piece(), "pr": approved_pr()}], {"64": both()}, ops,
                             checks_for=lambda n, s: GREEN)
            self.assertEqual(ops.calls, [])
            self.assertEqual(out["merged"], [])
            self.assertEqual(out["held"][0]["reason"], "Boss merge approval missing")


if __name__ == "__main__":
    unittest.main()
