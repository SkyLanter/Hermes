"""PR #20 combined tests (four behaviors + lint)."""
import ast
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import hyper_active as h
import workflow_auto as w

SHA, NEW = "a" * 40, "b" * 40
DS_SIG = ("Reviewer: deepseek-1214\nModel: deepseek-v4.1-flash-1214\nCommit reviewed: {sha}\n"
          "Date (PT): 2026-12-26 03:00 PT\nVerdict: PASS\nSigned-off: deepseek-1214")
SN_SIG = ("Reviewer: sonnet-5.6\nModel: claude-sonnet-5-6\nCommit reviewed: {sha}\n"
          "Date (PT): 2026-12-26 03:00 PT\nVerdict: PASS\nSigned-off: sonnet-5.6")


def pr(n=12, sha=SHA, **k):
    d = {"number": n, "state": "OPEN", "isDraft": False, "headRefOid": sha,
         "baseRefName": "main", "files": ["orchestrator/x.py"], "boss_ok": True, "boss_ok_sha": sha,
         "mergeable": True, "mergeStateStatus": "CLEAN"}
    d.update(k)
    d.setdefault("boss_ok", True)
    d.setdefault("boss_ok_sha", d["headRefOid"])
    return d


def sig(sha=SHA):
    """Both required review signatures (DeepSeek 1214 + Sonnet 5.6) on this head sha."""
    return [w.parse_signature(DS_SIG.format(sha=sha)), w.parse_signature(SN_SIG.format(sha=sha))]


def plan(wid="W-1", **k):
    d = {"work_id": wid, "state": "blocked", "note": "worker timed out"}
    d.update(k)
    return d


class Ops:
    def __init__(self, m=True, r=True):
        self.calls, self.m, self.r = [], m, r

    def review(self, n, s):
        self.calls.append(("review", n, s))

    def merge(self, n, s):
        self.calls.append(("merge", n, s))
        if not self.m:
            raise RuntimeError("boom")

    def get_pr(self, n):
        return {"state": "MERGED" if self.m else "OPEN", "merged": self.m}

    def relaunch(self, wid, p):
        self.calls.append(("relaunch", wid))

    def get_plan(self, wid):
        return {"state": "running" if self.r else "blocked"}


class R429(Exception):
    status_code = 429


class R500(Exception):
    status_code = 500


GO = lambda n, s: [{"conclusion": "SUCCESS"}]
AR, AM, AB, RT = w.auto_review, w.auto_merge, w.relaunch_blocked, w.run_tick
HW, DO, OP, RC, HT = h.hyper_wake, h.dispatch_open, h.order_providers, h.route_call, h.hyper_tick


class WFTests(unittest.TestCase):
    def test_signature(self):
        A, F = self.assertTrue, self.assertFalse
        A(w.review_passed(sig(), SHA))
        F(w.review_passed(sig(), NEW))
        # One signature never merges; the pair on the same head sha does.
        F(w.review_passed(w.parse_signature(DS_SIG.format(sha=SHA)), SHA))
        F(w.review_passed(w.parse_signature(SN_SIG.format(sha=SHA)), SHA))
        F(w.review_passed(w.parse_signature(DS_SIG.format(sha=NEW) + "\n" + SN_SIG.format(sha=NEW)), SHA))
        F(w.review_passed([w.parse_signature(DS_SIG.format(sha=SHA).replace("deepseek-v4.1-flash-1214", "TODO")),
                           sig()[1]], SHA))
        F(w.review_passed([dict(sig()[0], verdict="FAIL"), sig()[1]], SHA))
        F(w.review_passed([dict(sig()[0], reviewer="<name>"), sig()[1]], SHA))
        F(w.review_passed([dict(sig()[0], model="Opus 5.6"), sig()[1]], SHA))
        F(w.review_passed([dict(sig()[0], date="n/a"), sig()[1]], SHA))
        F(w.review_passed([dict(sig()[0], commit=""), sig()[1]], SHA))
        alt = DS_SIG.format(sha=SHA).replace("Signed-off:", "Signed-off-by:").replace("Date (PT):", "Time (PT):")
        A(w.review_passed([w.parse_signature(alt), sig()[1]], SHA))
        alt2 = DS_SIG.format(sha=SHA).replace("Signed-off:", "Signed off by:")
        A(w.review_passed([w.parse_signature(alt2), sig()[1]], SHA))

    def test_auto_review(self):
        o, st = Ops(), {}
        A = self.assertEqual
        A(AR([pr(12), pr(13, isDraft=True), pr(14, state="CLOSED"), pr(16)], st, o.review, now=100), [12])
        A(AR([pr(12)], st, o.review, now=200), [])
        A(AR([pr(12, sha=NEW)], st, o.review, now=200), [12])
        A(o.calls, [("review", 12, SHA), ("review", 12, NEW)])
        # A review stuck in running is retried after the running timeout, capped at max attempts.
        o2, st_r = Ops(), {}
        T = w.REVIEW_RUNNING_TIMEOUT_S + 1
        A(AR([pr(20)], st_r, o2.review, now=100), [20])
        A(AR([pr(20)], st_r, o2.review, now=200), [])
        A(AR([pr(20)], st_r, o2.review, now=100 + T), [20])
        A(AR([pr(20)], st_r, o2.review, now=100 + 2 * T), [20])
        A(AR([pr(20)], st_r, o2.review, now=999999), [])
        A(len(o2.calls), 3)
        st2 = {}
        A(AR([pr(12)], st2, lambda n, s: 1 / 0, now=100), [])
        A(AR([pr(12)], st2, lambda n, s: None, now=200), [])
        A(AR([pr(12)], st2, lambda n, s: None, now=100 + w.REVIEW_RETRY_COOLDOWN_S + 1), [12])
        st4 = {}
        for now in (100, 100 + w.REVIEW_RETRY_COOLDOWN_S + 1, 100 + 2 * (w.REVIEW_RETRY_COOLDOWN_S + 1)):
            A(AR([pr(12)], st4, lambda n, s: 1 / 0, now=now), [])
        A(AR([pr(12)], st4, lambda n, s: None, now=9999), [])
        A(st4["reviews"]["12"]["attempts"], w.REVIEW_MAX_ATTEMPTS)

    def test_merge(self):
        o, st = Ops(), {}
        A = self.assertEqual
        BAD = lambda n, x: [{"conclusion": "FAILURE"}]
        A(AM([pr(12)], {"12": sig()}, st, o, GO, now=100), [12])
        for p, s, g in [(pr(12, sha=NEW), sig(), GO), (pr(12), sig(), BAD), (pr(12), {}, GO),
                        (pr(99), sig(), GO), (pr(12, isDraft=True), sig(), GO),
                        (pr(12, mergeable="CONFLICTING"), sig(), GO),
                        (pr(12, mergeStateStatus="DIRTY"), sig(), GO),
                        (pr(12, mergeable=None), sig(), GO)]:
            o2 = Ops()
            A(AM([p], {"99" if p["number"] == 99 else "12": s}, {}, o2, g, now=100), [])
            A(o2.calls, [])
        # No checks data, or a checks fetch that raises, means no merge (safe default).
        o3 = Ops()
        A(AM([pr(12)], {"12": sig()}, {}, o3, None, now=100), [])
        A(o3.calls, [])
        o4 = Ops()

        def boom_checks(n, s):
            raise RuntimeError("gh api down")

        A(AM([pr(12)], {"12": sig()}, {}, o4, boom_checks, now=100), [])
        A(o4.calls, [])
        # Boss's approval gate: two valid signatures without boss_ok never merge.
        o5 = Ops()
        A(AM([pr(12, boss_ok=False, boss_ok_sha="")], {"12": sig()}, {}, o5, GO, now=100), [])
        A(o5.calls, [])
        # boss_ok naming another sha never authorizes a merge of this head.
        o5c = Ops()
        A(AM([pr(12, boss_ok=True, boss_ok_sha="b" * 40)], {"12": sig()}, {}, o5c, GO, now=100), [])
        A(o5c.calls, [])
        o5b = Ops()
        A(AM([pr(12, boss_ok=True, boss_ok_sha=SHA)], {"12": sig()}, {}, o5b, GO, now=100), [12])
        A(o5b.calls, [("merge", 12, SHA)])
        A(w.PRIORITY_MERGE_SET, (12, 13, 20, 24, 25, 26, 27, 28, 47))
        b, st2 = Ops(m=False), {}
        A(AM([pr(12)], {"12": sig()}, st2, b, GO, now=100), [])
        A(st2["merges"]["12"]["status"], "error")
        A(AM([pr(12)], {"12": sig()}, st2, Ops(), GO, now=200), [])
        A(AM([pr(12)], {"12": sig()}, st2, Ops(), GO, now=100 + w.MERGE_RETRY_COOLDOWN_S), [12])
        # A recorded merge for the same head is never repeated, even if the snapshot lags.
        A(AM([pr(12)], {"12": sig()}, st2, Ops(), GO, now=5000), [])
        # Persistent merge failures stop after MERGE_MAX_ATTEMPTS.
        st6, badm = {}, Ops(m=False)
        for i in range(w.MERGE_MAX_ATTEMPTS):
            A(AM([pr(12)], {"12": sig()}, st6, badm, GO, now=100 + i * (w.MERGE_RETRY_COOLDOWN_S + 1)), [])
        A(st6["merges"]["12"]["attempts"], w.MERGE_MAX_ATTEMPTS)
        A(AM([pr(12)], {"12": sig()}, st6, Ops(), GO, now=99999), [])

    def test_relaunch(self):
        o, st = Ops(), {}
        A = self.assertEqual
        A(AB([plan()], st, o.relaunch, o.get_plan, now=100), ["W-1"])
        A(AB([plan()], st, o.relaunch, o.get_plan, now=100 + w.RELAUNCH_COOLDOWN_S), ["W-1"])
        A(AB([plan()], st, o.relaunch, o.get_plan, now=5000), [])
        for p in [plan(note="review could not run"), plan(note="review failed"), plan(note="build error"),
                  plan(reviewer={"status": "exhausted"}, note="worker failed"),
                  plan(note="plan was dropped"), plan(note="mystery"), plan(state="running")]:
            o2 = Ops()
            A(AB([p], {}, o2.relaunch, o2.get_plan, now=100), [])
            A(o2.calls, [])
        # Failed confirmations count toward the limit; no endless retry every cooldown.
        bad = Ops(r=False)
        st3 = {}
        A(AB([plan()], st3, bad.relaunch, bad.get_plan, now=100), [])
        A(st3["relaunches"]["W-1"]["last_error"], "RuntimeError")
        A(AB([plan()], st3, bad.relaunch, bad.get_plan, now=100 + w.RELAUNCH_COOLDOWN_S), [])
        A(AB([plan()], st3, bad.relaunch, bad.get_plan, now=100 + 2 * w.RELAUNCH_COOLDOWN_S), [])
        A(st3["relaunches"]["W-1"]["count"], 2)
        # A malformed reviewer field never escapes the tick.
        o4, st5 = Ops(), {}
        A(AB([plan(reviewer="broken")], st5, o4.relaunch, o4.get_plan, now=100), ["W-1"])
        # Restricted hosts are never relaunched.
        for p in (plan(host="NUC 1"), plan(device="scar"), plan(target="acer")):
            o5 = Ops()
            A(AB([p], {}, o5.relaunch, o5.get_plan, now=100), [])
            A(o5.calls, [])
        A(AB([None, "junk"], {}, o4.relaunch, o4.get_plan, now=100), [])

    def test_run_tick(self):
        o, st = Ops(), {}
        r = RT([pr(20)], [plan()], {"20": sig()}, st, o, GO, now=100)
        # PR 20 already carries a PASS signature for this head, so no review is requested again.
        self.assertEqual(r, {"reviewed": [], "merged": [20], "relaunched": ["W-1"]})

    def test_hyper_tick_passes_report_to_workflow(self):
        msgs = []
        r = HT({"jobs": 1}, {"sig": {"jobs": h._sig(1)}, "workflow": {"reviews": 5}}, 10, [], [],
               lambda x: 0, lambda h_, i: None, [], {}, None, prs=[pr(12)], plans=[],
               sigs={}, wf_ops=Ops(), wf_state={"reviews": 5}, report=msgs.append)
        self.assertEqual(r["workflow"], {"reviewed": [], "merged": [], "relaunched": []})
        self.assertTrue(any(m.startswith("WORKFLOW review ERROR ") for m in msgs), msgs)

    def test_lint(self):
        root = Path(__file__).resolve().parents[1]
        for rel in ("orchestrator/workflow_auto.py", "orchestrator/hyper_active.py", "tests/test_pr20_hyper.py"):
            ast.parse((root / rel).read_text(encoding="utf-8"))


class HyperTests(unittest.TestCase):
    def test_wake(self):
        st, msgs = {}, []
        A = self.assertEqual
        A(HW({"jobs": 1}, st, 1000, msgs.append), [])
        A(HW({"jobs": 1}, st, 1060, msgs.append), [])
        A(HW({"jobs": 2}, st, 1120, msgs.append), ["jobs"])
        A(HW({"jobs": 1}, st, 1240, msgs.append), ["jobs"])
        # A repeat transition is a real change and is reported again at once (no 24h silence).
        A(HW({"jobs": 2}, st, 1300, msgs.append), ["jobs"])
        A(HW({"jobs": 2, "note": "x"}, st, 1301, msgs.append), ["note"])
        A(HW({"jobs": 2}, st, 1302, msgs.append), ["note"])
        A(HW({"jobs": 1}, st, 50000, msgs.append), ["jobs"])
        A(msgs, ["CHANGE jobs", "CHANGE jobs", "CHANGE jobs", "CHANGE note",
                 "GONE note", "CHANGE jobs"])

    def test_wake_ignores_volatile_keys(self):
        st = {}
        self.assertEqual(HW({"jobs": 1, "ts": 10}, st, 1000), [])
        self.assertEqual(HW({"jobs": 1, "ts": 99, "updated": "x"}, st, 1060), [])

    def test_wake_legacy_state_still_reports(self):
        st = {"sig": {"jobs": "x"}}
        self.assertEqual(HW({"jobs": 2}, st, 100), ["jobs"])

    def test_dispatch(self):
        A = self.assertEqual
        q = [{"id": "A", "avoid_device": "nuc2"}, {"id": "B"}, {"id": "C"}]
        A(DO(q, [{"host": "nuc2"}, {"host": "nuc3"}],
             lambda x: 1 if x["host"] == "nuc2" else 2, lambda host, i: None),
          [("nuc2", "A"), ("nuc3", "B"), ("nuc3", "C")])
        A(q, [])
        # Restricted hosts never get work, even when listed as workers with room.
        q3 = [{"id": "X"}]
        A(DO(q3, [{"host": "NUC 1"}, {"host": "main-nuc"}, {"host": "scar"}, {"host": "Acer"},
                  {"host": "nuc3"}], lambda x: 5, lambda host, i: None), [("nuc3", "X")])
        A(q3, [])
        # A room() that raises is skipped, and an item is never lost.
        q4 = [{"id": "Y"}]
        A(DO(q4, [{"host": "nuc2"}], lambda x: 1 / 0, lambda host, i: None), [])
        A(q4, [{"id": "Y"}])
        q2 = [{"id": "A"}, {"id": "B"}]
        A(DO(q2, [{"host": "nuc2"}], lambda x: 0, lambda host, i: None), [])
        A(len(q2), 2)

    def test_dispatch_start_failure_keeps_item(self):
        q = [{"id": "A"}]

        def boom(host, item):
            raise RuntimeError("spawn failed")

        self.assertEqual(DO(q, [{"host": "nuc2"}], lambda x: 1, boom), [])
        self.assertEqual(q, [{"id": "A"}])

    def test_route(self):
        A = self.assertEqual
        pv = [{"name": "slow", "latency_ms": 900}, {"name": "fast", "latency_ms": 100},
              {"name": "limited", "latency_ms": 1, "limited": True}]
        st, tries = {}, []
        A(OP(pv, st, 10), ["fast", "slow"])

        def call(n):
            tries.append(n)
            if n == "fast":
                raise R429("429")
            return "ok"

        A(RC(pv, st, 10, call), ("slow", "ok"))
        A(tries, ["fast", "slow"])
        A(OP(pv, st, 20), ["slow"])
        A(OP(pv, st, 10 + h.ROUTE_429_COOLDOWN_S), ["fast", "slow"])
        # All providers limited: nothing is called.
        A(RC(pv, st, 10 + h.ROUTE_429_COOLDOWN_S, lambda n: (_ for _ in ()).throw(R429("x")), names=["fast"]),
          (None, None))
        # Non-429 errors are raised, not swallowed.
        with self.assertRaises(R500):
            RC(pv, {}, 10, lambda n: (_ for _ in ()).throw(R500("boom")))
        # hyper_tick catches a non-429 route error, reports it, and still runs the workflow.
        msgs = []
        r = HT({"jobs": 1}, {"sig": {"jobs": h._sig(1)}}, 10, [], [], lambda x: 0, lambda h_, i: None,
               pv, {}, lambda n: (_ for _ in ()).throw(R500("boom")), lambda: "wf", msgs.append)
        self.assertEqual((r["routed"], r["route_error"], r["workflow"]), (None, "R500", "wf"))
        self.assertEqual(msgs, ["ROUTE ERROR R500"])

    def test_integration_tick(self):
        A = self.assertEqual
        o = Ops()
        r = HT({"jobs": 2}, {"sig": {"jobs": "x"}}, 100, [{"id": "A"}], [{"host": "nuc2"}], lambda x: 1,
               lambda host, i: None,
               [{"name": "fast", "latency_ms": 10}, {"name": "slow", "latency_ms": 20}], {}, lambda n: "ok",
               lambda: RT([pr(20)], [plan()], {"20": sig()}, {}, o, GO, now=100), lambda m: None)
        A(r["wake"], ["jobs"])
        A(r["started"], [("nuc2", "A")])
        A(r["provider_order"], ["fast", "slow"])
        A(r["routed"], ("fast", "ok"))
        A(r["workflow"], {"reviewed": [], "merged": [20], "relaunched": ["W-1"]})
        A(r["priority_merge_set"], (12, 13, 20, 24, 25, 26, 27, 28, 47))

    def test_integration_tick_runs_workflow_by_default(self):
        o = Ops()
        r = HT({"jobs": 2}, {"sig": {"jobs": "x"}}, 100, [{"id": "A"}], [{"host": "nuc2"}], lambda x: 1,
               lambda host, i: None, [{"name": "fast", "latency_ms": 10}], {}, lambda n: "ok",
               prs=[pr(20)], plans=[plan()], sigs={"20": sig()}, wf_ops=o, checks_for=GO)
        self.assertEqual(r["workflow"], {"reviewed": [], "merged": [20], "relaunched": ["W-1"]})

    def test_tick_survives_bad_state_and_workflow_error(self):
        msgs = []
        r = HT({"jobs": 1}, {"sig": {"jobs": h._sig(1)}, "workflow": {
                   "reviews": {"20": {"sha": SHA, "status": "running", "at": None, "attempts": "x"}}}},
               10, [], [], lambda x: 1 / 0, lambda host, i: None,
               [{"name": "fast", "latency_ms": 10}], {}, lambda n: "ok",
               prs=[None, pr(20)], plans=[None], sigs={"20": sig()}, wf_ops=Ops(),
               checks_for=None, workflow=lambda: 1 / 0, report=msgs.append)
        self.assertEqual(r["workflow"], {"error": "ZeroDivisionError"})
        self.assertEqual(r["workflow_error"], "ZeroDivisionError")
        self.assertEqual(msgs, ["WORKFLOW ERROR ZeroDivisionError"])
        self.assertEqual(r["routed"], ("fast", "ok"))
        # Malformed PR/plan entries and null timestamps do not raise with the default workflow.
        r2 = HT({"jobs": 1}, {"sig": {"jobs": h._sig(1)}, "workflow": {
                    "reviews": {"20": {"sha": SHA, "status": "running", "at": None, "attempts": "x"}}}},
                10, [], [{"host": "nuc2"}], lambda x: 0, lambda host, i: None,
                [], {}, None, prs=[None, pr(20)], plans=[None, plan(host="nuc2")], sigs={"20": sig()},
                wf_ops=Ops())
        self.assertNotIn("workflow_error", {k: r2[k] for k in ("workflow_error",) if r2[k]})
