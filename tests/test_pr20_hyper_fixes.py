"""PR #20 review-gate fix tests: hyper_active transitions, dispatch, failover, error isolation."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import hyper_active as h

SHA = "a" * 40


class Ops:
    def review(self, n, s):
        pass

    def merge(self, n, s):
        pass

    def get_pr(self, n):
        return {"state": "MERGED", "merged": True}

    def relaunch(self, wid, p):
        pass

    def get_plan(self, wid):
        return {"state": "running"}


class Resp:
    status_code = 429


class RespError(Exception):
    pass


class R429(Exception):
    status_code = 429


class ReadTimeout(Exception):
    pass


class R400(Exception):
    status_code = 400


class R500(Exception):
    status_code = 500


class HyperFixTests(unittest.TestCase):
    def test_wake_reports_every_transition(self):
        st, msgs = {}, []
        A = self.assertEqual
        A(h.hyper_wake({"jobs": 1}, st, 1000, msgs.append), [])
        A(h.hyper_wake({"jobs": 1}, st, 1060, msgs.append), [])
        A(h.hyper_wake({"jobs": 2}, st, 1120, msgs.append), ["jobs"])
        A(h.hyper_wake({"jobs": 1}, st, 1240, msgs.append), ["jobs"])
        A(h.hyper_wake({"jobs": 2}, st, 1300, msgs.append), ["jobs"])
        A(h.hyper_wake({"jobs": 2, "note": "x"}, st, 1301, msgs.append), ["note"])
        A(h.hyper_wake({"jobs": 2}, st, 1302, msgs.append), ["note"])
        A(msgs, ["CHANGE jobs", "CHANGE jobs", "CHANGE jobs", "CHANGE note", "GONE note"])
        st2 = {}
        A(h.hyper_wake({"jobs": 1, "ts": 10}, st2, 1000), [])
        A(h.hyper_wake({"jobs": 1, "ts": 99}, st2, 9999), [])
        A(h.hyper_wake({"jobs": 2}, {"sig": {"jobs": "x"}}, 100), ["jobs"])

    def test_wake_failed_report_retried(self):
        st, calls = {}, []
        def flaky(msg):
            calls.append(msg)
            if len(calls) == 1:
                raise RuntimeError("sink down")
        self.assertEqual(h.hyper_wake({"jobs": 1}, st, 1000, flaky), [])
        self.assertEqual(h.hyper_wake({"jobs": 2}, st, 1060, flaky), [])
        self.assertEqual(h.hyper_wake({"jobs": 2}, st, 1120, flaky), ["jobs"])
        self.assertEqual(calls, ["CHANGE jobs", "CHANGE jobs"])

    def test_dispatch_allowlist_and_bad_item(self):
        for bad in ({"host": "NUC 1"}, {"host": "main-nuc"}, {"host": "scar"}, {"host": "Acer"},
                    {"host": "nuc1.lan"}, {"host": "scar-laptop"}, {"host": "192.168.1.5", "name": "Scar"},
                    {"host": "nuc2", "name": "retard"}, {"host": "nuc20"}, {"name": ""}, {}):
            self.assertEqual(h.dispatch_open([{"id": "X"}], [bad], lambda x: 5, lambda host, i: None), [])
        self.assertEqual(h.dispatch_open([{"id": "Z"}], [{"host": "nuc2.local"}], lambda x: 1,
                                         lambda host, i: None), [("nuc2.local", "Z")])
        q = [{"id": "A"}, {"id": "B"}]
        def start(host, item):
            if item["id"] == "A":
                raise RuntimeError("spawn failed")
        self.assertEqual(h.dispatch_open(q, [{"host": "nuc2"}], lambda x: 2, start, now=100), [("nuc2", "B")])
        self.assertEqual([i["id"] for i in q], ["A"])
        self.assertEqual((q[0]["retries"], q[0]["retry_at"]), (1, 160))
        self.assertEqual(h.dispatch_open(q, [{"host": "nuc2"}], lambda x: 1, lambda h_, i: None, now=130), [])
        ok = []
        self.assertEqual(h.dispatch_open(q, [{"host": "nuc2"}], lambda x: 1, lambda h_, i: ok.append(i["id"]),
                                         now=160), [("nuc2", "A")])
        self.assertEqual(ok, ["A"])

    def test_route_providers(self):
        pv = [{"name": "slow", "latency_ms": 900}, {"name": "fast", "latency_ms": 100},
              {"name": "limited", "latency_ms": 1, "limited": True},
              {"name": "down", "latency_ms": 2, "down": True},
              {"name": "null_lat", "latency_ms": None}]
        self.assertEqual(h.order_providers(pv, {}, 10), ["fast", "slow", "null_lat"])
        st, tries = {}, []
        def call(n):
            tries.append(n)
            if n == "fast":
                raise R429("429")
            return "ok"
        self.assertEqual(h.route_call(pv, st, 10, call), ("slow", "ok"))
        self.assertEqual(tries, ["fast", "slow"])
        self.assertEqual(h.order_providers(pv, st, 20), ["slow", "null_lat"])
        errs = {"a": R500("x"), "b": ReadTimeout("t")}
        e = RespError("x")
        e.response = Resp()
        errs["c"] = e
        self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}, {"name": "c"}], {}, 10,
                                      lambda n: (_ for _ in ()).throw(errs[n])), (None, None))
        with self.assertRaises(R400):
            h.route_call(pv, {}, 10, lambda n: (_ for _ in ()).throw(R400("bad")))

    def test_tick_isolates_route_order_error(self):
        msgs = []
        r = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None, 5, {}, None,
                         lambda: "wf", msgs.append)
        self.assertEqual((r["provider_order"], r["route_error"], r["workflow"]), ([], "TypeError", "wf"))
        self.assertEqual(msgs, ["ROUTE ERROR TypeError"])

    def test_tick_isolates_wake_error(self):
        class BadState(dict):
            def setdefault(self, k, d=None):
                raise ValueError("bad state")
        msgs = []
        r = h.hyper_tick({"jobs": 1}, BadState(), 10, [], [{"host": "nuc2"}], lambda x: 1, lambda h_, i: None,
                         [], {}, None, lambda: None, msgs.append, prs=[None], plans=[None], sigs={},
                         wf_ops=Ops(), wf_state={})
        self.assertEqual((r["wake"], r["wake_error"], r["workflow"]),
                         ([], "ValueError", {"reviewed": [], "merged": [], "relaunched": []}))
        self.assertIn("WAKE ERROR ValueError", msgs)


if __name__ == "__main__":
    unittest.main()
