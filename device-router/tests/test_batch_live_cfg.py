#!/usr/bin/env python3
"""Batch-launch mode must honor live_cfg_from_file (DeepSeek 1214 review of PR #50).

dispatch_ready() with batch_launch=true used to ignore live_cfg_from_file: it never re-read config.json
and never checked STOP/PAUSED/enabled:false before a launch or wait refresh. These tests prove the batch
path now re-reads the live config and stops on the kill switch, while a direct caller that passes
live_cfg_from_file=False keeps the config it passed.

Run from the repo root:
    python device-router/tests/test_batch_live_cfg.py
"""
import copy
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import test_same_pass_parallel_launch as base  # noqa: E402

disp = base.disp


class TestBatchLiveCfg(unittest.TestCase):
    def make(self, cfg, jobs, rams):
        env = base.Env(delay_s=0.01)
        self.addCleanup(env.restore)
        rep = base.FakeReports(rams)
        d = env.install(cfg, jobs, rep)
        return env, d

    def set_live_cfg(self, live):
        # Restore disp.cfg after the test even if a later cleanup order changes: no test pollution.
        prev = disp.cfg
        self.addCleanup(setattr, disp, "cfg", prev)
        disp.cfg = lambda: copy.deepcopy(live)

    def test_enabled_false_from_live_cfg_stops_batch(self):
        cfg = base.make_cfg(base.DEV2)
        jobs = [base.mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        live = copy.deepcopy(cfg)
        live["enabled"] = False
        self.set_live_cfg(live)
        d.refresh_reports(cfg)
        n = d.dispatch_ready(cfg, live_cfg_from_file=True)
        self.assertEqual(n, 0)
        self.assertEqual(env.launcher.launches, [])
        self.assertEqual(env.foreign_cmds, [])

    def test_stop_file_stops_batch(self):
        cfg = base.make_cfg(base.DEV2)
        jobs = [base.mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        (env.tmp / "base" / "STOP").write_text("stop", encoding="utf-8")
        d.refresh_reports(cfg)
        n = d.dispatch_ready(cfg, live_cfg_from_file=True)
        self.assertEqual(n, 0)
        self.assertEqual(env.launcher.launches, [])

    def test_paused_file_stops_batch(self):
        cfg = base.make_cfg(base.DEV2)
        jobs = [base.mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        (env.tmp / "PAUSED").write_text("paused", encoding="utf-8")
        d.refresh_reports(cfg)
        n = d.dispatch_ready(cfg, live_cfg_from_file=True)
        self.assertEqual(n, 0)
        self.assertEqual(env.launcher.launches, [])

    def test_live_cfg_device_list_applies(self):
        cfg = base.make_cfg(base.DEV2)
        jobs = [base.mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        live = copy.deepcopy(cfg)
        live["devices"] = {"nuc3": live["devices"]["nuc3"]}
        live["primary"] = "nuc3"
        live["balance_devices"] = ["nuc3"]
        live["difficulty_map"] = {"hard": ["nuc3"], "easy": ["nuc3"]}
        self.set_live_cfg(live)
        d.refresh_reports(cfg)
        n = d.dispatch_ready(cfg, live_cfg_from_file=True)
        self.assertGreaterEqual(n, 1)
        self.assertEqual(set(env.launcher.devices()), {"nuc3"})

    def test_direct_caller_keeps_passed_cfg(self):
        cfg = base.make_cfg(base.DEV2)
        jobs = [base.mkjob("j%d" % i, queued_at=1000 + i) for i in range(2)]
        env, d = self.make(cfg, jobs, {"nuc2": 40, "nuc3": 40})
        live = copy.deepcopy(cfg)
        live["enabled"] = False
        self.set_live_cfg(live)
        d.refresh_reports(cfg)
        n = d.dispatch_ready(cfg, live_cfg_from_file=False)
        self.assertGreaterEqual(n, 1)
        self.assertEqual(env.foreign_cmds, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
