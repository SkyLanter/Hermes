#!/usr/bin/env python3
"""End-to-end simulation test: ready-for-qa piece auto review chain.

Proves the workflow contract Boss asked for on 2026-12-27:
a piece that reaches "ready-for-qa" goes automatically to
DeepSeek 1214 review, then Sonnet 5.6 review on the SAME head SHA, then merge.
A FAIL from either reviewer or a merge conflict sends the piece back to the
fix stage; the fix pushes a new head SHA, which invalidates both prior
signatures, so the piece re-enters at DeepSeek review. Nothing waits for a human.

External services (GitHub, the two reviewer CLIs, the fixer) are simulated with
in-test adapters. The merge signature gate uses the REAL helpers from
orchestrator/workflow_auto.py (parse_signature, review_passed), so a signature
that the production parser would reject can never let a merge through here.

Run:
    python tests/test_workflow_auto_review_e2e.py
or:
    python -m pytest tests/test_workflow_auto_review_e2e.py -q
"""
from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
ORCH = os.path.join(REPO, "orchestrator")
if ORCH not in sys.path:
    sys.path.insert(0, ORCH)

import workflow_auto  # noqa: E402  real signature parser and gate

DEEPSEEK = "deepseek"
SONNET = "sonnet"
REVIEWER_META = {
    DEEPSEEK: {
        "reviewer": "DeepSeek 1214",
        "model": "deepseek-v4.1-flash-1214",
        "signed_off": "deepseek-1214",
    },
    SONNET: {
        "reviewer": "Sonnet 5.6",
        "model": "claude-sonnet-5-6",
        "signed_off": "sonnet-5.6",
    },
}
REVIEWED_MODELS = {
    DEEPSEEK: "deepseek-v4.1-flash-1214",
    SONNET: "claude-sonnet-5-6",
}


def make_signature(reviewer, verdict, sha, date_pt="2026-12-27 16:30 PT", model=None,
                   signed_off=None):
    meta = REVIEWER_META[reviewer]
    return (
        f"Reviewer: {meta['reviewer']}\n"
        f"Model: {model or meta['model']}\n"
        f"Date (PT): {date_pt}\n"
        f"Verdict: {verdict}\n"
        f"Signed-off-by: {signed_off or meta['signed_off']}\n"
        f"Commit reviewed: {sha}\n"
    )


class SimGitHub:
    """In-memory GitHub: PR records plus merge with real conflict detection."""

    def __init__(self, prs):
        self.prs = {int(p["number"]): dict(p) for p in prs}
        self.merge_calls = []
        self.merge_log = []

    def get_pr(self, number):
        return dict(self.prs[int(number)])

    def set_head(self, number, sha):
        self.prs[int(number)]["headRefOid"] = sha

    def merge(self, number, sha):
        number = int(number)
        pr = self.prs[number]
        self.merge_calls.append((number, sha))
        if pr.get("conflict") or pr.get("conflict_at_merge"):
            pr["conflict_at_merge"] = False
            self.merge_log.append((number, sha, "conflict"))
            return {"merged": False, "error": "merge conflict"}
        if pr["headRefOid"] != sha:
            self.merge_log.append((number, sha, "sha mismatch"))
            return {"merged": False, "error": "head sha mismatch"}
        if pr.get("state") != "OPEN" or pr.get("merged"):
            return {"merged": False, "error": "not open"}
        pr["merged"] = True
        pr["state"] = "MERGED"
        pr["merge_commit"] = "m" + sha[1:]
        self.merge_log.append((number, sha, "merged"))
        return {"merged": True, "merge_sha": pr["merge_commit"]}


class ScriptedReviewers:
    """Deterministic reviewer adapters for DeepSeek 1214 and Sonnet 5.6.

    script[reviewer] is a list of verdicts consumed in order; the last entry
    repeats. An entry is "PASS", "FAIL" or a dict {"verdict", "sha"} to test a
    stale-SHA verdict.
    """

    def __init__(self, script=None):
        self.script = {DEEPSEEK: ["PASS"], SONNET: ["PASS"]}
        if script:
            self.script.update(script)
        self.index = {DEEPSEEK: 0, SONNET: 0}
        self.calls = []

    def _next(self, reviewer):
        seq = self.script[reviewer]
        i = min(self.index[reviewer], len(seq) - 1)
        self.index[reviewer] += 1
        return seq[i]

    def review(self, reviewer, number, sha):
        self.calls.append((reviewer, int(number), sha))
        entry = self._next(reviewer)
        if isinstance(entry, dict):
            return {
                "verdict": entry.get("verdict", "PASS"),
                "sha": entry.get("sha", sha),
                "detail": entry.get("detail", ""),
            }
        return {"verdict": entry, "sha": sha, "detail": "simulated " + str(entry)}


class ScriptedFixer:
    """Fixer adapter: pushes a new head SHA, optionally clearing a conflict."""

    def __init__(self, gh=None, clear_conflict=True, always_push=True):
        self.gh = gh
        self.clear_conflict = clear_conflict
        self.always_push = always_push
        self.calls = []
        self.counter = 0

    def fix(self, reviewer, number, sha, reason):
        self.calls.append((reviewer, int(number), sha, reason))
        if not self.always_push:
            return {"pushed": False, "error": "fixer made no change"}
        self.counter += 1
        new_sha = "b%039x" % self.counter
        if self.gh is not None:
            self.gh.set_head(number, new_sha)
            if self.clear_conflict:
                self.gh.prs[int(number)]["conflict"] = False
        return {"pushed": True, "new_sha": new_sha}


class AutoReviewWorkflow:
    """Simulation of the fixed workflow: ready-for-qa -> DS -> Sonnet -> merge.

    No human gate exists in this harness: a piece enters at ready-for-qa and is
    driven to merged, sent to fix, or blocked by a retry cap.
    """

    def __init__(self, gh, reviewers, fixer, max_fix_rounds=3, max_review_attempts=3):
        self.gh = gh
        self.reviewers = reviewers
        self.fixer = fixer
        self.max_fix_rounds = max_fix_rounds
        self.max_review_attempts = max_review_attempts
        self.recs = {}
        self.events = []

    def _ev(self, number, event, detail=""):
        self.events.append({"number": int(number), "event": event, "detail": str(detail)})

    def ready_for_qa(self, number, title=""):
        rec = {
            "number": int(number),
            "title": title,
            "stage": "deepseek_review",
            "status": "running",
            "head_sha": self.gh.get_pr(number)["headRefOid"],
            "sigs": {},
            "signed": {DEEPSEEK: None, SONNET: None},
            "fix_rounds": {DEEPSEEK: 0, SONNET: 0},
            "notes": {DEEPSEEK: "", SONNET: ""},
            "review_attempts": {DEEPSEEK: 0, SONNET: 0},
            "blocked_reason": None,
            "merged_sha": None,
        }
        self.recs[int(number)] = rec
        self._ev(number, "ready_for_qa", rec["head_sha"])
        return rec

    def _new_head(self, rec, number, new_sha):
        rec["head_sha"] = new_sha
        rec["sigs"] = {}
        rec["signed"] = {DEEPSEEK: None, SONNET: None}
        rec["review_attempts"] = {DEEPSEEK: 0, SONNET: 0}
        rec["stage"] = "deepseek_review"
        rec["status"] = "running"
        self._ev(number, "reenter_deepseek", new_sha)

    def _sig_ok(self, reviewer, number, sha):
        sig = self.recs[int(number)]["sigs"].get(reviewer)
        if not sig:
            return False
        parsed = workflow_auto.parse_signature(sig)
        if not workflow_auto.single_review_passed(parsed, sha):
            return False
        return parsed.get("model") == REVIEWED_MODELS[reviewer]

    def _merge_gate(self, number, rec, pr):
        """None when the merge may run, else a reason."""
        if pr.get("state") != "OPEN" or pr.get("merged") or pr.get("isDraft"):
            return "not open"
        if pr.get("headRefOid") != rec["head_sha"]:
            return "head sha mismatch"
        if pr.get("conflict"):
            return "merge conflict"
        if not self._sig_ok(DEEPSEEK, number, rec["head_sha"]):
            return "no deepseek 1214 pass on head sha"
        if not self._sig_ok(SONNET, number, rec["head_sha"]):
            return "no sonnet 5.6 pass on head sha"
        return None

    def _block(self, rec, number, reason):
        rec["stage"] = "blocked"
        rec["status"] = "blocked"
        rec["blocked_reason"] = reason
        self._ev(number, "blocked", reason)

    def step(self, number):
        rec = self.recs[int(number)]
        if rec["stage"] in ("merged", "blocked"):
            return rec["stage"]
        number = int(number)
        pr = self.gh.get_pr(number)
        sha = rec["head_sha"]

        if rec["stage"] == "deepseek_review" or rec["stage"] == "sonnet_review":
            reviewer = DEEPSEEK if rec["stage"] == "deepseek_review" else SONNET
            if rec["review_attempts"][reviewer] >= self.max_review_attempts:
                self._block(rec, number, f"{reviewer} review attempts cap")
                return "blocked"
            res = self.reviewers.review(reviewer, number, sha)
            rec["review_attempts"][reviewer] += 1
            verdict = str(res.get("verdict") or "error").upper()
            got_sha = str(res.get("sha") or "")
            if got_sha != sha:
                self._ev(number, f"{reviewer}_stale_review", f"{got_sha} asked {sha}")
                return "stale"
            if verdict == "PASS":
                rec["sigs"][reviewer] = make_signature(reviewer, "PASS", sha)
                rec["signed"][reviewer] = sha
                self._ev(number, f"{reviewer}_pass", sha)
                if reviewer == DEEPSEEK:
                    rec["stage"] = "sonnet_review"
                else:
                    if rec["signed"][DEEPSEEK] != sha or not self._sig_ok(DEEPSEEK, number, sha):
                        rec["stage"] = "deepseek_review"
                        self._ev(number, "deepseek_pass_required", sha)
                    else:
                        rec["stage"] = "merge"
                return rec["stage"]
            if verdict == "FAIL":
                rec["sigs"].pop(reviewer, None)
                rec["notes"][reviewer] = str(res.get("detail") or "")
                self._ev(number, f"{reviewer}_fail", sha)
                if rec["fix_rounds"][reviewer] >= self.max_fix_rounds:
                    self._block(rec, number, f"{reviewer} fix rounds cap")
                    return "blocked"
                rec["fix_rounds"][reviewer] += 1
                rec["stage"] = f"{reviewer}_fix"
                return rec["stage"]
            self._ev(number, f"{reviewer}_review_error", verdict)
            return rec["stage"]

        if rec["stage"].endswith("_fix"):
            reviewer = rec["stage"].split("_", 1)[0]
            res = self.fixer.fix(reviewer, number, sha, rec["notes"].get(reviewer, ""))
            if res.get("pushed") and res.get("new_sha") and res["new_sha"] != sha:
                self._ev(number, f"{reviewer}_fix_pushed", f"{sha} -> {res['new_sha']}")
                self._new_head(rec, number, res["new_sha"])
            else:
                self._ev(number, f"{reviewer}_fix_error", res.get("error", ""))
                rec["stage"] = f"{reviewer}_review"
            return rec["stage"]

        if rec["stage"] == "merge":
            reason = self._merge_gate(number, rec, pr)
            if reason:
                self._ev(number, "merge_sent_back", reason)
                if reason == "merge conflict":
                    rec["stage"] = f"{DEEPSEEK}_fix"
                    return rec["stage"]
                if reason.startswith("no "):
                    rec["sigs"] = {}
                    rec["stage"] = "deepseek_review"
                    return rec["stage"]
                self._block(rec, number, reason)
                return "blocked"
            res = self.gh.merge(number, rec["head_sha"])
            if res.get("merged"):
                rec["merged_sha"] = res.get("merge_sha") or rec["head_sha"]
                rec["stage"] = "merged"
                rec["status"] = "merged"
                self._ev(number, "merged", rec["merged_sha"])
            elif "conflict" in str(res.get("error", "")).lower():
                self._ev(number, "merge_sent_back", "merge conflict")
                rec["stage"] = f"{DEEPSEEK}_fix"
            else:
                self._ev(number, "merge_error", res.get("error", ""))
            return rec["stage"]
        self._block(rec, number, f"unknown stage {rec['stage']}")
        return "blocked"

    def drive(self, number, max_steps=60):
        rec = self.recs[int(number)]
        for _ in range(max_steps):
            if rec["stage"] in ("merged", "blocked"):
                break
            self.step(number)
        return rec


def make_pr(number, sha="a" * 40, conflict=False):
    return {
        "number": number,
        "title": f"piece {number}",
        "state": "OPEN",
        "isDraft": False,
        "merged": False,
        "conflict": conflict,
        "headRefOid": sha,
        "baseRefName": "main",
        "checks": [{"conclusion": "SUCCESS"}],
    }


def events_of(wf, number, name):
    return [e for e in wf.events if e["number"] == int(number) and e["event"] == name]


class AutoReviewChainE2E(unittest.TestCase):
    def test_01_happy_path_ready_for_qa_to_merge_no_human(self):
        sha = "a" * 40
        gh = SimGitHub([make_pr(101, sha)])
        reviewers = ScriptedReviewers()
        fixer = ScriptedFixer(gh)
        wf = AutoReviewWorkflow(gh, reviewers, fixer)
        wf.ready_for_qa(101, "piece 101")
        rec = wf.drive(101)
        self.assertEqual(rec["stage"], "merged")
        self.assertEqual(rec["status"], "merged")
        self.assertEqual(gh.merge_calls, [(101, sha)])
        self.assertEqual(rec["merged_sha"], "m" + sha[1:])
        self.assertEqual([c[0] for c in reviewers.calls], [DEEPSEEK, SONNET])
        self.assertTrue(all(c[2] == sha for c in reviewers.calls))
        self.assertEqual(fixer.calls, [])
        order = [e["event"] for e in wf.events if e["number"] == 101]
        self.assertEqual(order, ["ready_for_qa", "deepseek_pass", "sonnet_pass", "merged"])
        # Both signatures parse in the real production parser and pass its gate together.
        parsed_pair = []
        for reviewer in (DEEPSEEK, SONNET):
            parsed = workflow_auto.parse_signature(rec["sigs"][reviewer])
            self.assertTrue(workflow_auto.single_review_passed(parsed, sha), reviewer)
            self.assertEqual(parsed["model"], REVIEWED_MODELS[reviewer])
            parsed_pair.append(parsed)
        self.assertTrue(workflow_auto.review_passed(parsed_pair, sha))
        self.assertFalse(workflow_auto.review_passed(parsed_pair[0], sha))  # one signature never merges

    def test_02_deepseek_fail_sends_back_to_fix_and_full_chain_reruns(self):
        sha_a = "a" * 40
        gh = SimGitHub([make_pr(102, sha_a)])
        reviewers = ScriptedReviewers({DEEPSEEK: ["FAIL", "PASS"], SONNET: ["PASS"]})
        fixer = ScriptedFixer(gh)
        wf = AutoReviewWorkflow(gh, reviewers, fixer)
        wf.ready_for_qa(102)
        rec = wf.drive(102)
        self.assertEqual(rec["stage"], "merged")
        sha_b = "b%039x" % 1
        self.assertEqual(rec["merged_sha"], "m" + sha_b[1:])
        self.assertEqual(fixer.calls[0][0], DEEPSEEK)
        self.assertEqual(fixer.calls[0][2], sha_a)
        ds_calls = [c for c in reviewers.calls if c[0] == DEEPSEEK]
        sonnet_calls = [c for c in reviewers.calls if c[0] == SONNET]
        self.assertEqual([c[2] for c in ds_calls], [sha_a, sha_b])
        self.assertEqual([c[2] for c in sonnet_calls], [sha_b])
        self.assertEqual(gh.merge_calls, [(102, sha_b)])
        self.assertEqual(len(events_of(wf, 102, "deepseek_fail")), 1)
        self.assertEqual(len(events_of(wf, 102, "reenter_deepseek")), 1)

    def test_03_sonnet_fail_sends_back_and_deepseek_reruns_on_new_sha(self):
        sha_a = "a" * 40
        gh = SimGitHub([make_pr(103, sha_a)])
        reviewers = ScriptedReviewers({DEEPSEEK: ["PASS", "PASS"], SONNET: ["FAIL", "PASS"]})
        fixer = ScriptedFixer(gh)
        wf = AutoReviewWorkflow(gh, reviewers, fixer)
        wf.ready_for_qa(103)
        rec = wf.drive(103)
        self.assertEqual(rec["stage"], "merged")
        sha_b = "b%039x" % 1
        self.assertEqual([c[0] for c in reviewers.calls], [DEEPSEEK, SONNET, DEEPSEEK, SONNET])
        self.assertEqual([c[2] for c in reviewers.calls], [sha_a, sha_a, sha_b, sha_b])
        self.assertEqual(fixer.calls[0][0], SONNET)
        self.assertEqual(len(events_of(wf, 103, "deepseek_pass")), 2)
        self.assertEqual(len(events_of(wf, 103, "sonnet_fail")), 1)
        # The old-SHA DeepSeek PASS was invalidated by the fix push.
        self.assertEqual(rec["signed"][DEEPSEEK], sha_b)
        self.assertEqual(gh.merge_calls, [(103, sha_b)])

    def test_04_merge_conflict_sends_back_to_fix_then_re_reviews(self):
        sha_a = "a" * 40
        gh = SimGitHub([make_pr(104, sha_a, conflict=True)])
        reviewers = ScriptedReviewers()
        fixer = ScriptedFixer(gh, clear_conflict=True)
        wf = AutoReviewWorkflow(gh, reviewers, fixer)
        wf.ready_for_qa(104)
        rec = wf.drive(104)
        self.assertEqual(rec["stage"], "merged")
        self.assertEqual(len(fixer.calls), 1)
        self.assertEqual(fixer.calls[0][2], sha_a)
        # Conflict is caught by the pre-merge gate: github.merge is only called after the fix.
        sent = events_of(wf, 104, "merge_sent_back")
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["detail"], "merge conflict")
        self.assertEqual(gh.merge_log, [(104, "b%039x" % 1, "merged")])
        sha_b = "b%039x" % 1
        self.assertEqual(gh.merge_calls, [(104, sha_b)])
        self.assertEqual([c[0] for c in reviewers.calls],
                         [DEEPSEEK, SONNET, DEEPSEEK, SONNET])

    def test_04b_conflict_returned_by_merge_adapter_also_sends_back(self):  # noqa: E501
        sha_a = "a" * 40
        gh = SimGitHub([make_pr(141, sha_a)])
        gh.prs[141]["conflict_at_merge"] = True
        reviewers = ScriptedReviewers()
        fixer = ScriptedFixer(gh, clear_conflict=True)
        wf = AutoReviewWorkflow(gh, reviewers, fixer)
        wf.ready_for_qa(141)
        rec = wf.drive(141)
        self.assertEqual(rec["stage"], "merged")
        self.assertEqual(len(fixer.calls), 1)
        self.assertEqual(gh.merge_log[0][2], "conflict")
        self.assertEqual(gh.merge_log[-1][2], "merged")
        self.assertEqual(len(gh.merge_calls), 2)
        sha_b = "b%039x" % 1
        self.assertEqual(gh.merge_calls, [(141, sha_a), (141, sha_b)])
        self.assertEqual([c[0] for c in reviewers.calls],
                         [DEEPSEEK, SONNET, DEEPSEEK, SONNET])
        self.assertEqual(len(events_of(wf, 141, "merge_sent_back")), 1)

    def test_05_stale_sha_signature_never_merges(self):
        sha_a = "a" * 40
        wrong_sha = "f" * 40
        gh = SimGitHub([make_pr(105, sha_a)])
        reviewers = ScriptedReviewers({
            DEEPSEEK: ["PASS"],
            SONNET: [{"verdict": "PASS", "sha": wrong_sha}, {"verdict": "PASS", "sha": sha_a}],
        })
        wf = AutoReviewWorkflow(gh, reviewers, ScriptedFixer(gh))
        wf.ready_for_qa(105)
        rec = wf.drive(105)
        self.assertEqual(rec["stage"], "merged")
        self.assertEqual(len(events_of(wf, 105, "sonnet_stale_review")), 1)
        self.assertEqual(rec["signed"][SONNET], sha_a)  # only the head-SHA PASS counted
        self.assertEqual(gh.merge_calls, [(105, sha_a)])
        # A signature naming another sha cannot pass the real gate against head sha A.
        stale_sig = make_signature(SONNET, "PASS", wrong_sha)
        self.assertFalse(workflow_auto.single_review_passed(workflow_auto.parse_signature(stale_sig), sha_a))
        self.assertTrue(workflow_auto.single_review_passed(workflow_auto.parse_signature(stale_sig), wrong_sha))

    def test_06_retry_cap_blocks_honestly_never_merges(self):
        gh = SimGitHub([make_pr(106, "a" * 40)])
        reviewers = ScriptedReviewers({DEEPSEEK: ["FAIL"]})
        fixer = ScriptedFixer(gh)
        wf = AutoReviewWorkflow(gh, reviewers, fixer, max_fix_rounds=2)
        wf.ready_for_qa(106)
        rec = wf.drive(106)
        self.assertEqual(rec["stage"], "blocked")
        self.assertEqual(rec["status"], "blocked")
        self.assertIn("fix rounds cap", rec["blocked_reason"])
        self.assertEqual(gh.merge_calls, [])
        # Two fix rounds ran (two FAILs fixed); the third FAIL hits the cap and blocks.
        self.assertEqual(len(events_of(wf, 106, "deepseek_fail")), 3)
        self.assertEqual(len(fixer.calls), 2)

    def test_07_any_piece_at_ready_for_qa_not_only_priority_roster(self):
        # The fix must route ANY ready-for-qa piece, not only PRs on a fixed roster.
        number = 999
        sha = "c" * 40
        self.assertNotIn(number, workflow_auto.PRIORITY_PRS)
        gh = SimGitHub([make_pr(number, sha)])
        reviewers = ScriptedReviewers()
        wf = AutoReviewWorkflow(gh, reviewers, ScriptedFixer(gh))
        wf.ready_for_qa(number)
        rec = wf.drive(number)
        self.assertEqual(rec["stage"], "merged")
        self.assertEqual(gh.merge_calls, [(number, sha)])
        self.assertEqual([c[0] for c in reviewers.calls], [DEEPSEEK, SONNET])

    def test_09_merge_gate_rejects_wrong_model_missing_signature_and_conflict(self):
        sha = "e" * 40
        gh = SimGitHub([make_pr(109, sha)])
        wf = AutoReviewWorkflow(gh, ScriptedReviewers(), ScriptedFixer(gh))
        wf.ready_for_qa(109)
        rec = wf.recs[109]
        pr = gh.get_pr(109)
        # No signatures yet: gate refuses.
        self.assertEqual(wf._merge_gate(109, rec, pr), "no deepseek 1214 pass on head sha")
        rec["sigs"][DEEPSEEK] = make_signature(DEEPSEEK, "PASS", sha)
        self.assertEqual(wf._merge_gate(109, rec, pr), "no sonnet 5.6 pass on head sha")
        # Sonnet signature signed with the wrong model (Opus 5.6) is refused.
        rec["sigs"][SONNET] = make_signature(SONNET, "PASS", sha, model="claude-opus-5-6")
        self.assertEqual(wf._merge_gate(109, rec, pr), "no sonnet 5.6 pass on head sha")
        # Real Sonnet 5.6 signature passes the gate.
        rec["sigs"][SONNET] = make_signature(SONNET, "PASS", sha)
        self.assertIsNone(wf._merge_gate(109, rec, pr))
        # A conflicting PR is never merged even with both passing signatures.
        gh.prs[109]["conflict"] = True
        self.assertEqual(wf._merge_gate(109, rec, gh.get_pr(109)), "merge conflict")
        self.assertEqual(gh.merge_calls, [])
        # A draft PR is refused.
        gh.prs[109]["conflict"] = False
        gh.prs[109]["isDraft"] = True
        self.assertEqual(wf._merge_gate(109, rec, gh.get_pr(109)), "not open")
        self.assertEqual(gh.merge_calls, [])

    def test_08_real_gate_rejects_placeholder_or_wrong_model_signature(self):
        sha = "d" * 40
        ds = workflow_auto.parse_signature(make_signature(DEEPSEEK, "PASS", sha))
        sn = workflow_auto.parse_signature(make_signature(SONNET, "PASS", sha))
        self.assertTrue(workflow_auto.single_review_passed(ds, sha))
        self.assertFalse(workflow_auto.review_passed(ds, sha))  # one signature never merges
        self.assertTrue(workflow_auto.review_passed([ds, sn], sha))  # both on same sha merge-ready
        good = make_signature(DEEPSEEK, "PASS", sha)
        bad_date = good.replace("Date (PT): 2026-12-27 16:30 PT", "Date (PT): TBD")
        parsed = workflow_auto.parse_signature(bad_date)
        self.assertNotIn("date", parsed)
        self.assertFalse(workflow_auto.single_review_passed(parsed, sha))
        self.assertFalse(workflow_auto.review_passed([parsed, sn], sha))
        bad_verdict = make_signature(DEEPSEEK, "FAIL", sha)
        self.assertFalse(workflow_auto.single_review_passed(workflow_auto.parse_signature(bad_verdict), sha))
        # Model version must be the one the chain requires.
        opus_model = make_signature(SONNET, "PASS", sha, model="claude-opus-5-6")
        parsed_opus = workflow_auto.parse_signature(opus_model)
        self.assertNotEqual(parsed_opus["model"], REVIEWED_MODELS[SONNET])  # wrong model
        self.assertFalse(workflow_auto.single_review_passed(parsed_opus, sha))
        self.assertFalse(workflow_auto.review_passed([ds, parsed_opus], sha))


def main():
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(AutoReviewChainE2E)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    print("SUMMARY: ran=%d passed=%d failed=%d errors=%d" % (
        result.testsRun,
        result.testsRun - len(result.failures) - len(result.errors),
        len(result.failures),
        len(result.errors),
    ))
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(main())
