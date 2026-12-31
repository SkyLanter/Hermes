#!/usr/bin/env python3
"""Malformed worker report time must not crash the dispatcher tick (dispatcher.py).

can_take() compared float(rep.get("at", 0)) with the last launch time. A report whose "at" was
None or text raised TypeError/ValueError out of tick() -> dispatch_ready() -> pick() and aborted
the whole dispatch pass, and a report with no "at" at all read as 0 <= 0 and stayed "settling"
forever on a worker that never launched yet.

Run from the repo root:
    python device-router/tests/test_report_at_guard.py
"""
import copy
import importlib.util
import math
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROUTER = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory(prefix="reportat_")

with mock.patch.dict(os.environ, {"DEVICE_ROUTER_" + k: str(Path(TMP.name) / k.lower())
                                  for k in ("BASE", "SHARED", "JOBS_LOCAL", "HERMES_HOME")}):
    spec = importlib.util.spec_from_file_location("reportat_dispatcher", str(ROUTER / "dispatcher.py"))
    disp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(disp)

WORKERS = ("nuc2", "nuc3")


def make_cfg():
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = {n: {"ssh": "simworker", "max_jobs": None} for n in WORKERS}
    c["primary"] = "nuc2"
    c["balance_devices"] = ["nuc3"]
    c["difficulty_map"] = {}
    return c


def mkdispatcher(last_launch=None, reports=None):
    d = disp.D.__new__(disp.D)
    d.jobs, d.last_launch, d.reports, d.down_since, d.last_status_post = {}, dict(last_launch or {}), dict(reports or {}), {}, 0
    return d


def good_report(at="fresh"):
    return {"at": time.time() + 50 if at == "fresh" else at, "worker_alive": True, "ram": 40.0, "jobs": {}, "pending": []}


class MeasuredReportAt(unittest.TestCase):
    def test_real_numbers_pass(self):
        self.assertEqual(disp.measured_report_at({"at": 1234.5}), 1234.5)
        self.assertEqual(disp.measured_report_at({"at": 12}), 12.0)
        self.assertEqual(disp.measured_report_at({"at": "1234.5"}), 1234.5)

    def test_missing_and_malformed_are_none(self):
        for rep in ({}, None, {"at": None}, {"at": "abc"}, {"at": True}, {"at": []},
                    {"at": float("nan")}, {"at": float("inf")}, {"at": float("-inf")}):
            with self.subTest(rep=rep):
                self.assertIsNone(disp.measured_report_at(rep))


class CanTakeNoCrash(unittest.TestCase):
    def test_malformed_at_is_refused_not_raised(self):
        for bad in (None, "abc", [], math.nan, math.inf):
            with self.subTest(at=bad):
                d = mkdispatcher({"nuc2": 100.0}, {"nuc2": good_report(at=bad)})
                ok, why = d.can_take(make_cfg(), "nuc2")
                self.assertFalse(ok)
                self.assertIn("report time", why)

    def test_missing_at_is_not_settled_and_not_ok(self):
        rep = good_report()
        del rep["at"]
        d = mkdispatcher({}, {"nuc2": rep})
        ok, why = d.can_take(make_cfg(), "nuc2")
        self.assertFalse(ok)
        self.assertIn("report time", why)

    def test_old_report_is_still_settling(self):
        d = mkdispatcher({"nuc2": time.time()}, {"nuc2": good_report(at=time.time() - 5)})
        ok, why = d.can_take(make_cfg(), "nuc2")
        self.assertIsNone(ok)
        self.assertEqual(why, "settling")

    def test_fresh_report_passes_to_ram_gate(self):
        d = mkdispatcher({"nuc2": 1.0}, {"nuc2": good_report()})
        self.assertEqual(d.can_take(make_cfg(), "nuc2"), (True, "ok"))

    def test_pick_skips_bad_worker_and_still_dispatches_to_the_other(self):
        d = mkdispatcher({"nuc2": 100.0, "nuc3": 50.0},
                         {"nuc2": good_report(at=None), "nuc3": good_report(at=time.time() + 50)})
        job = {"id": "j1", "difficulty": "normal", "state": "queued"}
        self.assertEqual(d.pick(make_cfg(), job), "nuc3")

    def test_pick_returns_none_when_only_worker_has_bad_report(self):
        cfg = make_cfg()
        cfg["balance_devices"] = []
        d = mkdispatcher({"nuc2": 100.0}, {"nuc2": good_report(at="oops")})
        self.assertIsNone(d.pick(cfg, {"id": "j1", "difficulty": "normal", "state": "queued"}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
