#!/usr/bin/env python3
"""Parallel-dispatch and head-guard tests for device-router/dispatcher.py (PR #6).

Run from the repo root:
    python device-router/tests/test_parallel_dispatch.py
Or override the copy under test:
    STAGED_DIR=<dir with device-router/dispatcher.py> python device-router/tests/test_parallel_dispatch.py

Stdlib unittest only. Covers:
  A/C. all ready jobs launch in one tick, least-loaded worker balancing, 92% RAM ceiling, 14 job cap
  D.   no double dispatch of the same job
  E.   Scar and Acer are never chosen
  F.   short poll, no settle wait, fresh RAM reading after each batch
  G.   the head NUC 1 device is never taken by can_take, pick or launch; workers still are
"""
import copy
import importlib.util
import inspect
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
CANDIDATES = [
    os.environ.get("STAGED_DIR", ""),
    str(HERE.parents[1]) if len(HERE.parents) > 1 else "",
    str(HERE / "work" / "staging"),
    r"C:\AI\shared\jobs\20261226-013444-o-2f2f7538fa2d-p1s1\staging",
]


def find_staged():
    for c in CANDIDATES:
        if c and (Path(c) / "device-router" / "dispatcher.py").exists():
            return Path(c)
    raise RuntimeError("dispatcher copy not found; checked: %r" % (CANDIDATES,))


STAGED = find_staged()


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("staged_dispatcher", STAGED / "device-router" / "dispatcher.py")


# ======================================================================================
# Dispatcher helpers
# ======================================================================================
class FakeReports:
    """Scripted worker --report. Each device gets a RAM value or a list (last value repeats)."""

    def __init__(self, rams, at_offset=1.0):
        self.rams = dict(rams)
        self.at_offset = at_offset
        self.calls = []

    def __call__(self, name, dev):
        self.calls.append(name)
        v = self.rams.get(name, 50)
        if isinstance(v, list):
            ram = v.pop(0) if len(v) > 1 else v[0]
        else:
            ram = v
        return {"at": time.time() + self.at_offset, "ram": ram, "worker_alive": True,
                "jobs": {}, "pending": [], "hostname": name}


def make_cfg(devices, **kw):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = devices
    names = list(devices)
    c["primary"] = names[0]
    c["balance_devices"] = names
    c["difficulty_map"] = {"hard": names, "easy": names}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    # This file covers the batch launch mode; the rule-compliant default (batch_launch off, one at a time)
    # is covered by test_65 and by the same-pass and two-worker memory model test files.
    c["batch_launch"] = True
    c.update(kw)
    return c


def mkjob(jid, diff="hard", queued_at=None):
    return {"id": jid, "title": jid, "difficulty": diff, "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
            "game": jid, "history": [], "attempts": []}


DEV2 = {"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
        "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}


class DispEnv:
    def __init__(self, tmp=None):
        self.tmp = Path(tmp or tempfile.mkdtemp(prefix="pd_disp_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.pushes = []          # (device, key)
        self.slacks = []
        self.orig = {}
        self.d = None

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def install(self, cfg, jobs, reports):
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("PAUSED", self.tmp / "base" / "PAUSED")
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        self.patch("report", reports)
        self.patch("slack", lambda c, text, job=None: self.slacks.append(text))

        def fake_push(name, dev, key, src):
            self.pushes.append((name, key))
            return True

        self.patch("push_brief", fake_push)
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in jobs}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        d.review = lambda c: None
        self.d = d
        return d

    def running(self, device=None):
        return [j for j in self.d.jobs.values() if j["state"] == "running"
                and (device is None or j.get("device") == device)]

    def queued(self, device=None):
        return [j for j in self.d.jobs.values() if j["state"] == "queued"]

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestDispatcherParallel(unittest.TestCase):
    def make(self, cfg, jobs, rams, at_offset=1.0):
        env = DispEnv()
        self.addCleanup(env.restore)
        rep = FakeReports(rams, at_offset=at_offset)
        d = env.install(cfg, jobs, rep)
        return env, d, rep

    # ---- A/C. same-tick dispatch, concurrency per worker ----
    def test_21_all_ready_jobs_launch_in_one_tick(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(6)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        d.tick()
        self.assertEqual(len(env.running()), 6, "all six ready jobs must launch in the same tick")
        self.assertEqual(len(env.pushes), 6)
        self.assertEqual(len(env.queued()), 0)

    def test_22_pick_balances_jobs_across_both_workers(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 2)
        self.assertEqual(len(env.running("nuc3")), 2)

    def test_23_several_jobs_run_concurrently_on_one_worker_one_reading_after_batch(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(5)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 5, "one worker takes several jobs in one batch pass when RAM allows")
        self.assertEqual(rep.calls.count("nuc2"), 2, "RAM read once at tick start and once after the whole batch, not per launch")
        self.assertLess(time.time() - min(j["started"] for j in env.running()), 5)

    def test_24_ram_gate_92_is_a_hard_ceiling_even_if_config_is_higher(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 99, "max_jobs": None},
                        "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 0, "95% RAM must be refused despite config gate 99")
        self.assertEqual(len(env.running("nuc3")), 0)
        self.assertEqual(len(env.queued()), 3)
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        self.assertIn("92", why)

    def test_25_ram_at_exactly_92_or_above_never_launches_and_91_9_does(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [], {"nuc2": 50})
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 92.0, "worker_alive": True, "jobs": {}, "pending": []}
        ok, _why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        d.reports["nuc2"]["ram"] = 92.1
        self.assertFalse(d.can_take(cfg, "nuc2")[0])
        d.reports["nuc2"]["ram"] = 91.9
        self.assertTrue(d.can_take(cfg, "nuc2")[0])

    def test_26_lower_config_gate_is_ignored_only_the_92_gate_applies(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None}})
        env, d, _ = self.make(cfg, [mkjob("j1")], {"nuc2": 85})
        d.tick()
        self.assertEqual(len(env.running()), 1, "only the 92% gate decides room; a lower config gate is ignored")
        self.assertEqual(len(env.queued()), 0)
        self.assertTrue(d.can_take(cfg, "nuc2")[0])

    def test_27_ram_reading_at_93_after_a_batch_stops_the_next_batch(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": 14}}, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(20)]
        # reading 50% before the batch (batch fills the cap of 14), then the real reading after the batch is 93%
        env, d, rep = self.make(cfg, jobs, {"nuc2": [50, 93, 93, 93, 93]})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 14, "the whole eligible batch launches in one pass")
        self.assertEqual(len(env.queued()), 6, "the 93% reading after the batch stops any further launch")
        self.assertEqual(rep.calls.count("nuc2"), 2, "one reading before, one after the batch")

    def test_28_job_cap_14_per_worker_hard_ceiling(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": 99}})
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(18)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 14, "15th job must be refused even with config max_jobs 99")
        self.assertEqual(len(env.queued()), 4)
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        self.assertIn("max_jobs 14", why)

    def test_29_job_cap_null_config_still_caps_at_14(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(16)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 14)
        self.assertEqual(len(env.queued()), 2)

    def test_30_lower_config_job_cap_is_respected(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": 3}})
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(6)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 3)
        self.assertEqual(len(env.queued()), 3)

    # ---- E. Scar and Acer never chosen ----
    def test_31_scar_and_acer_refused_by_can_take_even_when_healthy(self):
        cfg = make_cfg({"scar": {"ssh": "scar", "ram_gate_pct": 85, "max_jobs": None},
                        "acer": {"ssh": "acer", "ram_gate_pct": 85, "max_jobs": None},
                        "nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [], {"scar": 10, "acer": 10, "nuc2": 50})
        for name in ("scar", "acer"):
            d.reports[name] = {"at": time.time() + 5, "ram": 10, "worker_alive": True, "jobs": {}, "pending": []}
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok)
            self.assertEqual(why, "forbidden device")
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}
        self.assertTrue(d.can_take(cfg, "nuc2")[0])

    def test_32_scar_or_acer_refused_by_ssh_alias_under_another_key(self):
        cfg = make_cfg({"laptop_x": {"ssh": "scar", "ram_gate_pct": 85, "max_jobs": None},
                        "laptop_y": {"ssh": "acer", "ram_gate_pct": 85, "max_jobs": None},
                        "nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [], {"nuc2": 50})
        for name in ("laptop_x", "laptop_y"):
            d.reports[name] = {"at": time.time() + 5, "ram": 10, "worker_alive": True, "jobs": {}, "pending": []}
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok)
            self.assertEqual(why, "forbidden device")

    def test_33_pick_never_returns_scar_or_acer_even_if_config_lists_them_first(self):
        cfg = make_cfg({"scar": {"ssh": "scar", "ram_gate_pct": 85, "max_jobs": None},
                        "acer": {"ssh": "acer", "ram_gate_pct": 85, "max_jobs": None}})
        cfg["primary"] = "scar"
        cfg["balance_devices"] = ["scar", "acer"]
        cfg["difficulty_map"] = {"hard": ["scar", "acer"], "easy": ["acer", "scar"]}
        env, d, _ = self.make(cfg, [mkjob("j1"), mkjob("j2", "easy", queued_at=1001)], {"scar": 10, "acer": 10})
        d.reports["scar"] = {"at": time.time() + 5, "ram": 10, "worker_alive": True, "jobs": {}, "pending": []}
        d.reports["acer"] = {"at": time.time() + 5, "ram": 10, "worker_alive": True, "jobs": {}, "pending": []}
        j = d.jobs["j1"]
        self.assertIsNone(d.pick(cfg, j))
        d.tick()
        self.assertEqual(env.pushes, [], "tick must launch nothing on Scar or Acer")
        self.assertEqual(len(env.running()), 0)

    def test_34_pick_skips_forbidden_and_uses_nuc2_when_difficulty_map_lists_scar(self):
        cfg = make_cfg({"scar": {"ssh": "scar", "ram_gate_pct": 85, "max_jobs": None},
                        "nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        cfg["primary"] = "scar"
        cfg["balance_devices"] = ["scar"]
        cfg["difficulty_map"] = {"hard": ["scar", "nuc2"], "easy": ["nuc2"]}
        env, d, _ = self.make(cfg, [mkjob("j1")], {"scar": 10, "nuc2": 50})
        d.reports["scar"] = {"at": time.time() + 5, "ram": 10, "worker_alive": True, "jobs": {}, "pending": []}
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}
        self.assertEqual(d.pick(cfg, d.jobs["j1"]), "nuc2")
        d.tick()
        self.assertEqual([p[0] for p in env.pushes], ["nuc2"])

    # ---- F. tick no longer idles while a ready piece is waiting ----
    def test_35_poll_defaults_shortened(self):
        self.assertEqual(disp.DEFAULT_CFG["poll_s"], 5)
        self.assertEqual(disp.DEFAULT_CFG["poll_busy_s"], 1)
        self.assertLess(disp.DEFAULT_CFG["poll_busy_s"], disp.DEFAULT_CFG["poll_s"])

    def test_36_main_loop_uses_short_busy_sleep(self):
        # Main delegates to run_loop + loop_delay: queued work gets a tiny yield, running-only work
        # polls at poll_busy_s, and an empty queue backs off from poll_idle_min_s up to poll_s.
        self.assertIn("run_loop(d)", inspect.getsource(disp.main))
        self.assertIn("loop_delay(c, queued, running, idle_streak)", inspect.getsource(disp.run_loop))
        c = dict(disp.DEFAULT_CFG)
        self.assertEqual(disp.loop_delay(c, True, False), disp.DEFAULT_CFG["poll_queued_s"])
        self.assertEqual(disp.loop_delay(c, False, True), disp.DEFAULT_CFG["poll_busy_s"])
        self.assertEqual(disp.loop_delay(c, False, False), disp.DEFAULT_CFG["poll_idle_min_s"])
        self.assertLess(disp.DEFAULT_CFG["poll_queued_s"], disp.DEFAULT_CFG["poll_busy_s"])
        self.assertLess(disp.DEFAULT_CFG["poll_busy_s"], disp.DEFAULT_CFG["poll_s"])

    def test_37_ready_job_launches_on_the_very_first_tick_no_wait(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, rep = self.make(cfg, [mkjob("j1")], {"nuc2": 50})
        t0 = time.time()
        d.tick()
        self.assertEqual(len(env.running()), 1)
        self.assertLess(time.time() - t0, 2.0, "no settle sleep before the first launch")
        self.assertEqual(d.jobs["j1"]["device"], "nuc2")

    def test_38_back_to_back_ticks_launch_next_job_without_20s_settle_wait(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, settle_s=20)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        t0 = time.time()
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 1)
        d.jobs["j2"] = mkjob("j2", queued_at=1001)  # next piece arrives right after the launch
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 2, "fresh RAM reading replaces the old settle_s wait")
        self.assertLess(time.time() - t0, 2.0, "both ticks finished far below settle_s (20 s)")
        self.assertEqual(len(env.pushes), 2)
        self.assertLess(d.last_launch["nuc2"] - t0, 2.0)

    def test_39_stale_ram_reading_still_blocks_until_fresh(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
                        "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [mkjob("j1")], {"nuc2": 50, "nuc3": 50}, at_offset=-1000)
        d.last_launch["nuc2"] = time.time()
        d.last_launch["nuc3"] = time.time()
        d.tick()
        self.assertEqual(len(env.running()), 0, "a reading older than the last launch is never trusted")
        self.assertEqual(len(env.queued()), 1)

    def test_40_pick_skips_settling_device_and_uses_the_other(self):
        cfg = make_cfg(DEV2)
        env, d, _ = self.make(cfg, [mkjob("j1")], {"nuc2": 50, "nuc3": 50})
        d.last_launch["nuc2"] = time.time() + 10  # nuc2 needs a fresh reading
        d.reports["nuc2"] = {"at": time.time(), "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}
        d.reports["nuc3"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}
        self.assertEqual(d.can_take(cfg, "nuc2"), (None, "settling"))
        self.assertEqual(d.pick(cfg, d.jobs["j1"]), "nuc3")

    def test_41_tick_continues_past_an_unplaceable_job(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
                        "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        cfg["primary"] = "nuc2"
        cfg["balance_devices"] = []
        cfg["difficulty_map"] = {"hard": ["nuc2"], "easy": ["nuc3"]}
        jobs = [mkjob("hard_job", "hard", queued_at=1000), mkjob("easy_job", "easy", queued_at=1001)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 50})
        d.tick()
        self.assertEqual(len(env.running()), 1, "one full device must not block a later placeable job")
        self.assertEqual(d.jobs["easy_job"]["state"], "running")
        self.assertEqual(d.jobs["easy_job"]["device"], "nuc3")
        self.assertEqual(d.jobs["hard_job"]["state"], "queued")

    # ---- D. dispatcher side of no double dispatch ----
    def test_42_same_job_is_never_launched_twice(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, rep = self.make(cfg, [mkjob("j1")], {"nuc2": 50})
        d.tick()
        d.tick()
        d.tick()
        self.assertEqual(len(env.pushes), 1, "a running job leaves the queued pool at once")
        self.assertEqual(d.jobs["j1"]["attempt"], 1)

    def test_43_two_queued_briefs_with_distinct_stems_get_distinct_ids_and_both_launch(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, rep = self.make(cfg, [], {"nuc2": 50})
        q = env.tmp / "queue"
        for stem in ("o-aaaa-p1s1", "o-aaaa-p1s2"):
            p = q / (stem + ".md")
            p.write_text("title: %s\nkind: coding\ndifficulty: hard\n" % stem, encoding="utf-8")
            old = time.time() - 10
            os.utime(p, (old, old))
        before = len(d.jobs)
        d.tick()
        self.assertEqual(before, 0)
        self.assertEqual(len(d.jobs), 2, "two different queued briefs become two jobs")
        self.assertEqual(len({j["id"] for j in d.jobs.values()}), 2)
        self.assertEqual(len(env.running()), 2)
        self.assertEqual(len(env.pushes), 2)


    def test_44_two_workers_take_14_each_in_one_tick_and_rest_wait(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(30)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 14)
        self.assertEqual(len(env.running("nuc3")), 14)
        self.assertEqual(len(env.running()), 28, "both workers run 14 pieces concurrently in the same tick")
        self.assertEqual(len(env.queued()), 2)
        self.assertEqual(len(env.pushes), 28)


    # ---- H. worker utilization: live RAM, 92% gate only, no reserve, stale marks/pending ----
    def test_45_default_worker_gates_are_all_92_and_no_reserve_constant(self):
        for n in ("nuc2", "nuc3"):
            self.assertEqual(disp.DEFAULT_CFG["devices"][n]["ram_gate_pct"], 92)
        self.assertEqual(disp.RAM_GATE_MAX, 92.0)
        self.assertFalse(hasattr(disp, "RAM_RESERVE_GB"))
        self.assertFalse(hasattr(disp, "RAM_RESERVE_MB"))

    def test_46_no_ram_reserve_math_blocks_a_worker_under_the_gate(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None, "ram_reserve_gb": 2}})
        env, d, rep = self.make(cfg, [mkjob("j1")], {"nuc2": 91.5})
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 91.5, "worker_alive": True, "jobs": {}, "pending": [],
                               "mem_free_gb": 1.9, "ram_total_gb": 24.0}}
        d.dispatch_ready(cfg)
        self.assertEqual(len(env.running()), 1, "1.9 GB free at 91.5% RAM still launches (no 2GB reserve)")

    def test_47_pending_names_are_not_projected_into_ram(self):
        cfg = make_cfg(DEV2)
        env, d, _ = self.make(cfg, [mkjob("j1")], {"nuc2": 60, "nuc3": 60})
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 60, "worker_alive": True, "jobs": {},
                               "pending": ["x1", "x2", "x3", "x4", "x5"]}}
        d.dispatch_ready(cfg)
        self.assertEqual(len(env.running()), 1)
        self.assertEqual(d.jobs["j1"]["device"], "nuc2")

    def test_48_avoid_and_pending_paths_are_gone_from_the_dispatcher(self):
        src = inspect.getsource(disp)
        for gone in ("mark_avoid", "is_avoided", "prune_avoided", "avoided_map", "note_device_failure",
                     "note_device_ok", "avoided", "pending_since", "pending_ttl_s", "avoid_mark_s",
                     "avoid_after_failures", "AVOID_MARK_S", "AVOID_AFTER_FAILURES", "PENDING_TTL_S",
                     "live_pending", "_pending_is_stale", "pending_seen", "pending_logged",
                     "PENDING_DEAD_STATES", "NEEDS_FIX_COOLDOWN_S"):
            self.assertNotIn(gone, src, "old avoid/pending path %r must be gone" % gone)
        for key in ("avoid_mark_s", "avoid_after_failures", "pending_ttl_s"):
            self.assertNotIn(key, disp.DEFAULT_CFG)
        env, d, _ = self.make(make_cfg(DEV2), [], {"nuc2": 50, "nuc3": 50})
        for gone in ("mark_avoid", "is_avoided", "prune_avoided", "note_device_failure", "note_device_ok"):
            self.assertFalse(hasattr(d, gone), "D must not expose %s" % gone)
        d.save()
        saved = json.loads((env.tmp / "base" / "dispatcher-state.json").read_text(encoding="utf-8"))
        self.assertEqual(set(saved), {"jobs", "last_launch"}, "state file holds no avoid/pending data")

    def test_49_avoid_device_header_never_diverts_a_job(self):
        cfg = make_cfg(DEV2)
        j = mkjob("j1")
        j["avoid_device"] = "nuc2"
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 60})
        d.tick()
        self.assertEqual(j["state"], "running")
        self.assertEqual(j["device"], "nuc2", "avoid_device hint is ignored; least-loaded worker with RAM room wins")

    def test_50_failures_never_lock_a_worker_out(self):
        cfg = make_cfg(DEV2)
        jobs = []
        for i in range(3):
            j = mkjob("f%d" % i)
            j.update({"state": "running", "device": "nuc2", "key": "f%d__a1" % i, "attempt": 1,
                      "counted_attempts": 1, "started": time.time()})
            jobs.append(j)
        env, d, _ = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        for j in jobs:
            d.requeue(cfg, j, "exit=1")
            self.assertEqual(j["state"], "queued")
        self.assertFalse(hasattr(d, "note_device_failure"))
        d.tick()
        self.assertEqual(len(env.running()), 3, "three failures in a row never stop eligible workers taking retries")
        self.assertGreaterEqual(len(env.running("nuc2")), 1,
                                "nuc2 stays eligible (not avoided) when both workers have RAM room")

    def test_51_pending_piece_is_held_past_120s_without_duplicate_dispatch(self):
        cfg = make_cfg(DEV2)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 600})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {},
                              "pending": ["j1__a1"]},
                     "nuc3": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}}
        d.collect(cfg)
        self.assertEqual(j["state"], "running", "a live pending piece is held, not requeued into a duplicate")

    def test_51b_dead_pending_evidence_is_requeued_past_guard(self):
        cfg = make_cfg(DEV2)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 600,
                  "attempts": [{"key": "j1__a1", "state": "failed", "exit": 1}]})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {},
                              "pending": ["j1__a1"]},
                     "nuc3": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}}
        d.collect(cfg)
        self.assertEqual(j["state"], "queued", "dead evidence drops the pending hold; started past 120 s requeues")

    def test_51c_pending_holds_prefers_router_latest_attempt_for_reused_key(self):
        cfg = make_cfg(DEV2)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "k1", "attempt": 1, "counted_attempts": 1,
                  "started": time.time() - 600,
                  "attempts": [{"key": "k1", "state": "failed", "exit": 1},
                               {"key": "k1", "state": "running"}]})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        rep = {"at": time.time() + 5, "ram": 50, "worker_alive": True,
               "jobs": {"k1": {"state": "failed", "exit": 1}}, "pending": ["k1"]}
        self.assertTrue(d.pending_holds("nuc2", "k1", rep),
                        "newer running attempt on the key wins over an old report entry")
        j["attempts"][-1]["state"] = "failed"
        self.assertFalse(d.pending_holds("nuc2", "k1", rep),
                         "terminal latest attempt is dead evidence, not a hold")
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {},
                              "pending": "not-a-list"},
                     "nuc3": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}}
        j["attempts"][-1]["state"] = "running"
        d.collect(cfg)
        self.assertEqual(j["state"], "queued",
                         "non-list pending value is ignored (no crash, no substring match), guard requeues")

    def test_53_dispatch_wait_rechecks_live_ram_and_launches_as_room_opens(self):
        cfg = make_cfg(DEV2, dispatch_wait_s=0.01, dispatch_wait_max_s=1.0)
        env, d, rep = self.make(cfg, [mkjob("j1")],
                                {"nuc2": [95, 50, 50, 50, 50], "nuc3": [95, 95, 95, 95, 95]})
        t0 = time.monotonic()
        d.tick()
        self.assertEqual(len(env.running()), 1, "wait loop must launch once live RAM drops under 92%")
        self.assertEqual(d.jobs["j1"]["device"], "nuc2")
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_54_both_workers_stay_busy_and_nothing_sits_queued_with_room(self):
        cfg = make_cfg(DEV2)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(8)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 60})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 4)
        self.assertEqual(len(env.running("nuc3")), 4)
        self.assertEqual(len(env.queued()), 0)
        self.assertEqual(len(env.running()), 8)

    def test_55_keeps_spawning_while_post_launch_reading_stays_under_92(self):
        # One-at-a-time default mode (batch_launch off): a fresh RAM read after every launch.
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, batch_launch=False)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(5)]
        # top of tick 50, then after launch 1 -> 60, launch 2 -> 70, launch 3 -> 93 (stop)
        env, d, rep = self.make(cfg, jobs, {"nuc2": [50, 60, 70, 93, 93, 93]})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 3, "keeps spawning until the fresh post-launch read hits 92%")
        self.assertEqual(len(env.queued()), 2)
        self.assertGreaterEqual(rep.calls.count("nuc2"), 4, "one RAM read after every launch")


    # ---- J. parallel batch launch pass: many pieces per pass, concurrent SSH pushes, RAM read per batch ----
    def test_55_batch_push_runs_concurrently_no_sequential_per_piece_throttle(self):
        cfg = make_cfg(DEV2, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(20)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        lock = threading.Lock()
        state = {"now": 0, "max": 0}
        # 0.3 s per push: 20 sequential pushes would take 6 s, a concurrent batch takes about 0.3 s.
        sleep_s = 0.3

        def slow_push(name, dev, key, src):
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(sleep_s)
            with lock:
                state["now"] -= 1
            env.pushes.append((name, key))
            return True

        env.patch("push_brief", slow_push)
        t0 = time.monotonic()
        d.tick()
        elapsed = time.monotonic() - t0
        self.assertEqual(len(env.running()), 20, "every eligible piece launches in this pass")
        self.assertGreaterEqual(state["max"], 4, "pushes must overlap concurrently (saw max %d at once)" % state["max"])
        # Load-tolerant wall-time bound: well above one concurrent batch (~0.3 s) but well below the
        # 6 s a serialized 20 x 0.3 s run would take, so a loaded host cannot fail the assertion.
        self.assertLess(elapsed, 4.0, "20 pieces x 0.3s sequential would be 6s; batch must not serialize (%.2fs)" % elapsed)

    def test_56_one_batch_pass_launches_both_workers_up_to_cap_with_one_reading_each(self):
        cfg = make_cfg(DEV2, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(30)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 14)
        self.assertEqual(len(env.running("nuc3")), 14)
        self.assertEqual(len(env.running()), 28, "both workers take 14 pieces in the same batch pass")
        self.assertEqual(len(env.queued()), 2)
        self.assertEqual(rep.calls.count("nuc2"), 2, "one RAM read before the batch and one after it")
        self.assertEqual(rep.calls.count("nuc3"), 2, "one RAM read before the batch and one after it")
        self.assertEqual(len(env.pushes), 28)

    def test_57_failed_push_in_batch_does_not_block_the_other_pieces(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(5)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        real_push = disp.push_brief

        tries = {"j0": 0}

        def flaky_push(name, dev, key, src):
            if key.startswith("j0__"):
                tries["j0"] += 1
                return False
            return real_push(name, dev, key, src)

        env.patch("push_brief", flaky_push)
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 4, "the other four pieces in the batch still launch")
        self.assertEqual(d.jobs["j0"]["state"], "queued", "the piece whose push failed stays queued")
        self.assertEqual(d.jobs["j0"]["attempt"], 0, "a failed push never counts as an attempt")
        self.assertEqual(tries["j0"], 1, "a failed push is not retried in a tight loop inside the same tick")
        self.assertNotIn("nuc2", d.reports,
                         "the failed worker's reading is dropped and not re-read inside this same pass")

    def test_58_batch_reports_one_combined_batch_line_in_log(self):
        cfg = make_cfg(DEV2, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(6)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        d.tick()
        logtxt = (env.tmp / "base" / "dispatcher.log").read_text(encoding="utf-8")
        self.assertIn("BATCH-PASS launched 6/6", logtxt)
        self.assertIn("nuc2", logtxt.split("BATCH-PASS")[-1])
        self.assertIn("nuc3", logtxt.split("BATCH-PASS")[-1])

    def test_60_at_most_six_concurrent_pushes_per_worker(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(14)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        lock = threading.Lock()
        state = {"now": 0, "max": 0}

        def slow_push(name, dev, key, src):
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(0.05)
            with lock:
                state["now"] -= 1
            env.pushes.append((name, key))
            return True

        env.patch("push_brief", slow_push)
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 14)
        self.assertLessEqual(state["max"], disp.MAX_PUSH_PER_DEVICE,
                             "per-worker push concurrency must stay under OpenSSH MaxStartups 10 (saw %d)" % state["max"])
        self.assertGreaterEqual(state["max"], 2, "pushes still run concurrently up to the per-worker cap")

    def test_61_commit_error_is_isolated_and_piece_never_redispatched(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        real_commit = d._commit_launch
        committed = []

        def bad_commit(c, j, name, prep, notify=True):
            if j["id"] == "j1":
                raise RuntimeError("disk full in jstatus")
            committed.append(j["id"])
            return real_commit(c, j, name, prep, notify=notify)

        d._commit_launch = bad_commit
        d.tick()
        self.assertEqual(d.jobs["j1"]["state"], "running",
                         "a commit error after a delivered brief must leave the piece running, not queued")
        self.assertEqual(sorted(committed), ["j0", "j2", "j3"],
                         "the normal commit path ran for every other item in the batch")
        for jid in ("j0", "j2", "j3"):
            self.assertEqual(d.jobs[jid]["state"], "running", "the other commits still happen")
        pushed_before = len(env.pushes)
        d.tick()
        self.assertEqual(len(env.pushes), pushed_before, "the piece whose commit raised is never pushed twice")
        saved = json.loads(Path(disp.STATEF).read_text(encoding="utf-8"))
        row = (saved.get("jobs") or {}).get("j1") or {}
        self.assertEqual(row.get("state"), "running",
                         "the commit-error bookkeeping is persisted, so a restart cannot re-dispatch j1")
        self.assertEqual(row.get("counted_attempts"), 1)
        self.assertTrue(any("START" in s and "j1" in s for s in env.slacks),
                        "the START notice is still sent for the piece whose commit raised")
        self.assertEqual(sum(1 for s in env.slacks if "START" in s), 4,
                         "every pushed piece, including the commit-error fallback, gets one START notice")

    def test_64_single_launch_slack_error_is_logged_and_pass_completes(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, dispatch_wait_max_s=0.1)
        jobs = [mkjob("j0", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})

        def boom(*a, **k):
            raise RuntimeError("slack down")

        d.refresh_reports(cfg)  # initial reading; tick's own status slack call is not under test
        env.patch("slack", boom)
        reads = {"n": 0}
        real_refresh = d.refresh_reports

        def counting_refresh(c, names=None):
            reads["n"] += 1
            return real_refresh(c, names)

        d.refresh_reports = counting_refresh
        d.dispatch_ready(cfg)
        self.assertEqual(d.jobs["j0"]["state"], "running", "the single launched piece still runs")
        logtxt = (env.tmp / "base" / "dispatcher.log").read_text(encoding="utf-8")
        self.assertIn("SLACK-ERR j0", logtxt, "the failed START notice is logged")
        self.assertGreaterEqual(reads["n"], 1, "the post-batch refresh still ran after the slack error")

    def test_63_no_spin_when_every_prepare_fails_or_only_failed_pushes_remain(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, dispatch_wait_max_s=5.0)
        j = mkjob("j0", queued_at=1000)
        j["state"] = "queued"
        env, d, rep = self.make(cfg, [j], {"nuc2": 50})
        # every prepare fails: the job is on a forbidden device, so nothing can be launched
        calls = {"n": 0}
        real_prep = d._prepare_launch

        def refusing_prep(c, job, name):
            calls["n"] += 1
            return None

        d.refresh_reports(cfg)
        d._prepare_launch = refusing_prep
        t0 = time.monotonic()
        d.dispatch_ready(cfg)
        self.assertLess(time.monotonic() - t0, 1.0,
                        "all-refused batch must return at once, not wait out the 5 s deadline")
        self.assertEqual(calls["n"], 1, "prepare is not retried in a tight loop in the same pass")
        d._prepare_launch = real_prep
        # only a failed push remains: the pass returns at once for the next tick
        env.patch("push_brief", lambda name, dev, key, src: False)
        d.refresh_reports(cfg)
        t0 = time.monotonic()
        d.dispatch_ready(cfg)
        self.assertLess(time.monotonic() - t0, 1.0,
                        "a failed push returns for the next tick, not the 5 s wait deadline")

    def test_62_batch_failed_reset_even_when_nothing_is_prepared(self):
        cfg = make_cfg(DEV2, dispatch_wait_max_s=0.1)
        env, d, rep = self.make(cfg, [], {"nuc2": 50, "nuc3": 50})
        d._batch_failed = ["stale-id"]
        d.launch_batch(cfg, [({"id": "ghost", "state": "queued"}, "scar")])  # forbidden device: nothing prepared
        self.assertEqual(d._batch_failed, [], "early return must not leave the previous batch's failed ids")

    def test_59_no_per_piece_wait_constant_or_sleep_in_dispatch_ready(self):
        src = inspect.getsource(disp.D.dispatch_ready)
        self.assertNotIn("time.sleep(5", src)
        self.assertIn("launch_batch", src)
        self.assertIn("refresh_reports", src)
        self.assertNotIn("break  # one piece at a time", src)

    def test_65_batch_launch_is_off_by_default_and_default_is_one_at_a_time(self):
        # real_ram_only rule on main (dispatch_one_at_a_time = true): batching is opt-in only.
        self.assertIs(disp.DEFAULT_CFG.get("batch_launch"), False,
                      "DEFAULT_CFG must ship with batch_launch False so the rule is the default")
        cfg = make_cfg(DEV2, batch_launch=False)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        d.tick()
        self.assertEqual(len(env.running()), 3, "default mode still launches every piece that fits")
        # One RAM reading per launch after the first launch (refresh_reports runs after every tick start
        # and after every launch), never one per batch: 3 launches -> at least 3 post-launch reads.
        self.assertGreaterEqual(rep.calls.count("nuc2") + rep.calls.count("nuc3"), 5,
                                "one-at-a-time mode re-reads RAM after each launch, got %r" % (rep.calls,))
        self.assertFalse(any("BATCH-PASS" in s for s in env.slacks))
        logf = env.tmp / "base" / "dispatcher.log"
        if logf.exists():
            self.assertNotIn("BATCH-PASS", logf.read_text(encoding="utf-8"),
                             "default one-at-a-time mode must not run the batch path")

    def test_66_failed_supersede_kill_is_retried_history_recorded_once(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        j = mkjob("j1")
        j["key"] = "j1__a0"
        env = DispEnv()
        self.addCleanup(env.restore)
        rep = FakeReports({"nuc2": 50})
        d = env.install(cfg, [j], rep)
        d.live_pid = lambda job: 4242
        kills = {"n": 0}
        pushes = {"n": 0}

        def fake_kill(dev, pid):
            kills["n"] += 1
            if kills["n"] == 1:
                raise RuntimeError("ssh down")
            return True

        def push(name, dev, key, src):
            pushes["n"] += 1
            if pushes["n"] == 1:
                return False
            env.pushes.append((name, key))
            return True

        env.patch("kill_pid", fake_kill)
        env.patch("push_brief", push)
        d.tick()
        self.assertEqual(len(env.running()), 0, "first push failed, job stays queued")
        d.tick()
        self.assertEqual(len(env.running()), 1, "job launches on the next tick")
        self.assertEqual(kills["n"], 2, "a failed kill is retried on the next launch attempt")
        sup = [h for h in d.jobs["j1"]["history"] if h.get("event") == "superseded"]
        self.assertEqual(len(sup), 1, "superseded history recorded once")
        self.assertEqual(d.jobs["j1"].get("superseded_key"), "j1__a0")



# ======================================================================================
# Head guard: the head NUC 1 device can never take a job (NUC1 rejected in can_take and pick)
# ======================================================================================
class TestHeadGuardNUC1NeverTakesAJob(unittest.TestCase):
    def make(self, devices, jobs=None, rams=None):
        cfg = make_cfg(devices)
        env = DispEnv()
        self.addCleanup(env.restore)
        rep = FakeReports(rams or {n: 50 for n in devices})
        d = env.install(cfg, jobs or [], rep)
        d.reports = {n: {"at": time.time() + 5, "ram": (rams or {}).get(n, 50), "worker_alive": True,
                         "jobs": {}, "pending": [], "hostname": n} for n in devices}
        return env, d, cfg, rep

    def test_45_head_nuc_refused_by_can_take_even_when_idle_and_healthy(self):
        devices = {"nuc": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        env, d, cfg, _ = self.make(devices, rams={"nuc": 5, "nuc2": 50})
        ok, why = d.can_take(cfg, "nuc")
        self.assertFalse(ok, "head NUC 1 must never be eligible to take a job")
        self.assertEqual(why, "head device (NUC 1 never takes jobs)")
        self.assertTrue(d.can_take(cfg, "nuc2")[0], "a genuine worker device is still eligible")

    def test_46_head_aliases_and_head_marked_devices_refused(self):
        devices = {"nuc1": {"ssh": "nuc1", "ram_gate_pct": 92, "max_jobs": None},
                   "NUC1": {"ssh": "NUC1", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc-1": {"ssh": "nuc-1", "ram_gate_pct": 92, "max_jobs": None},
                   "head": {"ram_gate_pct": 92, "max_jobs": None},
                   "mainbox": {"ssh": "mainbox", "role": "head", "ram_gate_pct": 92, "max_jobs": None},
                   "whole": {"ssh": "whole", "head": True, "ram_gate_pct": 92, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None},
                   "NUC 1": {"ssh": "NUC 1", "ram_gate_pct": 92, "max_jobs": None},
                   "spaced": {"ssh": "nuc 1", "ram_gate_pct": 92, "max_jobs": None},
                   "fqdn": {"ssh": "nuc1.lan", "ram_gate_pct": 92, "max_jobs": None},
                   "byhost": {"ssh": "byhost", "hostname": "NUC1.lan", "ram_gate_pct": 92, "max_jobs": None},
                   "byrole": {"ssh": "byrole", "role": "head coordinator", "ram_gate_pct": 92, "max_jobs": None},
                   "strflag": {"ssh": "strflag", "head": "true", "ram_gate_pct": 92, "max_jobs": None}}
        env, d, cfg, _ = self.make(devices)
        for name in ("nuc1", "NUC1", "nuc-1", "head", "mainbox", "whole", "NUC 1", "spaced", "fqdn", "byhost", "byrole", "strflag"):
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok, "%s is the head and must be refused" % name)
            self.assertIn("head", why.lower())
        for name in ("nuc2", "nuc3"):
            self.assertTrue(d.can_take(cfg, name)[0], "%s is a worker and must stay eligible" % name)

    def test_47_pick_never_returns_head_even_when_head_is_least_loaded(self):
        devices = {"nuc": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}
        running2 = mkjob("r2"); running2.update({"state": "running", "device": "nuc2"})
        running3 = mkjob("r3"); running3.update({"state": "running", "device": "nuc3"})
        j = mkjob("j1")
        env, d, cfg, _ = self.make(devices, jobs=[running2, running3, j], rams={"nuc": 5, "nuc2": 50, "nuc3": 50})
        self.assertEqual(d.pick(cfg, j), "nuc2", "must pick the least-loaded worker, never the idle head")

    def test_48_pick_returns_none_when_only_head_has_room(self):
        devices = {"nuc": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": 1},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": 1}}
        runs = []
        for i, dev in enumerate(("nuc2", "nuc3")):
            r = mkjob("full%d" % i); r.update({"state": "running", "device": dev}); runs.append(r)
        j = mkjob("j1")
        env, d, cfg, _ = self.make(devices, jobs=runs + [j], rams={"nuc": 5, "nuc2": 50, "nuc3": 50})
        self.assertIsNone(d.pick(cfg, j), "when both workers are full the job waits; it is never sent to NUC 1")

    def test_49_pick_skips_head_listed_as_primary_and_uses_worker(self):
        devices = {"nuc": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        cfg = make_cfg(devices)
        cfg["primary"] = "nuc"
        cfg["balance_devices"] = ["nuc", "nuc2"]
        cfg["difficulty_map"] = {"hard": ["nuc", "nuc2"], "easy": ["nuc", "nuc2"]}
        env = DispEnv(); self.addCleanup(env.restore)
        rep = FakeReports({"nuc": 5, "nuc2": 50})
        j = mkjob("j1")
        d = env.install(cfg, [j], rep)
        d.reports = {"nuc": {"at": time.time() + 5, "ram": 5, "worker_alive": True, "jobs": {}, "pending": []},
                     "nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}}
        self.assertEqual(d.pick(cfg, j), "nuc2")
        d.tick()
        self.assertEqual([p[0] for p in env.pushes], ["nuc2"])
        self.assertIsNone(d.jobs["j1"].get("device") if d.jobs["j1"]["state"] == "queued" else None)
        self.assertEqual(len(env.running("nuc")), 0)

    def test_50_tick_never_launches_anything_on_head_device(self):
        devices = {"nuc": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d, cfg, rep = self.make(devices, jobs=jobs, rams={"nuc": 5, "nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc")), 0, "the head device must never run a dispatched job")
        self.assertEqual(len(env.running("nuc2")), 3)
        self.assertTrue(all(p[0] == "nuc2" for p in env.pushes))

    def test_51_direct_launch_on_head_is_refused(self):
        devices = {"nuc": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        j = mkjob("j1")
        env, d, cfg, rep = self.make(devices, jobs=[j], rams={"nuc": 5, "nuc2": 50})
        self.assertFalse(d.launch(cfg, j, "nuc"))
        self.assertEqual(j["state"], "queued")
        self.assertEqual(env.pushes, [])

    def test_54_default_cfg_routing_targets_only_workers(self):
        c = disp.DEFAULT_CFG
        d = disp.D.__new__(disp.D)
        refs = [c["primary"]] + list(c.get("balance_devices") or []) + [n for v in c["difficulty_map"].values() for n in v]
        for n in refs:
            dev = c["devices"].get(n, {})
            self.assertNotIn(str(n).lower(), disp.FORBIDDEN_DEVICES)
            self.assertNotIn(str(dev.get("ssh", "")).lower(), disp.FORBIDDEN_DEVICES)
            self.assertFalse(d.is_head(n, dev), "%s must not be a head" % n)
        for n in ("nuc2", "nuc3"):
            self.assertIn(n, c["devices"])
            self.assertFalse(d.is_head(n, c["devices"][n]))

    def test_55_direct_launch_on_forbidden_device_is_refused(self):
        devices = {"scar": {"ssh": "scar", "ram_gate_pct": 50, "max_jobs": None},
                   "acer": {"ssh": "acer", "ram_gate_pct": 50, "max_jobs": None},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}
        for name in ("scar", "acer"):
            j = mkjob("j_" + name)
            env, d, cfg, rep = self.make(devices, jobs=[j], rams={name: 5, "nuc3": 50})
            self.assertFalse(d.launch(cfg, j, name))
            self.assertEqual(j["state"], "queued")
            self.assertEqual(env.pushes, [])

    def test_52_worker_named_nuc2_or_nuc3_is_not_mistaken_for_head(self):
        for name in ("nuc2", "nuc3", "nuc20", "nuc10", "nuc-10"):
            devices = {name: {"ssh": name, "ram_gate_pct": 92, "max_jobs": None}}
            env, d, cfg, _ = self.make(devices)
            self.assertTrue(d.can_take(cfg, name)[0], "%s is a worker, not the head" % name)

    def test_53_default_config_has_routable_workers_and_never_head_or_forbidden(self):
        # Regression: with only the old defaults (nuc head, scar, acer) and the head guard,
        # a missing config.json left every queued job waiting forever.
        devices = copy.deepcopy(disp.DEFAULT_CFG["devices"])
        env, d, cfg, _ = self.make(devices, rams={n: 50 for n in devices})
        eligible = [n for n in devices if d.can_take(cfg, n)[0]]
        self.assertTrue(eligible, "default config must offer at least one eligible worker")
        self.assertNotIn("nuc", eligible)
        self.assertNotIn("scar", eligible)
        self.assertNotIn("acer", eligible)
        self.assertIn(d.pick(cfg, mkjob("j1")), ("nuc2", "nuc3"))
        for diff in ("hard", "easy"):
            self.assertTrue(set(disp.DEFAULT_CFG["difficulty_map"][diff]) & set(eligible))


# ======================================================================================
# Selection audit (o-9efc1da76662-p1s2r1): round-robin tie-break, bad RAM readings,
# forbidden Scar/Acer aliases, no contact with forbidden devices
# ======================================================================================
class TestSelectionAudit(unittest.TestCase):
    def make(self, cfg, jobs, rams):
        env = DispEnv()
        self.addCleanup(env.restore)
        rep = FakeReports(rams)
        d = env.install(cfg, jobs, rep)
        return env, d, rep

    def _reps(self, rams):
        return {n: {"at": time.time() + 5, "ram": r, "worker_alive": True, "jobs": {}, "pending": []}
                for n, r in rams.items()}

    def test_70_equal_load_ties_rotate_round_robin_between_workers(self):
        cfg = make_cfg(DEV2)
        env, d, rep = self.make(cfg, [mkjob("j1")], {"nuc2": 50, "nuc3": 50})
        d.reports = self._reps({"nuc2": 50, "nuc3": 50})
        j1 = d.jobs["j1"]
        first = d.pick(cfg, j1)
        self.assertIn(first, ("nuc2", "nuc3"))
        d.last_launch[first] = time.time()
        second = d.pick(cfg, j1)
        self.assertNotEqual(second, first, "equal-load picks must rotate between NUC2 and NUC3")
        d.last_launch[second] = time.time() + 0.01
        third = d.pick(cfg, j1)
        self.assertEqual(third, first, "round robin must rotate back to the first worker")

    def test_71_missing_ram_reading_skips_device_without_crashing(self):
        cfg = make_cfg(DEV2)
        env, d, rep = self.make(cfg, [mkjob("j1")], {"nuc2": 50, "nuc3": 50})

        def malformed_report(name, dev):
            r = {"at": time.time() + 5, "worker_alive": True, "jobs": {}, "pending": []}
            if name == "nuc3":
                r["ram"] = 50
            return r  # nuc2 report has no ram field

        env.patch("report", malformed_report)
        d.reports = {n: malformed_report(n, {}) for n in ("nuc2", "nuc3")}
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        self.assertEqual(d.pick(cfg, d.jobs["j1"]), "nuc3")
        d.tick()
        self.assertEqual([j["device"] for j in env.running()], ["nuc3"])

    def test_72_nan_and_garbled_ram_never_pass_the_92_gate(self):
        cfg = make_cfg(DEV2)
        env, d, rep = self.make(cfg, [], {"nuc2": 50, "nuc3": 50})
        for bad in (float("nan"), float("-inf"), "n/a", None):
            d.reports = self._reps({"nuc2": bad})
            ok, why = d.can_take(cfg, "nuc2")
            self.assertFalse(ok, "ram=%r must not pass the 92%% gate" % (bad,))

    def test_73_forbidden_scar_acer_aliases_refused(self):
        devices = {"x": {"ssh": "scar.lan", "max_jobs": None},
                   "y": {"ssh": "otherbox", "hostname": "Acer", "max_jobs": None},
                   "z": {"ssh": "scar-pc", "max_jobs": None},
                   "u1": {"ssh": "user@scar", "max_jobs": None},
                   "u2": {"ssh": "admin@acer.lan", "max_jobs": None},
                   "nuc2": {"ssh": "simworker", "max_jobs": None}}
        cfg = make_cfg(devices)
        env, d, rep = self.make(cfg, [], {"nuc2": 50})
        d.reports = self._reps({"x": 10, "y": 10, "z": 10, "u1": 10, "u2": 10, "nuc2": 50})
        for n in ("x", "y", "z", "u1", "u2"):
            ok, why = d.can_take(cfg, n)
            self.assertFalse(ok, n)
            self.assertEqual(why, "forbidden device")
        # user@host and user@host.lan forms are caught on the device key too.
        for alias in ("user@scar", "user@scar.lan", "admin@acer", "admin@acer.lan"):
            self.assertTrue(disp.is_forbidden(alias), alias)
            ok, why = d.can_take(cfg, alias)
            self.assertFalse(ok, alias)
            self.assertEqual(why, "forbidden device")
        self.assertFalse(disp.is_forbidden("user@nuc2"))

    def test_74_refresh_reports_never_contacts_forbidden_devices(self):
        devices = copy.deepcopy(disp.DEFAULT_CFG["devices"])
        cfg = make_cfg(devices)
        env, d, rep = self.make(cfg, [], {n: 50 for n in devices})
        d.tick()
        self.assertNotIn("scar", rep.calls)
        self.assertNotIn("acer", rep.calls)
        self.assertIn("nuc2", rep.calls)
        self.assertIn("nuc3", rep.calls)

    def test_75_refresh_reports_filters_explicit_names_list(self):
        devices = {"machineA": {"ssh": "user@acer.lan", "max_jobs": None},
                   "machineB": {"ssh": "nuc2", "max_jobs": None},
                   "machineC": {"ssh": "scar.lan", "max_jobs": None}}
        cfg = make_cfg(devices)
        env, d, rep = self.make(cfg, [], {"machineA": 50, "machineB": 50, "machineC": 50})
        got = d.refresh_reports(cfg, ["machineA", "machineB"])
        self.assertNotIn("machineA", rep.calls,
                         "explicitly passed forbidden name must never reach report()")
        self.assertEqual(rep.calls, ["machineB"])
        self.assertEqual([n for n, _ in got], ["machineB"])
        got2 = d.refresh_reports(cfg, ["machineC", "machineB"])
        self.assertNotIn("machineC", rep.calls)
        self.assertEqual(rep.calls, ["machineB", "machineB"])
        self.assertEqual([n for n, _ in got2], ["machineB"])


class TestPR23OneAtATimeHardening(unittest.TestCase):
    """PR #23 rebase: default one-at-a-time dispatch, short wait loop and live config re-read on top of
    main's dispatcher. Boss Dec 26 rule: never sit queued, dispatch one at a time as room opens, no avoid
    mark (no avoid lock of any kind)."""

    def make(self, cfg, jobs, rams, at_offset=1.0):
        env = DispEnv()
        self.addCleanup(env.restore)
        rep = FakeReports(rams, at_offset=at_offset)
        d = env.install(cfg, jobs, rep)
        return env, d, rep

    def test_80_projected_ram_over_gate_does_not_block_the_first_piece(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=0)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(6)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 60})
        d.tick()
        self.assertGreaterEqual(len(env.running("nuc2")), 1, "only the live reading gates, never a pending projection")
        self.assertGreaterEqual(len(env.running("nuc3")), 1)

    def test_81_wait_loop_dispatches_the_moment_memory_frees_in_same_tick(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=2.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": [95, 50, 50, 50, 50], "nuc3": 95})
        t0 = time.monotonic()
        d.tick()
        self.assertEqual(len(env.running()), 1, "wait loop must launch once live RAM drops under 92%")
        self.assertLess(time.monotonic() - t0, 2.0)

    def test_82_one_piece_at_a_time_stops_when_memory_rises_again(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, batch_launch=False,
                       dispatch_wait_s=0.01, dispatch_wait_max_s=0.05)
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": [60, 94, 94, 94, 94, 94]})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 1, "one piece launches, then the fresh 94% reading stops the rest")
        self.assertEqual(len(env.queued()), 2)
        rep.rams["nuc2"] = [60, 94]
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 2, "next tick sends exactly one more")
        self.assertEqual(len(env.queued()), 1)

    def test_83_no_wait_loop_when_every_worker_is_offline(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=5.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        env.patch("report", lambda name, dev: None)
        t0 = time.time()
        d.tick()
        self.assertLess(time.time() - t0, 1.0, "no short wait when no worker is reachable")
        self.assertEqual(len(env.queued()), 1)

    def test_84_zero_wait_s_does_not_spin_until_deadline(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0, dispatch_wait_max_s=5.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        t0 = time.time()
        d.tick()
        self.assertLess(time.time() - t0, 1.0, "wait_s=0 must return without spinning")
        self.assertEqual(len(env.queued()), 1)
        self.assertLessEqual(rep.calls.count("nuc2"), 2, "no hot refresh loop")

    def test_85_no_wait_loop_when_workers_are_at_max_jobs_cap(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": 1},
                        "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": 1}}, batch_launch=False,
                       dispatch_wait_s=0.01, dispatch_wait_max_s=5.0)
        jobs = [mkjob("j1", queued_at=1000)]
        for i, dev in enumerate(("nuc2", "nuc3")):
            r = mkjob("r%d" % i, queued_at=1)
            r.update({"state": "running", "device": dev, "key": "k%d" % i,
                      "started": time.time(), "last_progress": time.time()})
            jobs.append(r)
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        t0 = time.time()
        d.tick()
        self.assertLess(time.time() - t0, 1.0, "at max_jobs cap there is nothing to wait for")
        self.assertEqual(len(env.queued()), 1)
        self.assertEqual(len(env.running()), 2)

    def test_86_wait_loop_stops_when_stop_file_appears_mid_wait(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=2.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        calls = {"n": 0}

        def report_and_stop(name, dev):
            calls["n"] += 1
            if calls["n"] >= 3:
                (env.tmp / "base" / "STOP").write_text("stop", encoding="utf-8")
            return {"worker_alive": True, "ram": 95 if calls["n"] <= 2 else 50,
                    "at": time.time(), "pending": []}

        env.patch("report", report_and_stop)
        t0 = time.time()
        d.tick()
        self.assertEqual(len(env.running()), 0, "no launch after STOP appears during the wait")
        self.assertEqual(len(env.queued()), 1)
        self.assertLess(time.time() - t0, 1.0, "STOP ends the wait loop at once")

    def test_87_wait_loop_stops_when_enabled_flips_false_mid_wait(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=2.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        calls = {"rep": 0, "off": False}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if calls["off"]:
                c2["enabled"] = False
            return c2

        def report_and_flip(name, dev):
            calls["rep"] += 1
            if calls["rep"] >= 3:
                calls["off"] = True
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("cfg", cfg_live)
        env.patch("report", report_and_flip)
        t0 = time.time()
        d.tick()
        self.assertEqual(len(env.running()), 0, "enabled:false mid-wait must stop the launch even when RAM frees")
        self.assertEqual(len(env.queued()), 1)
        self.assertLess(time.time() - t0, 1.0, "kill switch ends the wait at once")

    def test_88_wait_loop_stops_when_paused_appears_mid_wait(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=2.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        calls = {"n": 0}

        def report_and_pause(name, dev):
            calls["n"] += 1
            if calls["n"] >= 3:
                (env.tmp / "base" / "PAUSED").write_text("pause", encoding="utf-8")
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("report", report_and_pause)
        d.tick()
        self.assertEqual(len(env.running()), 0, "no launch after PAUSED appears during the wait")
        self.assertEqual(len(env.queued()), 1)

    def test_89_failed_launch_is_not_retried_in_a_tight_loop(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=0.5)
        jobs = [mkjob("j1", queued_at=1000), mkjob("j2", queued_at=1001)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        calls = {"n": 0}

        def fail_launch(self_, c, j, name):
            calls["n"] += 1
            return False

        with mock.patch.object(disp.D, "launch", fail_launch):
            t0 = time.time()
            d.tick()
        self.assertLess(time.time() - t0, 0.4, "all launches failed -> return without waiting the deadline")
        self.assertEqual(calls["n"], 2, "each job tried once per tick, no tight retry loop")
        self.assertEqual(len(env.queued()), 2)
        self.assertEqual(len(env.running()), 0)

    def test_90_bad_numeric_config_values_fall_back(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s="junk", dispatch_wait_max_s=None)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        d.tick()
        self.assertEqual(len(env.running()), 1, "bad numeric config falls back to defaults")
        self.assertEqual(disp._num(float("inf"), 5), 5.0, "non-finite values fall back")
        self.assertEqual(disp._num("Infinity", 5), 5.0)

    def test_91_device_removed_mid_wait_is_not_launched_on(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=0.3)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        calls = {"nuc3": 0, "removed": False}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if calls["removed"]:
                c2["devices"].pop("nuc3", None)
            return c2

        def report_and_remove(name, dev):
            if name == "nuc3":
                calls["nuc3"] += 1
                if calls["nuc3"] >= 2:
                    calls["removed"] = True
                    return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("cfg", cfg_live)
        env.patch("report", report_and_remove)
        d.tick()
        self.assertEqual(len(env.running("nuc3")), 0, "removed device must not launch")
        self.assertEqual(len(env.running("nuc2")), 0, "remaining device is still at 95%")
        self.assertEqual(len(env.queued()), 1)

    def test_92_removed_device_and_disabled_other_no_launch(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=0.3)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        calls = {"nuc3": 0, "switched": False}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if calls["switched"]:
                c2["devices"].pop("nuc3", None)
                c2["devices"]["nuc2"]["disabled"] = True
            return c2

        def report_and_switch(name, dev):
            if name == "nuc3":
                calls["nuc3"] += 1
                if calls["nuc3"] >= 2:
                    calls["switched"] = True
            ram = 50 if calls["switched"] else 95
            return {"worker_alive": True, "ram": ram, "at": time.time(), "pending": []}

        env.patch("cfg", cfg_live)
        env.patch("report", report_and_switch)
        d.tick()
        self.assertEqual(len(env.running("nuc3")), 0, "removed device must not launch")
        self.assertEqual(len(env.running("nuc2")), 0, "disabled device must not launch")
        self.assertEqual(len(env.queued()), 1)

    def test_93_wait_loop_rereads_worker_whose_report_was_dropped_by_failed_push(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=1.0)
        jobs = [mkjob("j1", queued_at=1000), mkjob("j2", queued_at=1001)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 95})
        state = {"failed_once": False}

        def flaky_push(name, dev, key, src):
            env.pushes.append((name, key))
            if name == "nuc2" and not state["failed_once"]:
                state["failed_once"] = True
                return False
            return True

        env.patch("push_brief", flaky_push)
        t0 = time.time()
        d.tick()
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(len(env.running("nuc2")), 1, "second piece must launch once nuc2 is re-read")
        self.assertEqual(len(env.queued()), 1, "j1 failed this tick and waits for the next tick")
        self.assertEqual([n for n, _ in env.pushes].count("nuc2"), 2)


    def test_94_offline_worker_is_not_repolled_on_every_wait_pass(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=0.2)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95})
        calls = {"nuc2": 0, "nuc3": 0}

        def report_offline(name, dev):
            calls[name] += 1
            if name == "nuc3":
                return None
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("report", report_offline)
        d.tick()
        self.assertEqual(calls["nuc3"], 1, "an offline worker is read once, then skipped for the rest of the wait")
        self.assertGreater(calls["nuc2"], 1, "the alive but full worker is still re-read while waiting")
        self.assertEqual(len(env.queued()), 1)

    def test_95_single_worker_whose_first_push_fails_still_launches_next_piece_in_same_tick(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}, batch_launch=False,
                       dispatch_wait_s=0.01, dispatch_wait_max_s=1.0)
        jobs = [mkjob("j1", queued_at=1000), mkjob("j2", queued_at=1001)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        state = {"failed_once": False}

        def flaky_push(name, dev, key, src):
            env.pushes.append((name, key))
            if not state["failed_once"]:
                state["failed_once"] = True
                return False
            return True

        env.patch("push_brief", flaky_push)
        t0 = time.time()
        d.tick()
        self.assertLess(time.time() - t0, 1.0)
        self.assertEqual(len(env.running("nuc2")), 1, "the next piece launches in the same tick after the one dropped report is re-read")
        self.assertEqual(len(env.queued()), 1, "only the piece whose push failed waits for the next tick")
        self.assertEqual([n for n, _ in env.pushes].count("nuc2"), 2)

    def test_96_slow_midwait_report_does_not_stall_past_wait_deadline(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=0.3)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        calls = {"n": 0}

        def report_slow(name, dev):
            calls["n"] += 1
            if calls["n"] > 2:
                time.sleep(1.0)
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("report", report_slow)
        t0 = time.time()
        d.tick()
        self.assertLess(time.time() - t0, 0.9, "a slow mid-wait reply must not stall the tick past the wait deadline")
        self.assertEqual(len(env.running()), 0, "a late reply is discarded, not used to launch")
        self.assertEqual(len(env.queued()), 1)

    def test_97_batch_launch_stops_when_enabled_flips_false_mid_wait(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=2.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        calls = {"rep": 0, "off": False}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if calls["off"]:
                c2["enabled"] = False
            return c2

        def report_and_flip(name, dev):
            calls["rep"] += 1
            if calls["rep"] >= 3:
                calls["off"] = True
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("cfg", cfg_live)
        env.patch("report", report_and_flip)
        t0 = time.time()
        d.tick()
        self.assertLess(time.time() - t0, 1.2, "batch wait must stop as soon as enabled flips false")
        self.assertEqual(len(env.running()), 0, "no batch launch after enabled:false")
        self.assertEqual(len(env.queued()), 1)

    def test_98_batch_launch_stops_when_stop_file_appears_before_launch(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=2.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        orig_pick = disp.D._pick_in_batch

        def pick_and_stop(self_, c, j, extra):
            (env.tmp / "base" / "STOP").write_text("stop", encoding="utf-8")
            return orig_pick(self_, c, j, extra)

        with mock.patch.object(disp.D, "_pick_in_batch", pick_and_stop):
            d.tick()
        self.assertEqual(len(env.running()), 0, "STOP appearing before the batch launch must stop it")
        self.assertEqual(len(env.queued()), 1)
        self.assertEqual(env.pushes, [])

    def test_99_batch_launch_rebuilds_assignments_on_fresh_config_removed_device(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=0.2)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 50})
        state = {"removed": False}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if state["removed"]:
                c2["devices"].pop("nuc3", None)
            return c2

        orig_pick = disp.D._pick_in_batch

        def pick_and_remove(self_, c, j, extra):
            name = orig_pick(self_, c, j, extra)
            state["removed"] = True
            return name

        env.patch("cfg", cfg_live)
        with mock.patch.object(disp.D, "_pick_in_batch", pick_and_remove):
            d.tick()
        self.assertEqual(len(env.running()), 0, "removed device must not be launched on")
        self.assertEqual(env.pushes, [])
        self.assertEqual(len(env.queued()), 1)

    def test_100_batch_launch_cfg_read_failure_fails_closed(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=0.5)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        state = {"calls": 0, "broken": False}

        def cfg_live():
            if state["broken"]:
                raise RuntimeError("config.json unreadable")
            return copy.deepcopy(cfg)

        def report_and_break(name, dev):
            state["calls"] += 1
            if state["calls"] >= 3:
                state["broken"] = True
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("cfg", cfg_live)
        env.patch("report", report_and_break)
        d.tick()
        self.assertEqual(len(env.running()), 0, "an unreadable live config must not fall back to stale config")
        self.assertEqual(len(env.queued()), 1)

    def test_101_one_at_a_time_cfg_read_failure_fails_closed(self):
        cfg = make_cfg(DEV2, batch_launch=False, dispatch_wait_s=0.01, dispatch_wait_max_s=0.5)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        state = {"calls": 0, "broken": False}

        def cfg_live():
            if state["broken"]:
                raise RuntimeError("config.json unreadable")
            return copy.deepcopy(cfg)

        def report_and_break(name, dev):
            state["calls"] += 1
            if state["calls"] >= 3:
                state["broken"] = True
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("cfg", cfg_live)
        env.patch("report", report_and_break)
        d.tick()
        self.assertEqual(len(env.running()), 0, "an unreadable live config must not fall back to stale config")
        self.assertEqual(len(env.queued()), 1)

    def test_102_bounded_read_marks_timed_out_worker_down_and_is_single_flight(self):
        cfg = make_cfg(DEV2, batch_launch=False)
        env, d, rep = self.make(cfg, [], {"nuc2": 50, "nuc3": 95})
        state = {"nuc2": 0}

        def slow_report(name, dev):
            if name == "nuc2":
                state["nuc2"] += 1
                time.sleep(0.5)
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("report", slow_report)
        d.refresh_reports(cfg, only_alive=True, wait_candidates=True, timeout_s=0.05)
        self.assertIn("nuc2", d.down_since, "a timed-out worker lands in down_since")
        self.assertEqual(state["nuc2"], 1)
        # A second wait pass skips the timed-out worker (only_alive) and does not start another read.
        d.refresh_reports(cfg, only_alive=True, wait_candidates=True, timeout_s=0.05)
        self.assertEqual(state["nuc2"], 1, "timed-out worker is not re-read on the next wait pass")
        # Even with down_since cleared, single-flight blocks a second read while the first is in flight.
        d.down_since.clear()
        d.refresh_reports(cfg, only_alive=True, wait_candidates=True, timeout_s=0.05)
        self.assertEqual(state["nuc2"], 1, "no second bounded read while the first is still in flight")
        time.sleep(0.6)
        self.assertNotIn("nuc2", getattr(d, "_inflight_reads", set()), "in-flight mark clears when the read ends")
        # Recovery: a worker marked down is cleared by the next successful unbounded read.
        def fast_report(name, dev):
            return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}

        d.down_since["nuc2"] = time.time()
        env.patch("report", fast_report)
        d.refresh_reports(cfg)
        self.assertNotIn("nuc2", d.down_since, "a successful read clears the down mark")
        d.jobs["j9"] = mkjob("j9", queued_at=2000)
        d.dispatch_ready(cfg, live_cfg_from_file=False)
        self.assertEqual(len(env.running("nuc2")), 1, "recovered worker takes the next piece")

    def test_103_batch_launch_keeps_waiting_after_device_removed_and_launches_on_other_worker(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=1.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 50})
        state = {"removed": False, "read": 0}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if state["removed"]:
                c2["devices"].pop("nuc3", None)
            return c2

        orig_pick = disp.D._pick_in_batch

        def pick_and_remove(self_, c, j, extra):
            name = orig_pick(self_, c, j, extra)
            state["removed"] = True
            return name

        def report_and_free(name, dev):
            state["read"] += 1
            if name == "nuc2" and state["removed"] and state["read"] >= 3:
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95 if name == "nuc2" else 50, "at": time.time(), "pending": []}

        env.patch("cfg", cfg_live)
        env.patch("report", report_and_free)
        with mock.patch.object(disp.D, "_pick_in_batch", pick_and_remove):
            d.tick()
        self.assertEqual(len(env.running("nuc2")), 1, "j1 launches on nuc2 in the same tick once room opens")
        self.assertEqual(len(env.queued()), 0)

    def test_104_batch_launch_turned_off_mid_wait_is_honored(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=2.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 95, "nuc3": 95})
        state = {"calls": 0, "batch_off": False}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if state["batch_off"]:
                c2["batch_launch"] = False
            return c2

        def report_and_off(name, dev):
            state["calls"] += 1
            if state["calls"] >= 3:
                state["batch_off"] = True
                return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}
            return {"worker_alive": True, "ram": 95, "at": time.time(), "pending": []}

        env.patch("cfg", cfg_live)
        env.patch("report", report_and_off)
        t0 = time.time()
        d.tick()
        self.assertLess(time.time() - t0, 1.2, "batch wait stops as soon as batch_launch flips false")
        self.assertEqual(len(env.running()), 0, "an old-mode batch must not launch after the flag flips")
        self.assertEqual(len(env.queued()), 1)
        # Next tick runs the one-at-a-time default and launches the single piece.
        d.tick()
        self.assertEqual(len(env.running()), 1)
        self.assertEqual(len(env.queued()), 0)

    def test_105_batch_launch_turned_off_before_launch_is_honored(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=1.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        state = {"off": False}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if state["off"]:
                c2["batch_launch"] = False
            return c2

        orig_pick = disp.D._pick_in_batch

        def pick_and_off(self_, c, j, extra):
            name = orig_pick(self_, c, j, extra)
            state["off"] = True
            return name

        env.patch("cfg", cfg_live)
        with mock.patch.object(disp.D, "_pick_in_batch", pick_and_off):
            d.tick()
        self.assertEqual(len(env.running()), 0, "batch_launch false before launch must stop this pass")
        self.assertEqual(env.pushes, [])
        self.assertEqual(len(env.queued()), 1)

    def test_107_batch_launch_aborts_when_stop_appears_during_second_assignment_pass(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=1.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        state = {"picks": 0, "launched": 0}
        orig_pick = disp.D._pick_in_batch

        def pick_and_stop_second_pass(self_, c, j, extra):
            state["picks"] += 1
            name = orig_pick(self_, c, j, extra)
            if state["picks"] == 2:
                # STOP appears during the second assignment rebuild, after the first recheck.
                (env.tmp / "base" / "STOP").write_text("stop", encoding="utf-8")
            return name

        def counting_launch_batch(self_, c, assignments):
            state["launched"] += 1
            return 0

        with mock.patch.object(disp.D, "_pick_in_batch", pick_and_stop_second_pass), \
                mock.patch.object(disp.D, "launch_batch", counting_launch_batch):
            d.tick()
        self.assertEqual(state["picks"], 2, "the second assignment pass ran before the launch check")
        self.assertEqual(state["launched"], 0, "launch_batch must never be called after STOP in the second pass")
        self.assertEqual(env.pushes, [])
        self.assertEqual(len(env.running()), 0)
        self.assertEqual(len(env.queued()), 1)

    def test_108_batch_launch_aborts_when_config_changes_during_second_assignment_pass(self):
        cfg = make_cfg(DEV2, batch_launch=True, dispatch_wait_s=0.01, dispatch_wait_max_s=1.0)
        jobs = [mkjob("j1", queued_at=1000)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50, "nuc3": 50})
        state = {"picks": 0, "removed": False}

        def cfg_live():
            c2 = copy.deepcopy(cfg)
            if state["removed"]:
                c2["devices"].pop("nuc3", None)
            return c2

        orig_pick = disp.D._pick_in_batch

        def pick_and_change_second_pass(self_, c, j, extra):
            state["picks"] += 1
            name = orig_pick(self_, c, j, extra)
            if state["picks"] == 2:
                # Config changes during the second assignment rebuild, after the first recheck.
                state["removed"] = True
            return name

        env.patch("cfg", cfg_live)
        with mock.patch.object(disp.D, "_pick_in_batch", pick_and_change_second_pass):
            d.tick()
        self.assertEqual(state["picks"], 2, "the second assignment pass ran before the launch check")
        self.assertEqual(env.pushes, [], "a config change during the second pass must abort before launch_batch")
        self.assertEqual(len(env.running()), 0)
        self.assertEqual(len(env.queued()), 1)

    def test_106_bounded_read_marks_raising_device_down_without_skipping_others(self):
        cfg = make_cfg(DEV2, batch_launch=False)
        env, d, rep = self.make(cfg, [], {"nuc2": 50, "nuc3": 95})

        def mixed_report(name, dev):
            if name == "nuc3":
                raise RuntimeError("report blew up")
            time.sleep(0.5)
            return {"worker_alive": True, "ram": 50, "at": time.time(), "pending": []}

        env.patch("report", mixed_report)
        got = d.refresh_reports(cfg, only_alive=True, wait_candidates=True, timeout_s=0.05)
        self.assertEqual(got, [], "a raising report is logged and not applied")
        self.assertIn("nuc2", d.down_since, "the timed-out device is still marked down")
        self.assertIn("nuc3", d.down_since, "the raising device is marked down too")


# ======================================================================================
# Head guard fix round 1 (reviewer note 1): local:true is head, user@ and :port forms
# are normalised for both the head guard and the Scar/Acer guard
# ======================================================================================
class TestHeadLocalAndHostNormalizer(unittest.TestCase):
    def make(self, cfg, jobs, rams):
        env = DispEnv()
        self.addCleanup(env.restore)
        rep = FakeReports(rams)
        d = env.install(cfg, jobs, rep)
        return env, d, rep

    def test_01_local_true_under_any_key_is_head_and_never_takes_jobs(self):
        devices = {"box7": {"local": True, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "max_jobs": None}}
        cfg = make_cfg(devices, batch_launch=False, dispatch_wait_max_s=0.1)
        env, d, rep = self.make(cfg, [mkjob("j1")], {"box7": 10, "nuc2": 50})
        self.assertTrue(d.is_head("box7", devices["box7"]))
        self.assertTrue(d.is_head("box7", {"local": "true"}))
        self.assertFalse(d.is_head("box7", {"local": False}))
        ok, why = d.can_take(cfg, "box7")
        self.assertFalse(ok)
        self.assertEqual(why, "head device (NUC 1 never takes jobs)")
        d.tick()
        self.assertEqual(env.running("box7"), [], "a local:true device must never run a dispatched job")
        self.assertEqual(len(env.running("nuc2")), 1)

    def test_02_user_at_and_port_forms_of_head_are_head(self):
        forms = ["user@nuc1", "admin@nuc-1.lan", "nuc1:22", "user@nuc1:2222", "NUC 1",
                 "nuc_1:22", "nuc-1.lan.", "head:22", "root@NUC-1:2200"]
        for n in forms:
            self.assertTrue(disp.D.is_head(None, "workerx", {"ssh": n}), n)
            self.assertTrue(disp.D.is_head(None, "workerx", {"hostname": n}), n)
            self.assertTrue(disp.D.is_head(None, n, {}), n)
        for n in ["nuc2", "user@nuc2", "nuc2:22", "nuc10:22", "nuc-10", "nuc-10:22"]:
            self.assertFalse(disp.D.is_head(None, n, {}), n)
            self.assertFalse(disp.D.is_head(None, "n", {"ssh": n}), n)

    def test_03_device_with_head_ssh_alias_in_port_form_takes_no_job(self):
        devices = {"workerx": {"ssh": "user@nuc1:22", "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "max_jobs": None}}
        cfg = make_cfg(devices, batch_launch=False, dispatch_wait_max_s=0.1)
        env, d, rep = self.make(cfg, [mkjob("j1")], {"workerx": 10, "nuc2": 50})
        d.reports = {n: rep(n, devices[n]) for n in devices}
        self.assertTrue(d.is_head("workerx", devices["workerx"]))
        ok, why = d.can_take(cfg, "workerx")
        self.assertFalse(ok)
        self.assertEqual(why, "head device (NUC 1 never takes jobs)")
        self.assertEqual(d.pick(cfg, d.jobs["j1"]), "nuc2")

    def test_04_forbidden_scar_acer_user_and_port_forms(self):
        bad = ["user@scar:22", "scar:22", "admin@acer.lan:2222", "acer:22", "SCAR.LAN.:22", "u@scar-pc:2200"]
        for n in bad:
            self.assertTrue(disp.is_forbidden(n), n)
            self.assertTrue(disp.is_forbidden("x", {"ssh": n}), n)
        for n in ["user@nuc2:22", "nuc2:22", "nuc3:22"]:
            self.assertFalse(disp.is_forbidden(n), n)
        devices = {"w1": {"ssh": "user@scar:22", "max_jobs": None},
                   "w2": {"hostname": "acer:22", "max_jobs": None},
                   "nuc2": {"ssh": "user@nuc2:22", "max_jobs": None}}
        cfg = make_cfg(devices, batch_launch=False, dispatch_wait_max_s=0.1)
        env, d, rep = self.make(cfg, [], {"w1": 10, "w2": 10, "nuc2": 50})
        d.reports = {n: rep(n, devices[n]) for n in devices}
        for n in ("w1", "w2"):
            ok, why = d.can_take(cfg, n)
            self.assertFalse(ok, n)
            self.assertEqual(why, "forbidden device")
        self.assertTrue(d.can_take(cfg, "nuc2")[0], "user@nuc2:22 is a worker, not forbidden or head")


class TestSupersedeOnlyOlder(unittest.TestCase):
    def test_older_retry_never_cancels_newer_sibling_work(self):
        devices = {"nuc2": {"ssh": "nuc2", "max_jobs": None}}
        cfg = make_cfg(devices, batch_launch=False, dispatch_wait_max_s=0.1)
        old = {"id": "j-old", "title": "Snake Rush", "game": "snake-rush", "state": "queued", "queued_at": 100}
        retry = {"id": "j-retry", "title": "Snake Rush (retry)", "game": "snake-rush", "state": "queued", "queued_at": 200}
        newer = {"id": "j-new", "title": "Snake Rush - packaging", "game": "snake-rush", "state": "queued", "queued_at": 300}
        env = DispEnv()
        self.addCleanup(env.restore)
        d = env.install(cfg, [old, retry, newer], FakeReports({"nuc2": 50}))
        cancelled = []
        d.cancel_job = lambda c, j, state, reason, notify=True: cancelled.append(j["id"])
        d.supersede_older(cfg, retry)
        self.assertEqual(cancelled, ["j-old"],
                         "only jobs queued before the retry may be superseded; newer sibling work stays")


if __name__ == "__main__":
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)