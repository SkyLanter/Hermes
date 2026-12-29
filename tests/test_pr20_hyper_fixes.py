"""PR #20 review-gate fix tests: hyper_active transitions, dispatch, failover, error isolation."""
import socket
import sys
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError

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


class ConnectError(Exception):
    pass


class ClientConnectorError(Exception):
    pass


class ReadError(Exception):
    pass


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
        # A worker whose start fails is skipped for the rest of that cycle.
        self.assertEqual(h.dispatch_open(q, [{"host": "nuc2"}], lambda x: 2, start, now=100), [])
        self.assertEqual([i["id"] for i in q], ["B", "A"])
        self.assertEqual((q[1]["retries"], q[1]["retry_at"], q[1]["retry_hosts"]),
                         (1, 160, {"nuc2": 160}))
        # Next cycle: nuc2 takes B and skips A while its cooldown for nuc2 runs.
        self.assertEqual(h.dispatch_open(q, [{"host": "nuc2"}], lambda x: 2, lambda h_, i: None, now=130),
                         [("nuc2", "B")])
        self.assertEqual([i["id"] for i in q], ["A"])
        ok = []
        self.assertEqual(h.dispatch_open(q, [{"host": "nuc2"}], lambda x: 1, lambda h_, i: ok.append(i["id"]),
                                         now=160), [("nuc2", "A")])
        self.assertEqual(ok, ["A"])

    def test_dispatch_broken_worker_does_not_starve_healthy(self):
        q = [{"id": "A"}, {"id": "B"}, {"id": "C"}]
        attempts = []
        def start(host, item):
            attempts.append((host, item["id"]))
            if host == "nuc2":
                raise RuntimeError("spawn failed")
        out = h.dispatch_open(q, [{"host": "nuc2"}, {"host": "nuc3"}], lambda x: 1, start, now=100)
        # nuc2 fails once and is dropped for the cycle; nuc3 takes the next item at once.
        self.assertEqual(out, [("nuc3", "B")])
        self.assertEqual(attempts, [("nuc2", "A"), ("nuc3", "B")])
        self.assertEqual([i["id"] for i in q], ["C", "A"])
        self.assertEqual(q[1]["retry_hosts"], {"nuc2": 160})
        # Next cycle: nuc3 still gets A (its cooldown is only for nuc2).
        self.assertEqual(h.dispatch_open(q, [{"host": "nuc2"}, {"host": "nuc3"}],
                                         lambda x: 1, lambda host, i: (_ for _ in ()).throw(RuntimeError("x"))
                                         if host == "nuc2" else None, now=130), [("nuc3", "A")])

    def test_route_providers(self):
        pv = [{"name": "slow", "latency_ms": 900}, {"name": "fast", "latency_ms": 100},
              {"name": "limited", "latency_ms": 1, "limited": True},
              {"name": "down", "latency_ms": 2, "down": True},
              {"name": "null_lat", "latency_ms": None}]
        # Explicit None latency is a bad reading and is skipped; a provider with no latency key is eligible last.
        self.assertEqual(h.order_providers(pv, {}, 10), ["fast", "slow"])
        self.assertEqual(h.order_providers(pv + [{"name": "nolat"}], {}, 10), ["fast", "slow", "nolat"])
        st, tries = {}, []
        def call(n):
            tries.append(n)
            if n == "fast":
                raise R429("429")
            return "ok"
        self.assertEqual(h.route_call(pv, st, 10, call), ("slow", "ok"))
        self.assertEqual(tries, ["fast", "slow"])
        self.assertEqual(h.order_providers(pv, st, 20), ["slow"])
        errs = {"a": R500("x"), "b": ReadTimeout("t")}
        e = RespError("x")
        e.response = Resp()
        errs["c"] = e
        self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}, {"name": "c"}], {}, 10,
                                      lambda n: (_ for _ in ()).throw(errs[n])), (None, None))
        with self.assertRaises(R400):
            h.route_call(pv, {}, 10, lambda n: (_ for _ in ()).throw(R400("bad")))

    def test_tick_reports_all_provider_outage(self):
        msgs = []
        r = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None,
                         [{"name": "fast"}, {"name": "slow"}], {},
                         lambda n: (_ for _ in ()).throw(R500("down")), lambda: "wf", msgs.append)
        self.assertEqual((r["routed"], r["route_error"], r["workflow"]), ((None, None), "R500", "wf"))
        self.assertEqual(msgs, ["ROUTE ERROR R500"])

    def test_tick_no_provider_available(self):
        msgs = []
        r = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None,
                         [{"name": "fast", "limited": True}, {"name": "down", "down": True}], {},
                         lambda n: "ok", lambda: "wf", msgs.append)
        self.assertEqual((r["routed"], r["route_error"], r["workflow"]),
                         ((None, None), "NoHealthyProvider", "wf"))
        self.assertEqual(msgs, ["ROUTE ERROR NoHealthyProvider"])
        msgs2 = []
        r2 = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None,
                          [], {}, lambda n: "ok", lambda: "wf", msgs2.append)
        self.assertEqual(r2["routed"], (None, None))
        self.assertEqual(r2["route_error"], "NoHealthyProvider")
        self.assertEqual(msgs2, ["ROUTE ERROR NoHealthyProvider"])
        # Without call, nothing routes and routed stays None.
        r3 = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None,
                          [], {}, None, lambda: "wf", msgs2.append)
        self.assertEqual((r3["routed"], r3["route_error"]), (None, None))

    def test_tick_reports_no_healthy_provider_during_cooldown(self):
        msgs = []
        provs = [{"name": "fast", "latency_ms": 1}, {"name": "slow", "latency_ms": 2}]
        st = {}
        call = lambda n: (_ for _ in ()).throw(R500("down"))
        r1 = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None, provs, st, call,
                          lambda: "wf", msgs.append)
        r2 = h.hyper_tick({}, {}, 11, [], [], lambda x: 0, lambda h_, i: None, provs, st, call,
                          lambda: "wf", msgs.append)
        self.assertEqual(r1["route_error"], "R500")
        self.assertEqual((r2["routed"], r2["route_error"], r2["provider_order"], r2["workflow"]),
                         ((None, None), "NoHealthyProvider", [], "wf"))
        self.assertEqual(msgs, ["ROUTE ERROR R500", "ROUTE ERROR NoHealthyProvider"])

    def test_route_fails_over_on_client_connection_errors(self):
        st = {}
        self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], st, 10,
                                      lambda n: (_ for _ in ()).throw(ConnectError("refused"))
                                      if n == "a" else "ok"), ("b", "ok"))
        self.assertEqual(st["cooldown"], {"a": 70})
        st2 = {}
        self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], st2, 10,
                                      lambda n: (_ for _ in ()).throw(ConnectError("refused"))),
                         (None, None))
        self.assertEqual(st2["last_error"], "ConnectError")
        # urllib, aiohttp and httpx connection classes fail over too.
        for exc in (URLError(ConnectionRefusedError()), URLError(socket.timeout()),
                    ClientConnectorError("refused"), ReadError("reset")):
            self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], {}, 10,
                                          lambda n, e=exc: (_ for _ in ()).throw(e)
                                          if n == "a" else "ok"), ("b", "ok"), type(exc).__name__)
        # An HTTP status error that is not 429/5xx is raised, not failed over.
        http404 = HTTPError("http://example/x", 404, "not found", {}, None)
        with self.assertRaises(HTTPError):
            h.route_call([{"name": "a"}], {}, 10, lambda n: (_ for _ in ()).throw(http404))

    def test_route_fails_over_on_inherited_connection_errors(self):
        # aiohttp-style hierarchy: leaf names are ServerDisconnectedError / ClientOSError,
        # the connection marker is on a parent class.
        class ClientError(Exception):
            pass

        class ClientConnectionError(ClientError):
            pass

        class ClientOSError(ClientConnectionError, OSError):
            pass

        class ServerConnectionError(ClientConnectionError):
            pass

        class ServerDisconnectedError(ServerConnectionError):
            pass

        # httpx-style hierarchy: WriteError -> NetworkError -> TransportError.
        class TransportError(Exception):
            pass

        class NetworkError(TransportError):
            pass

        class WriteError(NetworkError):
            pass

        class ReadTimeout(TransportError):
            pass

        for exc in (ServerDisconnectedError("closed"), ClientOSError(104, "reset"),
                    WriteError("broken pipe"), ReadTimeout("slow")):
            st = {}
            self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], st, 10,
                                          lambda n, e=exc: (_ for _ in ()).throw(e)
                                          if n == "a" else "ok"), ("b", "ok"), type(exc).__name__)
            self.assertEqual(st["cooldown"], {"a": 70}, type(exc).__name__)

    def test_route_fails_over_on_non_http_code_timeouts(self):
        # Timeout/connection errors that carry a non-HTTP integer .code (for example -1 or a
        # socket error number) still fail over instead of being raised.
        class CodedTimeout(TimeoutError):
            code = -1

        class CodedConnection(ConnectionError):
            code = 10054

        for exc in (CodedTimeout("timed out"), CodedConnection("reset by peer")):
            st = {}
            self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], st, 10,
                                          lambda n, e=exc: (_ for _ in ()).throw(e)
                                          if n == "a" else "ok"), ("b", "ok"), type(exc).__name__)
            self.assertEqual(st["cooldown"], {"a": 70}, type(exc).__name__)
        # A real HTTP status on .code is still honoured: 404 raises, 503 fails over.
        class Coded404(Exception):
            code = 404

        class Coded503(Exception):
            code = 503

        with self.assertRaises(Coded404):
            h.route_call([{"name": "a"}], {}, 10, lambda n: (_ for _ in ()).throw(Coded404("missing")))
        self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], {}, 10,
                                      lambda n: (_ for _ in ()).throw(Coded503("down"))
                                      if n == "a" else "ok"), ("b", "ok"))

    def test_dispatch_skips_cooling_item_without_moving_it(self):
        q = [{"id": "A", "retry_at": 200, "retry_hosts": {"nuc2": 200}},
             {"id": "B"}, {"id": "C"}, {"id": "D"}]
        out = h.dispatch_open(q, [{"host": "nuc2"}, {"host": "nuc3"}], lambda x: 1,
                              lambda host, i: None, now=100)
        self.assertEqual(out, [("nuc2", "B"), ("nuc3", "A")])
        self.assertEqual([i["id"] for i in q], ["C", "D"])

    def test_tick_isolates_dispatch_error(self):
        msgs = []
        # workers=5 makes dispatch_open raise TypeError while iterating the worker list.
        r = h.hyper_tick({}, {}, 10, [{"id": "Q"}], 5, lambda x: 1, lambda h_, i: None,
                         [{"name": "fast"}], {}, lambda n: "ok", lambda: "wf", msgs.append)
        self.assertEqual(r["dispatch_error"], "TypeError")
        self.assertEqual(r["routed"], ("fast", "ok"))
        self.assertEqual(r["workflow"], "wf")
        self.assertEqual(msgs, ["DISPATCH ERROR TypeError"])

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
                         [], {}, None, None, msgs.append, prs=[None], plans=[None], sigs={},
                         wf_ops=Ops(), wf_state={})
        self.assertEqual((r["wake"], r["wake_error"], r["workflow"]),
                         ([], "ValueError", {"reviewed": [], "merged": [], "relaunched": []}))
        self.assertIn("WAKE ERROR ValueError", msgs)


    def test_callable_workflow_none_does_not_fall_through(self):
        # A callable workflow always wins, even when it returns None: no auto review/merge behind it.
        r = h.hyper_tick({}, {}, 10, [], [{"host": "nuc2"}], lambda x: 1, lambda h_, i: None,
                         [], {}, None, lambda: None, lambda m: None, prs=[None], plans=[None], sigs={},
                         wf_ops=Ops(), wf_state={})
        self.assertIsNone(r["workflow"])

    def test_route_status_validation_and_fallback(self):
        # A ConnectionError subclass carrying status_code=0 must still fail over via its class.
        class ZeroStatusConnection(ConnectionError):
            status_code = 0

        class NegCodeTimeout(TimeoutError):
            status_code = -1
            code = -1

        for exc in (ZeroStatusConnection("reset"), NegCodeTimeout("slow")):
            st = {}
            self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], st, 10,
                                          lambda n, e=exc: (_ for _ in ()).throw(e)
                                          if n == "a" else "ok"), ("b", "ok"), type(exc).__name__)
            self.assertEqual(st["cooldown"], {"a": 70})
        # An out-of-range .status must not hide a real 429 on response.status_code.
        class BadStatusGoodResp(Exception):
            status = 0
            class Response:
                status_code = 429
            response = Response()

        st = {}
        self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], st, 10,
                                      lambda n: (_ for _ in ()).throw(BadStatusGoodResp())
                                      if n == "a" else "ok"), ("b", "ok"))
        self.assertEqual(st["cooldown"], {"a": 70})
        # A real HTTP status on .status is still authoritative: 404 raises, 503 fails over.
        class S404(Exception):
            status = 404

        class S503(Exception):
            status = 503

        with self.assertRaises(S404):
            h.route_call([{"name": "a"}], {}, 10, lambda n: (_ for _ in ()).throw(S404("missing")))
        self.assertEqual(h.route_call([{"name": "a"}, {"name": "b"}], {}, 10,
                                      lambda n: (_ for _ in ()).throw(S503("down"))
                                      if n == "a" else "ok"), ("b", "ok"))

    def test_order_providers_bad_latency_excluded(self):
        pv = [{"name": "good", "latency_ms": 50},
              {"name": "zero", "latency_ms": 0},
              {"name": "neg", "latency_ms": -5},
              {"name": "nan", "latency_ms": float("nan")},
              {"name": "inf", "latency_ms": float("inf")},
              {"name": "text", "latency_ms": "fast"},
              {"name": "none", "latency_ms": None},
              {"name": "missing"}]
        self.assertEqual(h.order_providers(pv, {}, 10), ["zero", "good", "missing"])

    def test_tick_forwards_report_to_workflow_run_tick(self):
        seen = {}

        class FakeOps:
            pass

        orig = h.wf.run_tick

        def fake_run_tick(prs, plans, sigs, st, ops, checks_for=None, now=None, report=None):
            seen["report"] = report
            seen["now"] = now
            return {"reviewed": [], "merged": [], "relaunched": []}

        msgs = []
        def report(msg):
            msgs.append(msg)
        h.wf.run_tick = fake_run_tick
        try:
            r = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None, [], {}, None,
                             prs=[], plans=[], sigs={}, wf_ops=FakeOps(), report=report)
        finally:
            h.wf.run_tick = orig
        self.assertIs(seen.get("report"), report)
        self.assertEqual(r["workflow"], {"reviewed": [], "merged": [], "relaunched": []})

    def test_tick_reports_workflow_step_errors(self):
        # Malformed workflow state makes run_tick's review step raise; hyper_tick must pass the
        # report callback through so the failure is reported instead of silently swallowed.
        msgs = []
        r = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None, [], {}, None,
                         prs=[{"number": 12, "state": "OPEN", "isDraft": False, "headRefOid": SHA,
                               "baseRefName": "main", "files": ["a.py"], "boss_ok": True,
                               "boss_ok_sha": SHA}],
                         plans=[], sigs={}, wf_ops=Ops(), wf_state={"reviews": 5}, report=msgs.append)
        self.assertTrue(any(m.startswith("WORKFLOW review ERROR ") for m in msgs), msgs)
        self.assertEqual(r["workflow"], {"reviewed": [], "merged": [], "relaunched": []})
        # A failing merge step is reported too: a bad state map makes auto_merge raise.
        msgs2 = []
        r2 = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None, [], {}, None,
                          prs=[{"number": 12}], plans=[], sigs={}, wf_ops=Ops(), wf_state={"merges": 5},
                          report=msgs2.append)
        self.assertIn("WORKFLOW merge ERROR AttributeError", msgs2)
        self.assertEqual(r2["workflow"], {"reviewed": [], "merged": [], "relaunched": []})
        # A failing relaunch step is reported too: a bad relaunch map makes relaunch_blocked raise.
        msgs3 = []
        r3 = h.hyper_tick({}, {}, 10, [], [], lambda x: 0, lambda h_, i: None, [], {}, None,
                          prs=[], plans=[{"work_id": "W-1", "state": "blocked", "note": "worker timed out",
                                          "host": "nuc2"}], sigs={}, wf_ops=Ops(),
                          wf_state={"relaunches": 5}, report=msgs3.append)
        self.assertIn("WORKFLOW relaunch ERROR AttributeError", msgs3)
        self.assertEqual(r3["workflow"], {"reviewed": [], "merged": [], "relaunched": []})


if __name__ == "__main__":
    unittest.main()
