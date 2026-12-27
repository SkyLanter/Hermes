#!/usr/bin/env python3
"""Proof against device-router/dispatcher.py: a busy but healthy worker is not reported offline.

Bug: refresh_reports() popped self.reports[name] on the FIRST failed report() probe (a single slow
SSH poll on a loaded worker), so device-router-status.json and can_take() called a live worker
"offline" until the next tick. report() also parsed only the last stdout line and never retried.

Fixed behaviour tested here:
  1. One or two failed polls in a row keep the last good report (worker stays online, can_take = ok).
  2. offline_after_failed_polls (default 3) failures in a row mark the worker offline.
  3. A successful poll resets the failure counter.
  4. The dashboard status line written by tick() shows RAM, not "offline", through a single blip.
  5. report() finds the JSON object even with noise lines on stdout and retries a fast failed attempt.

Run from repo root:
    python device-router/tests/test_presence_hysteresis.py
Stdlib unittest only; no network, no SSH, no real worker process.
"""
import copy
import importlib.util
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
TMP0 = Path(tempfile.mkdtemp(prefix="ph_disp_"))
os.environ.setdefault("DEVICE_ROUTER_BASE", str(TMP0 / "base"))
os.environ.setdefault("DEVICE_ROUTER_SHARED", str(TMP0 / "shared"))
os.environ.setdefault("DEVICE_ROUTER_JOBS_LOCAL", str(TMP0 / "jobs"))


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("staged_dispatcher_presence", ROOT / "device-router" / "dispatcher.py")


def good_rep(ram=45.0):
    return {"at": time.time(), "ram": ram, "worker_alive": True, "jobs": {}, "pending": [], "host": "NUC2"}


class PresenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ph_case_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.orig = {}
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("slack", lambda c, text, job=None: None)
        self.patch("run", lambda cmd, timeout=40, inp=None: (-1, "", "stubbed"))
        self.addCleanup(self.restore)

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_d(self, cfg_devices=None):
        cfg = copy.deepcopy(disp.DEFAULT_CFG)
        cfg["devices"] = cfg_devices or {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        cfg["primary"] = "nuc2"
        cfg["balance_devices"] = ["nuc2"]
        cfg["difficulty_map"] = {"hard": ["nuc2"], "easy": ["nuc2"]}
        cfg["slack"] = dict(cfg["slack"], enabled=False)
        cfg["review"] = dict(cfg["review"], enabled=False)
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        d = disp.D.__new__(disp.D)
        d.jobs = {}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.report_fails = {}
        d.last_status_post = 0
        d.review = lambda c: None
        return d, cfg

    def sequence(self, seq):
        it = iter(seq)

        def fake_report(name, dev):
            val = next(it)
            return dict(val) if isinstance(val, dict) else val
        self.patch("report", fake_report)

    def test_01_single_failed_poll_keeps_worker_online(self):
        self.sequence([good_rep(45), None])
        d, c = self.make_d()
        d.refresh_reports(c)
        self.assertIn("nuc2", d.reports)
        d.refresh_reports(c)
        self.assertIn("nuc2", d.reports, "one failed poll must not drop the last good report")
        ok, why = d.can_take(c, "nuc2")
        self.assertTrue(ok, "healthy worker must still be takeable through one failed poll, got %r" % (why,))

    def test_02_two_failed_polls_still_online_then_third_offline(self):
        self.sequence([good_rep(45), None, None, None])
        d, c = self.make_d()
        d.refresh_reports(c)
        d.refresh_reports(c)          # fail 1
        d.refresh_reports(c)          # fail 2
        self.assertIn("nuc2", d.reports, "two failed polls must still keep the worker online")
        d.refresh_reports(c)          # fail 3
        self.assertNotIn("nuc2", d.reports, "third failed poll in a row marks the worker offline")
        ok, why = d.can_take(c, "nuc2")
        self.assertFalse(ok)
        self.assertEqual(why, "offline")

    def test_03_success_resets_failure_counter(self):
        self.sequence([good_rep(45), None, None, good_rep(46), None, None])
        d, c = self.make_d()
        for _ in range(6):
            d.refresh_reports(c)
        self.assertIn("nuc2", d.reports, "failures must reset after a successful poll")
        self.assertEqual(d.reports["nuc2"]["ram"], 46)

    def test_04_status_line_shows_ram_through_single_blip(self):
        self.sequence([good_rep(45), None])
        d, c = self.make_d()
        d.review = lambda c: None
        self.patch("push_brief", lambda *a, **k: True)
        d.tick()                      # online: 45% RAM
        st = __import__("json").loads((self.tmp / "shared" / "device-router-status.json").read_text(encoding="utf-8"))
        self.assertIn("45", st["devices"]["nuc2"])
        self.assertNotIn("offline", st["devices"]["nuc2"])
        d.tick()                      # one failed poll: still shows the reading, not offline
        st = __import__("json").loads((self.tmp / "shared" / "device-router-status.json").read_text(encoding="utf-8"))
        self.assertNotIn("offline", st["devices"]["nuc2"],
                         "a single failed poll must not publish offline for a healthy worker")

    def test_05_report_parses_json_with_noise_and_retries_fast_fail(self):
        calls = []
        rep = {"ram": 51.0, "worker_alive": True, "jobs": {}, "pending": []}

        def fake_run(cmd, timeout=40, inp=None):
            calls.append(list(cmd))
            if len(calls) == 1:
                return (1, "", "ssh: connect failed")
            return (0, "WARNING: profile noise\n" + __import__("json").dumps(rep) + "\n", "")

        self.patch("run", fake_run)
        got = disp.report("nuc2", {"ssh": "nuc2"})
        self.assertIsNotNone(got, "fast failed attempt must be retried once")
        self.assertEqual(got["ram"], 51.0)
        self.assertEqual(len(calls), 2)


if __name__ == "__main__":
    shutil.rmtree(TMP0, ignore_errors=True)
    unittest.main(verbosity=2)
