"""Reviewer-notes round 1 fixes: PR #20 workflow/dispatch guards and PR #6 dispatcher safety."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import hyper_active as h  # noqa: E402
import workflow_auto as w  # noqa: E402

SHA = "a" * 40
SIG = ("Reviewer: r1\nModel: opus\nCommit reviewed: {sha}\nDate (PT): 2026-12-26 03:00\n"
       "Verdict: PASS\nSigned-off: r1")
SIGMAP = lambda: {"12": w.parse_signature(SIG.format(sha=SHA))}


def pr(**k):
    d = {"number": 12, "state": "OPEN", "isDraft": False, "headRefOid": SHA, "baseRefName": "main",
         "files": ["orchestrator/x.py"], "boss_ok": True, "boss_ok_sha": SHA,
         "mergeable": True, "mergeStateStatus": "CLEAN"}
    d.update(k)
    return d


class Ops:
    def __init__(self):
        self.calls = []

    def review(self, n, s):
        pass

    def merge(self, n, s):
        self.calls.append(("merge", n, s))

    def get_pr(self, n):
        return {"state": "MERGED", "mergedAt": "2026-12-26T00:00:00Z"}

    def relaunch(self, wid, p):
        self.calls.append(("relaunch", wid))

    def get_plan(self, wid):
        return {"state": "running"}


class WorkflowGuardTests(unittest.TestCase):
    def test_merge_blocked_while_review_running_or_fix_for_head(self):
        for status in ("running", "fix"):
            o = Ops()
            st = {"reviews": {"12": {"sha": SHA, "status": status, "at": 1}}}
            out = w.auto_merge([pr()], SIGMAP(), st, o, lambda n, s: [{"conclusion": "SUCCESS"}], now=100)
            self.assertEqual(out, [], status)
            self.assertEqual(o.calls, [], status)

    def test_merge_allowed_when_review_done_or_for_other_head(self):
        for rev in ({"sha": SHA, "status": "done"}, {"sha": "b" * 40, "status": "running"}):
            o = Ops()
            st = {"reviews": {"12": rev}}
            out = w.auto_merge([pr()], SIGMAP(), st, o, lambda n, s: [{"conclusion": "SUCCESS"}], now=100)
            self.assertEqual(out, [12], rev)

    def test_relaunch_none_record_does_not_raise(self):
        st = {"relaunches": {"W-1": None}}
        out = w.relaunch_blocked([{"work_id": "W-1", "state": "blocked", "note": "worker timeout"}], st,
                                 lambda wid, p: None, lambda wid: {"state": "running"}, now=100)
        self.assertEqual(out, ["W-1"])
        self.assertIsInstance(st["relaunches"]["W-1"], dict)

    def test_invalid_review_timestamp_is_retried(self):
        st = {"reviews": {"12": {"sha": SHA, "status": "running", "at": None, "attempts": 1}}}
        calls = []
        out = w.auto_review([pr()], st, lambda n, s: calls.append((n, s)), now=10000)
        self.assertEqual(calls, [(12, SHA)])
        self.assertEqual(out, [12])


class DispatchOpenTests(unittest.TestCase):
    def test_failing_item_is_deferred_and_later_item_starts(self):
        q = [{"id": "bad"}, {"id": "good"}]
        logs = []

        def start(host, item):
            if item["id"] == "bad":
                raise RuntimeError("boom")

        out = h.dispatch_open(q, [{"host": "nuc2"}], lambda w_: 2, start, log=logs.append)
        self.assertEqual([i for _, i in out], ["good"])
        self.assertEqual([i["id"] for i in q], ["bad"])
        self.assertTrue(any("DISPATCH ERROR" in l for l in logs))

    def test_non_dict_item_is_skipped_not_raising(self):
        q = ["junk", {"id": "good"}]
        started = []
        out = h.dispatch_open(q, [{"host": "nuc2"}], lambda w_: 2,
                              lambda host, item: started.append(item), log=lambda m: None)
        self.assertEqual([i["id"] for i in started], ["good"])
        self.assertEqual(q, [])


if __name__ == "__main__":
    unittest.main()
