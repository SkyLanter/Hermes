"""PR #20 live wiring tests: pr_workflow.pr_workflow_step, GhOps, blocked relaunch, wake reports."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import pr_workflow as pw

SHA, NEW = "a" * 40, "b" * 40
SIG = ("Reviewer: r1\nModel: opus\nCommit reviewed: {sha}\nDate (PT): 2026-12-26 03:00\n"
       "Verdict: PASS\nSigned-off: r1")


class Ops:
    def __init__(self, live=None):
        self.calls, self.live, self.merged = [], dict(live or {}), False

    def review(self, n, s):
        self.calls.append(("review", n, s))

    def merge(self, n, s):
        self.calls.append(("merge", n, s))
        self.merged = True

    def get_pr(self, n):
        return dict(self.live, state="MERGED", mergedAt="2026-12-26T00:00:00Z") if self.merged else self.live

    def checks(self, n, s):
        return [{"conclusion": "SUCCESS"}]

    def relaunch(self, wid, plan):
        self.calls.append(("relaunch", wid))

    def get_plan(self, wid):
        return {"state": "running"}


def setup(td, prs, boss=None, plans=None):
    root = Path(td)
    od = root / "orchestrator"
    (od / "plans").mkdir(parents=True)
    (od / "RESULTS-FOR-HERMES.md").write_text("# Results\n")
    (od / "prs.json").write_text(json.dumps({"items": prs}))
    if boss is not None:
        (od / "boss-ok.json").write_text(json.dumps(boss))
    for p in plans or []:
        (od / "plans" / f"{p['work_id']}.json").write_text(json.dumps(p))
    return root, od


def live(sha=SHA, state="OPEN"):
    return {"state": state, "headRefOid": sha, "baseRefName": "main",
            "files": ["orchestrator/x.py"], "body": SIG.format(sha=sha)}


def pr_entry(**k):
    d = {"number": 20, "state": "OPEN", "isDraft": False, "headRefOid": SHA}
    d.update(k)
    return d


class WiringTests(unittest.TestCase):
    def test_merge_once_and_wake_reports(self):
        with tempfile.TemporaryDirectory() as td:
            root, od = setup(td, [pr_entry(boss_ok=True, boss_ok_sha=SHA)], {"20": SHA},
                             [{"work_id": "W-1", "state": "running"}])
            logs, o = [], Ops(live())
            res = pw.pr_workflow_step(root, logs.append, ops=o)
            self.assertEqual(res["workflow"]["merged"], [20])
            self.assertIn(("merge", 20, SHA), o.calls)
            o2 = Ops(live())
            res2 = pw.pr_workflow_step(root, logs.append, ops=o2)
            self.assertEqual((res2["workflow"]["merged"], res2["wake"], o2.calls), ([], [], []))
            (od / "plans" / "W-1.json").write_text(json.dumps({"work_id": "W-1", "state": "done"}))
            res3 = pw.pr_workflow_step(root, logs.append, ops=o2)
            self.assertEqual(res3["wake"], ["plan.W-1"])
            self.assertTrue(any("HYPER TICK wake=['plan.W-1']" in m for m in logs))
            reports = list((od / "reports").glob("*.json"))
            self.assertEqual(len(reports), 1)
            self.assertEqual(json.loads(reports[0].read_text())["label"], "CHANGE plan.W-1")

    def test_boss_ok_only_from_file(self):
        with tempfile.TemporaryDirectory() as td:
            root, od = setup(td, [pr_entry(boss_ok=True, boss_ok_sha=SHA)])
            o = Ops(live())
            res = pw.pr_workflow_step(root, lambda m: None, ops=o)
            self.assertEqual((res["workflow"]["merged"], [c for c in o.calls if c[0] == "merge"]), ([], []))
            (od / "boss-ok.json").write_text(json.dumps({"20": NEW}))
            res = pw.pr_workflow_step(root, lambda m: None, ops=o)
            self.assertEqual(res["workflow"]["merged"], [])
            (od / "boss-ok.json").write_text(json.dumps({"20": SHA}))
            res = pw.pr_workflow_step(root, lambda m: None, ops=o)
            self.assertEqual(res["workflow"]["merged"], [20])

    def test_live_get_pr_fills_guards(self):
        with tempfile.TemporaryDirectory() as td:
            root, od = setup(td, [pr_entry()], {"20": SHA})
            o = Ops(live())
            res = pw.pr_workflow_step(root, lambda m: None, ops=o)
            self.assertEqual(res["workflow"]["merged"], [20])
            # A live PR on another base branch is never merged, even with the snapshot saying main.
            o2 = Ops(dict(live(), baseRefName="master"))
            root2, _ = setup(td + "/x", [pr_entry(baseRefName="main")], {"20": SHA})
            res2 = pw.pr_workflow_step(root2, lambda m: None, ops=o2)
            self.assertEqual(res2["workflow"]["merged"], [])

    def test_blocked_relaunch_and_restricted(self):
        with tempfile.TemporaryDirectory() as td:
            plans = [{"work_id": "W-9", "state": "blocked", "host": "nuc2", "note": "piece-a is failed; worker timed out",
                      "briefs": [{"stem": "piece-a"}]}]
            root, od = setup(td, [], None, plans)
            res = pw.pr_workflow_step(root, lambda m: None)
            self.assertEqual(res["workflow"]["relaunched"], ["W-9"])
            saved = json.loads((od / "plans" / "W-9.json").read_text())
            self.assertEqual((saved["state"], saved["briefs"][0]["stem"]), ("running", "piece-a-r1"))
        with tempfile.TemporaryDirectory() as td:
            plans = [{"work_id": "W-1", "state": "blocked", "host": "scar", "note": "worker timed out",
                      "briefs": [{"stem": "b"}]}]
            root, od = setup(td, [], None, plans)
            res = pw.pr_workflow_step(root, lambda m: None)
            self.assertEqual(res["workflow"]["relaunched"], [])
            self.assertEqual(json.loads((od / "plans" / "W-1.json").read_text())["state"], "blocked")

    def test_wake_covers_more_than_50_plans(self):
        with tempfile.TemporaryDirectory() as td:
            plans = [{"work_id": f"W-{i:03d}", "state": "running"} for i in range(60)]
            root, od = setup(td, [], None, plans)
            pw.pr_workflow_step(root, lambda m: None)
            (od / "plans" / "W-059.json").write_text(json.dumps({"work_id": "W-059", "state": "done"}))
            res = pw.pr_workflow_step(root, lambda m: None)
            self.assertEqual(res["wake"], ["plan.W-059"])

    def test_gh_ops(self):
        class R:
            def __init__(self, code, out=""):
                self.returncode, self.stdout, self.stderr = code, out, ""
        argv_log = []

        def run(argv, **kw):
            argv_log.append(argv)
            if argv[1] == "api":
                pages = [{"check_runs": [{"conclusion": "success"}] * 2}, {"check_runs": [{"conclusion": None}]}]
                return R(0, json.dumps(pages))
            if argv[1:3] == ["pr", "view"]:
                return R(0, json.dumps({"state": "MERGED", "files": [{"path": "a.py"}]}))
            if argv[1:3] == ["pr", "merge"]:
                return R(1, "")
            return R(0, "")
        with tempfile.TemporaryDirectory() as td:
            o = pw.GhOps(Path(td), lambda m: None, run=run)
            self.assertEqual(o.checks(20, SHA), [{"conclusion": "SUCCESS"}] * 2 + [{"conclusion": ""}])
            self.assertEqual(o.get_pr(20)["files"], ["a.py"])
            with self.assertRaises(RuntimeError):
                o.merge(20, SHA)
            o.review(20, SHA)
            self.assertTrue((Path(td) / "pr-reviews" / f"20-{SHA[:12]}.json").exists())
        api_call = [a for a in argv_log if a[1] == "api"][0]
        self.assertIn("--paginate", api_call)
        self.assertIn("--slurp", api_call)
        merge_argv = [a for a in argv_log if a[1:3] == ["pr", "merge"]][0]
        self.assertIn("--match-head-commit", merge_argv)
        self.assertIn("--repo", merge_argv)


if __name__ == "__main__":
    unittest.main()
