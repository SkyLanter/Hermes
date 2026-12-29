"""PR #20 review-gate fix tests: safe merge guards, checks data, tick error reporting."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import workflow_auto as w
import review_chain as rc

SHA = "a" * 40
# The merge gate now needs BOTH required reviewer PASS signatures on the same head SHA.
SIGMAP = lambda: {"12": [
    rc.parse_signature(rc.make_signature("deepseek-1214", SHA, "PASS", now=0)),
    rc.parse_signature(rc.make_signature("sonnet-5.6", SHA, "PASS", now=0)),
]}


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


class MergeGuardTests(unittest.TestCase):
    def test_base_files_and_soul(self):
        for p in (pr(baseRefName="master"), pr(baseRefName=None), pr(files=["SOUL.md"]),
                  pr(files=[{"path": "x/soul.md"}]), pr(files=None), pr(files=[]),
                  pr(boss_ok_sha="c" * 40)):
            o = Ops()
            self.assertEqual(w.auto_merge([p], SIGMAP(), {}, o,
                                          lambda n, s: [{"conclusion": "SUCCESS"}], now=100), [])
            self.assertEqual(o.calls, [])

    def test_checks_case_and_non_dict(self):
        for bad in (None, lambda n, s: 1 / 0, lambda n, s: [{"conclusion": "SUCCESS"}, "junk"],
                    lambda n, s: [{"conclusion": "FAILURE"}], lambda n, s: [{"conclusion": None}],
                    lambda n, s: []):
            o = Ops()
            self.assertEqual(w.auto_merge([pr()], SIGMAP(), {}, o, bad, now=100), [])
            self.assertEqual(o.calls, [])
        for ok in (lambda n, s: [{"conclusion": "success"}], lambda n, s: [{"conclusion": "SUCCESS"}]):
            o = Ops()
            self.assertEqual(w.auto_merge([pr()], SIGMAP(), {}, o, ok, now=100), [12])
            self.assertEqual(o.calls, [("merge", 12, SHA)])

    def test_tick_reports_helper_error(self):
        msgs = []
        class Bad:
            @property
            def review(self):
                raise RuntimeError("no review route")
            def merge(self, n, s):
                raise RuntimeError("x")
            def relaunch(self, w, p):
                raise RuntimeError("x")
            def get_plan(self, wid):
                raise RuntimeError("x")
        r = w.run_tick([pr()], [], SIGMAP(), {}, Bad(), None, now=100, report=msgs.append)
        self.assertEqual(r["merged"], [])
        self.assertTrue(any(m.startswith("WORKFLOW ") for m in msgs))
        for m in msgs:
            self.assertRegex(m, r"^WORKFLOW (review|merge|relaunch) ERROR [A-Za-z]+$")

    def test_run_tick_keeps_completed_merges_when_stage_raises_later(self):
        msgs = []
        def fake_merge(prs_, sigs_, st_, gh_, checks_for_=None, now_=None, merged_out=None, **kw):
            if merged_out is not None:
                merged_out.append(12)
            raise RuntimeError("late boom")
        with mock.patch.object(w, "auto_merge", side_effect=fake_merge):
            r = w.run_tick([pr()], [], SIGMAP(), {}, Ops(), None, now=100, report=msgs.append)
        self.assertEqual(r["merged"], [12])
        self.assertEqual(r["reviewed"], [])
        self.assertEqual(msgs, ["WORKFLOW merge ERROR RuntimeError"])

    def test_auto_merge_merged_out_records_confirmed_merge(self):
        holder, o = [], Ops()
        self.assertEqual(w.auto_merge([pr()], SIGMAP(), {}, o,
                                      lambda n, s: [{"conclusion": "SUCCESS"}], now=100,
                                      merged_out=holder), [12])
        self.assertEqual(holder, [12])


if __name__ == "__main__":
    unittest.main()
