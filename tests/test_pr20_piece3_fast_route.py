#!/usr/bin/env python3
"""Tests for PR #20 piece 3: fast provider routing (orchestrator/fast_route.py).

Run: python -m unittest discover -s tests -v

Proves fastest healthy provider first, limited/down/cooling skip, model
filtering, instant 429 failover with no sleep or stall, 60s doubling backoff
capped at 600s, reset on success, and non-429 errors raised at once.
"""
import inspect
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

import fast_route as fr


class RateLimited(Exception):
    def __init__(self, status_code=429):
        super().__init__("429")
        self.status_code = status_code


class Alt429(Exception):
    status = 429


class Boom(Exception):
    pass


def provs(*rows):
    return [dict(name=n, latency_ms=ms) for n, ms in rows]


def boom(exc):
    """call() that always raises exc."""
    def call(name):
        raise exc
    return call


class OrderTests(unittest.TestCase):
    def test_fastest_first(self):
        p = provs(("slow", 900), ("fast", 40), ("mid", 200))
        self.assertEqual(fr.order_providers(p, {}, 1000), ["fast", "mid", "slow"])

    def test_tie_broken_by_name(self):
        p = provs(("b", 50), ("a", 50), ("c", 10))
        self.assertEqual(fr.order_providers(p, {}, 0), ["c", "a", "b"])

    def test_skips_limited_down_missing_latency_last(self):
        p = provs(("limited", 5), ("down", 6), ("off", 7), ("ok", 80))
        p[0]["limited"] = True
        p[1]["down"] = True
        p[2]["ok"] = False
        p.append({"name": "nolaten"})
        self.assertEqual(fr.order_providers(p, {}, 0), ["ok", "nolaten"])

    def test_cooling_skipped_then_returns_after_expiry(self):
        p = provs(("a", 10), ("b", 20))
        st = {"cooldown": {"a": 1100}}
        self.assertEqual(fr.order_providers(p, st, 1000), ["b"])
        self.assertEqual(fr.order_providers(p, st, 1100), ["a", "b"])

    def test_model_filter(self):
        p = [{"name": "a", "latency_ms": 10, "models": ["m1"]},
             {"name": "b", "latency_ms": 20, "models": ["m2"]},
             {"name": "any", "latency_ms": 30}]
        self.assertEqual(fr.order_providers(p, {}, 0, model="m2"), ["b", "any"])
        self.assertEqual(fr.order_providers(p, {}, 0, model="m9"), ["any"])
        self.assertEqual(fr.order_providers(p, {}, 0), ["a", "b", "any"])

    def test_select_provider_is_fastest_healthy(self):
        p = provs(("slow", 900), ("fast", 40), ("mid", 200))
        self.assertEqual(fr.select_provider(p, {}, 0), "fast")
        self.assertEqual(fr.select_provider(p, {"cooldown": {"fast": 999}}, 0), "mid")
        self.assertIsNone(fr.select_provider([], {}, 0))


class RouteTests(unittest.TestCase):
    def test_uses_fastest_and_returns_result(self):
        calls = []

        def call(name):
            calls.append(name)
            return "answer from " + name

        got = fr.route_call(provs(("slow", 500), ("fast", 10)), {}, 0, call)
        self.assertEqual(got, ("fast", "answer from fast"))
        self.assertEqual(calls, ["fast"])

    def test_429_fails_over_at_once_with_no_sleep(self):
        calls = []

        def call(name):
            calls.append(name)
            if name == "fast":
                raise RateLimited()
            return "ok"

        slept = []
        real_sleep = time.sleep
        time.sleep = lambda s: slept.append(s)
        try:
            t0 = time.perf_counter()
            got = fr.route_call(provs(("fast", 10), ("backup", 50)), {}, 1000, call)
            elapsed = time.perf_counter() - t0
        finally:
            time.sleep = real_sleep
        self.assertEqual(got, ("backup", "ok"))
        self.assertEqual(calls, ["fast", "backup"])
        self.assertEqual(slept, [])
        self.assertLess(elapsed, 0.05)

    def test_429_storm_over_many_providers_is_instant(self):
        p = provs(*[("p%03d" % i, i + 1) for i in range(100)])
        calls = []

        def call(name):
            calls.append(name)
            if name != "p099":
                raise RateLimited()
            return "ok"

        st = {}
        t0 = time.perf_counter()
        got = fr.route_call(p, st, 1000, call)
        elapsed = time.perf_counter() - t0
        self.assertEqual(got, ("p099", "ok"))
        self.assertEqual(len(calls), 100)
        self.assertEqual(len(st["cooldown"]), 99)
        self.assertLess(elapsed, 0.1)

    def test_429_parks_provider_for_base_cooldown(self):
        st = {}

        def call(name):
            if name == "a":
                raise RateLimited()
            return "ok"

        self.assertEqual(fr.route_call(provs(("a", 10), ("b", 20)), st, 1000, call), ("b", "ok"))
        self.assertEqual(st["cooldown"]["a"], 1060)
        self.assertEqual(st["fails"]["a"], 1)
        seen = []
        fr.route_call(provs(("a", 10), ("b", 20)), st, 1030,
                      lambda n: (seen.append(n), "ok")[1])
        self.assertEqual(seen, ["b"])

    def test_repeated_429_doubles_backoff_and_caps(self):
        st = {}
        p = provs(("a", 10), ("b", 20))
        now = 0
        for want in (60, 120, 240, 480, 600, 600):
            now += 100000
            got = fr.route_call(p, st, now, lambda n: "ok" if n == "b" else boom(RateLimited())(n))
            self.assertEqual(got[0], "b")
            self.assertEqual(st["cooldown"]["a"] - now, want)
        self.assertEqual(fr.MAX_COOLDOWN_S, 600)

    def test_success_resets_fails_and_cooldown(self):
        st = {"fails": {"a": 3}, "cooldown": {"a": 50}}
        self.assertEqual(fr.route_call(provs(("a", 10),), st, 100, lambda n: "ok"), ("a", "ok"))
        self.assertEqual(st["fails"], {})
        self.assertEqual(st["cooldown"], {})

    def test_non_429_raises_immediately_no_failover(self):
        calls = []

        def call(name):
            calls.append(name)
            raise Boom()

        with self.assertRaises(Boom):
            fr.route_call(provs(("fast", 10), ("backup", 20)), {}, 0, call)
        self.assertEqual(calls, ["fast"])

    def test_status_attribute_also_counts_as_429(self):
        got = fr.route_call(provs(("a", 10), ("b", 20)), {}, 0,
                            lambda n: "ok" if n == "b" else boom(Alt429())(n))
        self.assertEqual(got, ("b", "ok"))

    def test_all_429_returns_none_and_parks_all(self):
        st = {}
        p = provs(("a", 10), ("b", 20))
        got = fr.route_call(p, st, 500, boom(RateLimited()))
        self.assertEqual(got, (None, None))
        self.assertEqual(set(st["cooldown"]), {"a", "b"})
        tried = []
        got = fr.route_call(p, st, 501, lambda n: tried.append(n))
        self.assertEqual(got, (None, None))
        self.assertEqual(tried, [])

    def test_explicit_names_order_is_respected(self):
        seen = []
        fr.route_call(provs(("a", 10), ("b", 20)), {}, 0,
                      lambda n: (seen.append(n), "ok")[1], names=["b", "a"])
        self.assertEqual(seen, ["b"])

    def test_model_routing_through_route_call(self):
        p = [{"name": "a", "latency_ms": 10, "models": ["m1"]},
             {"name": "b", "latency_ms": 20, "models": ["m2"]}]
        self.assertEqual(fr.route_call(p, {}, 0, lambda n: "ok", model="m2"), ("b", "ok"))

    def test_no_sleep_in_module_source(self):
        src = inspect.getsource(fr)
        self.assertNotIn("time.sleep", src)
        self.assertNotIn("import time", src)


if __name__ == "__main__":
    unittest.main()
