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
import base64
import copy
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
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
    norm = {}
    for name, dev in devices.items():
        dev = copy.deepcopy(dev)
        # Test fixtures model NUC 2 / NUC 3 workers as local; production workers use ssh. Local
        # devices are refused by the dispatcher (they would run on the head NUC 1), so give the
        # two worker names an ssh target here.
        if dev.get("local") and name in ("nuc2", "nuc3"):
            dev.pop("local", None)
            dev.setdefault("ssh", name)
        norm[name] = dev
    c["devices"] = norm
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
        d.pending_confirm_since = {}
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


    # ---- H. worker utilization: live RAM, 92% gate + 1.2 GB real-free reserve, stale marks/pending ----
    def test_45_default_worker_gates_are_all_92_and_reserve_is_1p2_gb(self):
        for n in ("nuc2", "nuc3"):
            self.assertEqual(disp.DEFAULT_CFG["devices"][n]["ram_gate_pct"], 92)
        self.assertEqual(disp.RAM_GATE_MAX, 92.0)
        self.assertEqual(disp.RAM_RESERVE_MIN_GB, 1.2)
        self.assertFalse(hasattr(disp, "RAM_RESERVE_GB"))
        self.assertFalse(hasattr(disp, "RAM_RESERVE_MB"))

    def test_46_real_free_above_1p2_gb_launches_and_config_reserve_is_ignored(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None, "ram_reserve_gb": 2}})
        env, d, rep = self.make(cfg, [mkjob("j1")], {"nuc2": 91.5})
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 91.5, "worker_alive": True, "jobs": {}, "pending": [],
                               "mem_free_gb": 1.9, "ram_total_gb": 24.0}}
        d.dispatch_ready(cfg)
        self.assertEqual(len(env.running()), 1, "1.9 GB free at 91.5% RAM still launches (2 GB config reserve ignored)")

    def _rep(self, ram, **kw):
        r = {"at": time.time() + 5, "ram": ram, "worker_alive": True, "jobs": {}, "pending": []}
        r.update(kw)
        return r

    def test_46a_real_ram_gate_boundary_at_91_9_92_0_and_92_1_with_free_memory(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [], {"nuc2": 50})
        for ram, ok in ((91.8, True), (91.9, True), (92.0, False), (92.1, False)):
            d.reports["nuc2"] = self._rep(ram, mem_free_gb=8.0, ram_total_gb=32.0)
            self.assertIs(d.can_take(cfg, "nuc2")[0], ok, "ram=%s must be %s at the 92%% gate" % (ram, ok))
        d.reports["nuc2"] = self._rep(91.9, mem_free_gb=8.0, ram_total_gb=32.0)
        ok, why = d.can_take(cfg, "nuc2")
        self.assertTrue(ok, why)
        d.reports["nuc2"] = self._rep(92.0, mem_free_gb=8.0, ram_total_gb=32.0)
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        self.assertIn("92", why)

    def test_46b_real_free_reserve_boundary_at_exactly_1p2_gb(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [], {"nuc2": 50})
        for free, ok in ((1.21, True), (1.2, True), (1.1999, False), (1.19, False), (0.5, False), (0.0, False)):
            d.reports["nuc2"] = self._rep(91.5, mem_free_gb=free, ram_total_gb=32.0)
            self.assertIs(d.can_take(cfg, "nuc2")[0], ok, "free=%s GB must be %s at the 1.2 GB reserve" % (free, ok))
        d.reports["nuc2"] = self._rep(91.5, mem_free_gb=1.1999, ram_total_gb=32.0)
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        self.assertIn("1.2", why)

    def test_46c_free_memory_derived_from_ram_total_and_live_percent(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [], {"nuc2": 50})
        # 16 GB total at 91.9% used => 1.296 GB free (allowed); 16 GB at 92.0% is refused by the gate.
        d.reports["nuc2"] = self._rep(91.9, ram_total_gb=16.0)
        self.assertTrue(d.can_take(cfg, "nuc2")[0])
        self.assertAlmostEqual(disp.ram_free_gb(d.reports["nuc2"]), 16.0 * 0.081, places=6)
        # total so large that free memory at 92% is well above 1.2 GB still refuses at 92.0%.
        d.reports["nuc2"] = self._rep(92.0, ram_total_gb=64.0)
        self.assertFalse(d.can_take(cfg, "nuc2")[0])
        # 2 GB total at 40% used => 1.2 GB free exactly (allowed); at 40.5% => 1.19 GB (refused).
        d.reports["nuc2"] = self._rep(40.0, ram_total_gb=2.0)
        self.assertTrue(d.can_take(cfg, "nuc2")[0])
        d.reports["nuc2"] = self._rep(40.5, ram_total_gb=2.0)
        self.assertFalse(d.can_take(cfg, "nuc2")[0])

    def test_46d_garbled_or_nan_free_memory_fails_closed_and_missing_falls_back_to_percent(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [], {"nuc2": 50})
        for bad in ("nan", "inf", "garbage", -1.0, float("nan"), float("inf"), 0):
            d.reports["nuc2"] = self._rep(50.0, mem_free_gb=bad)
            if bad == 0:
                # 0 GB free is a real reading below the 1.2 GB reserve, never allowed.
                self.assertFalse(d.can_take(cfg, "nuc2")[0], "0 GB free must be refused")
            else:
                self.assertFalse(d.can_take(cfg, "nuc2")[0], "garbled mem_free_gb %r must fail closed" % (bad,))
        d.reports["nuc2"] = self._rep(50.0, ram_total_gb="nan")
        self.assertFalse(d.can_take(cfg, "nuc2")[0], "garbled ram_total_gb must fail closed")
        # Older worker reports with only ram% keep the 92% gate and no free-memory reserve.
        d.reports["nuc2"] = self._rep(91.9)
        self.assertTrue(d.can_take(cfg, "nuc2")[0])
        d.reports["nuc2"] = self._rep(92.0)
        self.assertFalse(d.can_take(cfg, "nuc2")[0])

    def test_46e_low_free_memory_blocks_a_batch_launch_and_keeps_jobs_queued(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
                        "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [mkjob("j1"), mkjob("j2")], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": self._rep(70.0, mem_free_gb=1.19, ram_total_gb=32.0),
                     "nuc3": self._rep(70.0, mem_free_gb=1.20, ram_total_gb=32.0)}
        d.dispatch_ready(cfg)
        self.assertEqual(len(env.running("nuc2")), 0, "1.19 GB free is below the 1.2 GB reserve")
        self.assertEqual(len(env.running("nuc3")), 2, "1.20 GB free is exactly at the reserve floor")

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

    def test_51d_pending_stuck_after_worker_confirm_requeues(self):
        cfg = make_cfg(DEV2)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 600})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {},
                              "pending": ["j1__a1"]},
                     "nuc3": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}}
        d.pending_confirm_since["j1"] = time.time() - disp.PENDING_CONFIRM_S - 5
        fresh = {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {},
                 "pending": ["j1__a1"], "hostname": "nuc2"}
        with mock.patch.object(disp, "report", return_value=fresh) as rep:
            d.collect(cfg)
        self.assertEqual(rep.call_count, 1, "worker is asked once with a fresh report before requeue")
        self.assertEqual(j["state"], "queued",
                         "pending with no job entry after worker confirm is requeued, never held forever")

    def test_51e_pending_confirm_with_job_entry_keeps_running(self):
        cfg = make_cfg(DEV2)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 600})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {},
                              "pending": ["j1__a1"]},
                     "nuc3": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}}
        d.pending_confirm_since["j1"] = time.time() - disp.PENDING_CONFIRM_S - 5
        fresh = {"at": time.time() + 5, "ram": 50, "worker_alive": True,
                 "jobs": {"j1__a1": {"state": "running", "last_activity": time.time()}},
                 "pending": [], "hostname": "nuc2"}
        with mock.patch.object(disp, "report", return_value=fresh) as rep:
            d.collect(cfg)
        self.assertEqual(rep.call_count, 1)
        self.assertEqual(j["state"], "running", "a confirmed job entry keeps the job running")

    def test_51f_pending_confirm_unreachable_worker_keeps_running(self):
        cfg = make_cfg(DEV2)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 600})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {},
                              "pending": ["j1__a1"]},
                     "nuc3": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}}
        d.pending_confirm_since["j1"] = time.time() - disp.PENDING_CONFIRM_S - 5
        with mock.patch.object(disp, "report", return_value=None) as rep:
            d.collect(cfg)
        self.assertEqual(rep.call_count, 1)
        self.assertEqual(j["state"], "running", "no confirm reply means no requeue")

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

        def fake_kill(name, dev, pid):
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


    def test_56_forbidden_aliases_by_name_ssh_or_hostname_are_refused(self):
        devices = {
            "fast": {"ssh": "scar.lan", "ram_gate_pct": 92, "max_jobs": None},
            "quick": {"ssh": "acer-pc", "ram_gate_pct": 92, "max_jobs": None},
            "other": {"ssh": "host", "hostname": "Scar.LAN", "ram_gate_pct": 92, "max_jobs": None},
            "scar-2": {"ssh": "x", "ram_gate_pct": 92, "max_jobs": None},
            "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
        }
        env, d, cfg, _ = self.make(devices)
        for name in ("fast", "quick", "other", "scar-2"):
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok, "%s is a Scar/Acer alias and must be refused" % name)
            self.assertIn("forbidden", why)
            self.assertFalse(d.launch(cfg, mkjob("j_" + name), name))
        self.assertTrue(d.can_take(cfg, "nuc2")[0])

    def test_57_selectable_local_device_is_refused(self):
        devices = {"fast": {"local": True, "ram_gate_pct": 92, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        j = mkjob("j1")
        env, d, cfg, _ = self.make(devices, jobs=[j], rams={"fast": 5, "nuc2": 50})
        ok, why = d.can_take(cfg, "fast")
        self.assertFalse(ok, "a local device runs on the head NUC 1 and must never take a job")
        self.assertIn("local", why)
        self.assertEqual(d.pick(cfg, j), "nuc2")
        self.assertFalse(d.launch(cfg, j, "fast"))
        self.assertEqual(env.pushes, [])

    def test_58_tick_never_probes_forbidden_head_or_local_devices(self):
        env = DispEnv(); self.addCleanup(env.restore)
        devices = copy.deepcopy(disp.DEFAULT_CFG["devices"])
        devices["fast"] = {"local": True, "ram_gate_pct": 92, "max_jobs": None}
        cfg = make_cfg(devices)
        rep = FakeReports({n: 50 for n in devices})
        d = env.install(cfg, [], rep)
        d.tick()
        self.assertEqual(set(rep.calls), {"nuc2", "nuc3"},
                         "tick must never probe nuc, scar, acer or a local device")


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
        self.assertIn("local", why)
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
                   "nuc2": {"ssh": "user@nuc2", "max_jobs": None}}
        cfg = make_cfg(devices, batch_launch=False, dispatch_wait_max_s=0.1)
        env, d, rep = self.make(cfg, [], {"w1": 10, "w2": 10, "nuc2": 50})
        d.reports = {n: rep(n, devices[n]) for n in devices}
        for n in ("w1", "w2"):
            ok, why = d.can_take(cfg, n)
            self.assertFalse(ok, n)
            self.assertEqual(why, "forbidden device")
        self.assertTrue(d.can_take(cfg, "nuc2")[0], "user@nuc2 is a worker, not forbidden or head; port-form ssh targets stay refused as malformed by has_remote_ssh")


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


class TestConfigSanitize(unittest.TestCase):
    def make(self, devices, jobs=None, rams=None):
        cfg = make_cfg(devices)
        env = DispEnv(); self.addCleanup(env.restore)
        rep = FakeReports(rams or {n: 50 for n in devices})
        d = env.install(cfg, jobs or [], rep)
        d.reports = {n: {"at": time.time() + 5, "ram": (rams or {}).get(n, 50), "worker_alive": True,
                         "jobs": {}, "pending": [], "hostname": n} for n in devices}
        return env, d, cfg, rep

    def test_59_hard_ceilings_clamped_and_review_window_valid(self):
        c = copy.deepcopy(disp.DEFAULT_CFG)
        c["devices"] = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 99, "max_jobs": 99},
                        "nuc3": {"ssh": "nuc3", "ram_gate_pct": "abc", "max_jobs": "x"},
                        "nuc4": {"ssh": "nuc4", "ram_gate_pct": -5, "max_jobs": -3}}
        c["review"] = {"min_loops": 5, "max_loops": 2}
        out = disp.sanitize_cfg(c)
        self.assertEqual(out["devices"]["nuc2"]["ram_gate_pct"], disp.RAM_GATE_MAX)
        self.assertEqual(out["devices"]["nuc2"]["max_jobs"], disp.MAX_JOBS_PER_DEVICE)
        self.assertEqual(out["devices"]["nuc3"]["ram_gate_pct"], 0.0, "non-numeric gate fails closed")
        self.assertEqual(out["devices"]["nuc3"]["max_jobs"], 0, "non-numeric cap fails closed to zero")
        self.assertEqual(out["devices"]["nuc4"]["ram_gate_pct"], 0.0)
        self.assertEqual(out["devices"]["nuc4"]["max_jobs"], 0)
        self.assertEqual(out["review"]["min_loops"], 5)
        self.assertEqual(out["review"]["max_loops"], 2, "configured max_loops 2 is kept, never raised")

    def test_60_default_review_config_can_pass_five_loops(self):
        rv = disp.DEFAULT_CFG["review"]
        self.assertEqual(rv["min_loops"], 5)
        self.assertGreaterEqual(rv["max_loops"], rv["min_loops"])

    def test_61_remote_report_wraps_powershell_explicitly(self):
        args = disp.remote_report_args({"ssh": "nuc2"})
        self.assertEqual(args[-2], "nuc2")
        self.assertTrue(args[-1].startswith("powershell -NoProfile -EncodedCommand "))
        script = base64.b64decode(args[-1].split()[-1]).decode("utf-16-le")
        self.assertIn("--report", script)
        with self.assertRaises(ValueError):
            disp.remote_report_args({"local": True})

    def test_62_forbidden_aliases_strip_user_port_brackets_and_dot(self):
        for host in ("user@scar", "scar:22", "user@scar.example.com:22", "[scar]", "acer.lan.",
                     "USER@ACER-PC:2222", "scar 2", "scar_2"):
            self.assertTrue(disp.is_forbidden_alias(host), host)
        for host in ("nuc2", "user@nuc2:22", "nuc3.lan", "worker-1"):
            self.assertFalse(disp.is_forbidden_alias(host), host)

    def test_63_report_and_push_refuse_forbidden_and_head_targets(self):
        calls = []
        orig_run, orig_exe = disp.run, disp.sys.executable
        try:
            disp.run = lambda cmd, timeout=40, inp=None: (calls.append(list(cmd)) or (0, "", ""))
            self.assertIsNone(disp.report("fast", {"ssh": "user@scar:22"}))
            self.assertIsNone(disp.report("nuc", {"local": True, "head": True}))
            self.assertFalse(disp.push_brief("fast", {"ssh": "acer"}, "k1", "src"))
            self.assertFalse(disp.push_brief("nuc1", {"ssh": "nuc1"}, "k2", "src"))
            self.assertEqual(calls, [], "no ssh/local command may run for forbidden or head devices")
        finally:
            disp.run, disp.sys.executable = orig_run, orig_exe

    def test_64_launch_refuses_unknown_or_malformed_device_entry(self):
        env = DispEnv(); self.addCleanup(env.restore)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        cfg["devices"]["broken"] = None
        d = env.install(cfg, [mkjob("j1")], FakeReports({"nuc2": 50}))
        j = d.jobs["j1"]
        self.assertFalse(d.launch(cfg, j, "broken"))
        self.assertFalse(d.launch(cfg, j, "missing"))
        self.assertEqual(env.pushes, [])
        self.assertEqual(j["state"], "queued")

    def test_65_sanitize_rejects_non_finite_and_zero_or_negative_limits(self):
        c = copy.deepcopy(disp.DEFAULT_CFG)
        c["devices"] = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": float("inf"), "max_jobs": 0},
                        "nuc3": {"ssh": "nuc3", "ram_gate_pct": float("nan"), "max_jobs": -7}}
        c["review"] = {"min_loops": 5, "max_loops": 0}
        out = disp.sanitize_cfg(c)
        self.assertEqual(out["devices"]["nuc2"]["ram_gate_pct"], 0.0)
        self.assertEqual(out["devices"]["nuc2"]["max_jobs"], 0)
        self.assertEqual(out["devices"]["nuc3"]["ram_gate_pct"], 0.0)
        self.assertEqual(out["devices"]["nuc3"]["max_jobs"], 0)
        self.assertEqual((out["review"]["min_loops"], out["review"]["max_loops"]), (5, 0))

    def test_66_non_head_local_device_unreachable_by_report_and_push(self):
        self.assertIsNone(disp.report("fast", {"local": True}))
        self.assertFalse(disp.push_brief("fast", {"local": True}, "k", "src"))

    def test_67_review_gate_config_can_only_be_tightened(self):
        for rv_in, exp in (
            ({"min_loops": 0, "max_loops": 0}, (5, 0)),
            ({"min_loops": 3, "max_loops": 5}, (5, 5)),
            ({"min_loops": 1, "max_loops": 1}, (5, 1)),
            ({"min_loops": 5, "max_loops": 2}, (5, 2)),
            ({"min_loops": 10, "max_loops": 5}, (10, 5)),
            ({"min_loops": 5.9, "max_loops": 9.9, "pass_score": 9.1}, (6, 9)),
            ({"min_loops": 7, "max_loops": 9, "pass_score": 9}, (7, 9)),
        ):
            c = copy.deepcopy(disp.DEFAULT_CFG)
            c["review"] = dict(rv_in)
            out = disp.sanitize_cfg(c)["review"]
            self.assertEqual((out["min_loops"], out["max_loops"]), exp, rv_in)
        for rv_in in ({"enabled": False}, {"mode": "none"}, {"pass_score": 0}, {"pass_score": "abc"},
                      {"min_loops": float("inf"), "max_loops": 5}):
            c = copy.deepcopy(disp.DEFAULT_CFG)
            c["review"] = dict(rv_in)
            out = disp.sanitize_cfg(c)["review"]
            self.assertTrue(out["enabled"], rv_in)
            self.assertEqual(out["mode"], "hermes-self", rv_in)
            self.assertGreaterEqual(out["pass_score"], 9, rv_in)
            self.assertGreaterEqual(out["min_loops"], 5, rv_in)
        for bad in (False, None, [], "off", 0):
            c = copy.deepcopy(disp.DEFAULT_CFG)
            c["review"] = bad
            out = disp.sanitize_cfg(c)["review"]
            self.assertEqual((out["enabled"], out["mode"], out["pass_score"], out["min_loops"], out["max_loops"]),
                             (True, "hermes-self", 9, 5, 5), bad)
        cs = copy.deepcopy(disp.DEFAULT_CFG)
        cs["devices"] = ["bad"]
        self.assertEqual(disp.sanitize_cfg(cs)["devices"], {})

    def test_68_loopback_and_ipv6_local_hosts_are_refused_as_head(self):
        devices = {
            "lh": {"ssh": "localhost", "ram_gate_pct": 92, "max_jobs": None},
            "v4": {"ssh": "127.0.0.1", "ram_gate_pct": 92, "max_jobs": None},
            "v6": {"ssh": "::1", "ram_gate_pct": 92, "max_jobs": None},
            "v6p": {"ssh": "[::1]:22", "ram_gate_pct": 92, "max_jobs": None},
            "ulh": {"ssh": "user@localhost:22", "ram_gate_pct": 92, "max_jobs": None},
            "hostlh": {"ssh": "box", "hostname": "localhost", "ram_gate_pct": 92, "max_jobs": None},
            "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
        }
        env, d, cfg, _ = self.make(devices)
        for name in ("lh", "v4", "v6", "v6p", "ulh", "hostlh"):
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok, "%s is localhost/loopback and must be refused" % name)
            self.assertIn("head", why)
            self.assertTrue(disp.is_head_device(name, devices[name]),
                            "%s must be treated as the head NUC 1" % name)
        self.assertTrue(d.can_take(cfg, "nuc2")[0])
        self.assertEqual(disp.ssh_host("[::1]:22"), "::1")
        self.assertEqual(disp.ssh_host("user@scar:22"), "scar")
        for h in ("localhost", "localhost:22", "user@localhost", "127.0.0.1", "127.0.0.2",
                  "0.0.0.0", "::1", "[::1]:22", "::0001", "0::1", "0:0:0:0:0:0:0:1",
                  "::ffff:127.0.0.1", "::ffff:127.0.0.2"):
            self.assertTrue(disp.is_head_device("box", {"ssh": h}), h)
        for h in ("nuc2", "nuc3", "10.0.0.5", "192.168.1.20"):
            self.assertFalse(disp.is_head_device("box", {"ssh": h}), h)

    def test_69_launch_and_pick_refuse_loopback_device(self):
        devices = {"lh": {"ssh": "localhost", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        j = mkjob("j1")
        env, d, cfg, _ = self.make(devices, jobs=[j], rams={"lh": 5, "nuc2": 50})
        self.assertEqual(d.pick(cfg, j), "nuc2")
        self.assertFalse(d.launch(cfg, j, "lh"))
        self.assertEqual(env.pushes, [])

    def test_70_can_take_refuses_malformed_non_dict_device_entry(self):
        env = DispEnv(); self.addCleanup(env.restore)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        cfg["devices"]["bad"] = "yes"
        cfg["devices"]["none"] = None
        d = env.install(cfg, [], FakeReports({"nuc2": 50}))
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}}}
        for name in ("bad", "none"):
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok, "malformed device entry %r must be refused" % name)
        ok, why = d.can_take(cfg, "nuc2")
        self.assertTrue(ok, why)

    def test_71_non_canonical_loopback_and_localhost_aliases_refused_as_head(self):
        for h in ("127.1", "127.0.1", "127.000.000.001", "2130706433", "0x7f000001",
                  "foo.localhost", "box.localhost", "ip6-loopback"):
            self.assertTrue(disp.is_head_device("box", {"ssh": h}), h)
        devices = {
            "sh": {"ssh": "127.1", "ram_gate_pct": 92, "max_jobs": None},
            "pad": {"ssh": "127.000.000.001", "ram_gate_pct": 92, "max_jobs": None},
            "int": {"ssh": "2130706433", "ram_gate_pct": 92, "max_jobs": None},
            "sub": {"ssh": "dev.localhost", "ram_gate_pct": 92, "max_jobs": None},
            "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
        }
        env, d, cfg, _ = self.make(devices, rams={"sh": 5, "pad": 5, "int": 5, "sub": 5, "nuc2": 50})
        for name in ("sh", "pad", "int", "sub"):
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok, "%s is a non-canonical loopback/localhost form" % name)
            self.assertIn("head", why)
        self.assertEqual(d.pick(cfg, mkjob("j1")), "nuc2")
        for h in ("nuc2", "10.0.0.5", "192.168.1.20"):
            self.assertFalse(disp.is_head_device("box", {"ssh": h}), h)

    def test_72_review_gate_high_limits_fail_closed_and_overflow_inputs_are_safe(self):
        c = copy.deepcopy(disp.DEFAULT_CFG)
        c["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 11, "min_loops": 11, "max_loops": 11}
        rv = disp.sanitize_cfg(c)["review"]
        self.assertEqual(rv["pass_score"], 11, "pass_score above 10 must not be clamped down to 10")
        self.assertEqual(rv["min_loops"], 11, "min_loops above 10 must not be clamped down to 10")
        self.assertEqual(rv["max_loops"], 10, "max_loops is capped at 10")
        self.assertGreater(rv["min_loops"], rv["max_loops"], "window stays inconsistent so the gate fails closed")
        c = copy.deepcopy(disp.DEFAULT_CFG)
        c["review"] = {"pass_score": 9.1, "min_loops": 5.1, "max_loops": 9.9}
        rv = disp.sanitize_cfg(c)["review"]
        self.assertEqual((rv["pass_score"], rv["min_loops"], rv["max_loops"]), (10, 6, 9))
        huge = 10 ** 400
        c = copy.deepcopy(disp.DEFAULT_CFG)
        c["devices"] = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": huge, "max_jobs": huge}}
        c["review"] = {"pass_score": huge, "min_loops": huge, "max_loops": huge}
        out = disp.sanitize_cfg(c)
        self.assertEqual(out["devices"]["nuc2"]["ram_gate_pct"], disp.RAM_GATE_MAX)
        self.assertEqual(out["devices"]["nuc2"]["max_jobs"], disp.MAX_JOBS_PER_DEVICE)
        self.assertEqual(out["review"]["max_loops"], 10)
        self.assertGreater(out["review"]["min_loops"], 10, "huge min_loops must stay fail-closed, not reset to 5")
        self.assertGreater(out["review"]["pass_score"], 10, "huge pass_score must stay fail-closed, not reset to 9")
        self.assertEqual(disp._strict_num(huge), huge)
        self.assertIsNone(disp._strict_num(float("inf")))

    def test_73_device_entry_without_ssh_is_refused_and_never_probed(self):
        for bad in ({}, {"ram_gate_pct": 92}, {"ssh": ""}, {"ssh": "   "}, {"ssh": None}, {"ssh": 5}):
            self.assertIsNone(disp.report("nuc2", bad), bad)
            self.assertFalse(disp.push_brief("nuc2", bad, "k", "src"), bad)
            self.assertFalse(disp.has_remote_ssh(bad), bad)
        self.assertTrue(disp.has_remote_ssh({"ssh": "nuc2"}))
        env = DispEnv(); self.addCleanup(env.restore)
        devices = {"empty": {}, "ram": {"ram_gate_pct": 92}, "blank": {"ssh": ""},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        cfg = make_cfg(devices, primary="nuc2", balance_devices=["nuc2"])
        rep = FakeReports({"nuc2": 50})
        d = env.install(cfg, [mkjob("j1")], rep)
        d.reports = {"empty": {"at": time.time() + 5, "ram": 5, "worker_alive": True, "jobs": {}},
                     "ram": {"at": time.time() + 5, "ram": 5, "worker_alive": True, "jobs": {}},
                     "blank": {"at": time.time() + 5, "ram": 5, "worker_alive": True, "jobs": {}},
                     "nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}}}
        for name in ("empty", "ram", "blank"):
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok, "%s without an ssh target must be refused" % name)
            self.assertIn("malformed", why)
            self.assertFalse(d.launch(cfg, d.jobs["j1"], name), name)
        self.assertTrue(d.can_take(cfg, "nuc2")[0])
        rep.calls.clear()
        d.refresh_reports(cfg)
        self.assertEqual(rep.calls, ["nuc2"], "malformed devices must never be probed")

    def test_74_positive_overflow_review_limits_fail_closed(self):
        for huge in (float("inf"), "1e400", "-1e400"):
            c = copy.deepcopy(disp.DEFAULT_CFG)
            c["review"] = {"pass_score": huge, "min_loops": huge, "max_loops": huge}
            rv = disp.sanitize_cfg(c)["review"]
            if huge == "-1e400":
                self.assertEqual((rv["pass_score"], rv["min_loops"]), (9, 5))
            else:
                self.assertEqual((rv["pass_score"], rv["min_loops"], rv["max_loops"]), (11, 11, 10), huge)
                self.assertGreater(rv["min_loops"], rv["max_loops"])
        for junk in ("abc", None, [], {}, float("nan")):
            c = copy.deepcopy(disp.DEFAULT_CFG)
            c["review"] = {"pass_score": junk, "min_loops": junk, "max_loops": junk}
            rv = disp.sanitize_cfg(c)["review"]
            self.assertEqual((rv["pass_score"], rv["min_loops"], rv["max_loops"]), (9, 5, 5), junk)

    def test_75_ssh_target_validation_rejects_options_and_whitespace(self):
        for bad in ({}, {"ssh": "-oProxyCommand=calc"}, {"ssh": "nuc2 -oProxyCommand=calc"},
                    {"ssh": "nuc2\tx"}, {"ssh": "nuc2\n"}, {"ssh": " nuc2"}, {"ssh": "nuc2 "},
                    {"ssh": "nuc2\x00"}, {"ssh": "nuc2;calc"}, {"ssh": "nuc2&calc"},
                    {"ssh": "nuc2|calc"}, {"ssh": "nuc2$(calc)"}, {"ssh": "nuc2`calc`"},
                    {"ssh": "nuc2>out"}, {"ssh": "nuc2'calc"}, {"ssh": 'nuc2"calc'}):
            self.assertFalse(disp.has_remote_ssh(bad), bad)
            self.assertIsNone(disp.report("nuc2", bad), bad)
            self.assertFalse(disp.push_brief("nuc2", bad, "k", "src"), bad)
        self.assertTrue(disp.has_remote_ssh({"ssh": "nuc2"}))
        self.assertTrue(disp.has_remote_ssh({"ssh": "user@nuc2"}))
        self.assertTrue(disp.has_remote_ssh({"ssh": "10.0.0.5"}))

    def test_76_push_brief_rejects_unsafe_job_keys(self):
        env = DispEnv(); self.addCleanup(env.restore)
        calls = []
        env.patch("run", lambda *a, **k: (calls.append(a) or (0, "", "")))
        for bad in ("a'b", "a;calc", "../x", "x/y", "x y", "x`y`", "", None, "a..b", "x$(y)",
                    ".", "a.", "CON", "con.txt", "NUL", "COM1", "LPT9", "aux.log"):
            self.assertFalse(disp.push_brief("nuc2", {"ssh": "nuc2"}, bad, "src"), bad)
            self.assertFalse(disp.valid_job_key(bad), bad)
        self.assertEqual(calls, [], "no scp/ssh command may run for an unsafe key")
        for good in ("20261226-190056-o-9beeb3b1b937-p1s4", "job_1.a-b", "k"):
            self.assertTrue(disp.valid_job_key(good), good)

    def test_77_remote_report_and_rename_commands_propagate_failure(self):
        args = disp.remote_report_args({"ssh": "nuc2"})
        self.assertTrue(args[-1].startswith("powershell -NoProfile -EncodedCommand "))
        cmd = base64.b64decode(args[-1].split()[-1]).decode("utf-16-le")
        self.assertIn("$ErrorActionPreference='Stop'", cmd)
        self.assertIn("exit $c", cmd)
        self.assertIn("$LASTEXITCODE", cmd)
        env = DispEnv(); self.addCleanup(env.restore)
        calls = []

        def fake_run(cmd, *a, **k):
            calls.append(cmd)
            return (0, "", "") if cmd[0] == "scp" else (1, "", "rename failed")

        env.patch("run", fake_run)
        ok = disp.push_brief("nuc2", {"ssh": "nuc2"}, "jobkey1", "src")
        self.assertFalse(ok, "a failed remote rename must make push_brief return False")
        ps_cmds = [c[-1] for c in calls if c and c[-1].startswith("powershell -NoProfile -EncodedCommand ")]
        self.assertTrue(ps_cmds, "the remote rename must be sent through powershell -EncodedCommand")
        mv = base64.b64decode(ps_cmds[0].split()[-1]).decode("utf-16-le")
        self.assertIn("Move-Item", mv)
        self.assertIn("catch { exit 1 }", mv)
        self.assertIn("$ErrorActionPreference='Stop'", mv)

    def test_78_pull_results_refuses_forbidden_head_local_and_malformed_devices(self):
        env = DispEnv(); self.addCleanup(env.restore)
        calls = []
        env.patch("run", lambda *a, **k: (calls.append(a) or (0, "", "")))
        dest = env.tmp / "collected"
        for name, dev in (("scar", {"ssh": "scar"}), ("acer", {"ssh": "acer"}),
                          ("nuc", {"local": True}), ("nuc1", {"ssh": "nuc1"}),
                          ("lh", {"ssh": "127.0.0.1"}), ("bad", "yes"), ("none", None),
                          ("empty", {}), ("opt", {"ssh": "-oProxyCommand=calc"})):
            self.assertFalse(disp.pull_results(name, dev, "jobkey1", dest), name)
        self.assertFalse(disp.pull_results("nuc2", {"ssh": "nuc2"}, "../x", dest))
        self.assertEqual(calls, [], "no scp or local copy may run for a refused device or key")
        self.assertFalse(dest.exists(), "dest must not be created for refused pulls")
        self.assertTrue(disp.pull_results("nuc2", {"ssh": "nuc2"}, "jobkey1", dest))
        # A failed scp must be reported as failure, never swallowed as True.
        env.patch("run", lambda *a, **k: (1, "", "scp: no such file"))
        self.assertFalse(disp.pull_results("nuc2", {"ssh": "nuc2"}, "jobkey1", dest))

    def test_79_negative_overflow_max_loops_clamps_to_zero_fail_closed(self):
        for neg in (float("-inf"), "-1e400"):
            c = copy.deepcopy(disp.DEFAULT_CFG)
            c["review"] = {"pass_score": 9, "min_loops": 5, "max_loops": neg}
            rv = disp.sanitize_cfg(c)["review"]
            self.assertEqual((rv["min_loops"], rv["max_loops"]), (5, 0), neg)
            self.assertGreater(rv["min_loops"], rv["max_loops"], "negative max_loops must fail closed")
            c2 = copy.deepcopy(disp.DEFAULT_CFG)
            c2["review"] = {"pass_score": neg, "min_loops": neg}
            rv2 = disp.sanitize_cfg(c2)["review"]
            self.assertEqual((rv2["pass_score"], rv2["min_loops"]), (9, 5), neg)

    def test_80_ssh_uri_targets_cannot_bypass_forbidden_and_head_guards(self):
        for uri in ("ssh://scar", "ssh://acer:22", "ssh://user@scar:22", "ssh://127.0.0.1",
                    "ssh://[::1]:22"):
            self.assertFalse(disp.has_remote_ssh({"ssh": uri}), uri)
            self.assertIsNone(disp.report("nuc2", {"ssh": uri}), uri)
            self.assertFalse(disp.push_brief("nuc2", {"ssh": uri}, "k", "src"), uri)
        for bad in ("ssh://scar", "ssh://acer:22", "ssh://user@scar:22"):
            self.assertTrue(disp.is_forbidden_alias("box", {"ssh": bad}.get("ssh")), bad)
        for loc in ("ssh://127.0.0.1", "ssh://[::1]:22", "ssh://localhost"):
            self.assertTrue(disp.is_head_device("box", {"ssh": loc}), loc)
        devices = {"uri": {"ssh": "ssh://127.0.0.1", "ram_gate_pct": 92, "max_jobs": None},
                   "scar": {"ssh": "ssh://scar", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        env, d, cfg, _ = self.make(devices, rams={"uri": 5, "scar": 5, "nuc2": 50})
        for name in ("uri", "scar"):
            ok, why = d.can_take(cfg, name)
            self.assertFalse(ok, name)
            self.assertFalse(d.launch(cfg, mkjob("j9"), name), name)
        self.assertEqual(d.pick(cfg, mkjob("j9")), "nuc2")

    def test_81_ssh_target_grammar_blocks_scp_host_confusion(self):
        for bad in ("127.0.0.1:22@nuc2", "localhost:1:2", "scar:22:33", "acer:22@nuc2",
                    "nuc2:22", "user@@nuc2", "@nuc2", "user@", "[::1]:22", "[not-ipv6]",
                    "[::1", "user@-oProxyCommand=calc", "user@-scar", "C", "nuc2\\share",
                    "a/b"):
            self.assertFalse(disp.has_remote_ssh({"ssh": bad}), bad)
            self.assertIsNone(disp.report("nuc2", {"ssh": bad}), bad)
            self.assertFalse(disp.push_brief("nuc2", {"ssh": bad}, "k", "src"), bad)
        for good in ("nuc2", "user@nuc2", "10.0.0.5", "user@10.0.0.5", "[::1]"):
            self.assertTrue(disp.has_remote_ssh({"ssh": good}), good)
        self.assertTrue(disp.is_head_device("box", {"ssh": "127.0.0.1"}))
        devices = {"conf": {"ssh": "127.0.0.1:22@nuc2", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        env, d, cfg, _ = self.make(devices, rams={"conf": 5, "nuc2": 50})
        ok, why = d.can_take(cfg, "conf")
        self.assertFalse(ok)
        self.assertIn("malformed", why)
        self.assertFalse(d.launch(cfg, mkjob("j8"), "conf"))
        self.assertEqual(d.pick(cfg, mkjob("j8")), "nuc2")

    def test_82_refused_or_malformed_device_requeues_running_job(self):
        env = DispEnv(); self.addCleanup(env.restore)
        env.patch("SHARED", env.tmp / "shared")
        (env.tmp / "shared").mkdir(parents=True, exist_ok=True)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}, offline_requeue_s=30)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "k1", "attempt": 1, "counted_attempts": 1,
                  "started": time.time() - 5, "attempts": [{"key": "k1", "state": "running"}]})
        rep = FakeReports({"nuc2": 50})
        d = env.install(cfg, [j], rep)
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}}}
        d.down_since = {}
        cfg["devices"]["nuc2"] = {"local": True}
        d.refresh_reports(cfg)
        self.assertNotIn("nuc2", d.reports, "a newly refused device must lose its stale report")
        self.assertIn("nuc2", d.down_since)
        d.down_since["nuc2"] = time.time() - 60
        d.collect(cfg)
        self.assertEqual(j["state"], "queued", "running job on a refused device times out and requeues")
        self.assertNotIn("nuc2", rep.calls)
        j.update({"state": "running", "device": "gone", "key": "k2", "attempt": 1, "counted_attempts": 1,
                  "started": time.time() - 5, "attempts": [{"key": "k2", "state": "running"}]})
        d.down_since.pop("gone", None)
        d.reports["gone"] = {"at": time.time() + 5, "ram": 5, "worker_alive": True,
                             "jobs": {"k2": {"state": "running"}}}
        d.refresh_reports(cfg)
        self.assertNotIn("gone", d.reports, "a device removed from config loses its stale report")
        self.assertIn("gone", d.down_since)
        d.collect(cfg)  # device removed from config: must not raise, starts the offline clock
        self.assertIn("gone", d.down_since)
        d.down_since["gone"] = time.time() - 60
        d.collect(cfg)
        self.assertEqual(j["state"], "queued", "running job on a removed device times out and requeues")
        j.update({"state": "running", "device": "bad", "key": "k3", "attempt": 1, "counted_attempts": 1,
                  "started": time.time() - 300, "attempts": [{"key": "k3", "state": "running"}]})
        cfg["devices"]["bad"] = "not-a-dict"
        d.reports = {"bad": {"at": time.time() + 5, "ram": 5, "worker_alive": True, "jobs": {}}}
        d.down_since["bad"] = time.time() - 60
        d.collect(cfg)  # non-dict device entry must not crash collect
        self.assertEqual(j["state"], "queued")

    def test_83_review_gate_refuses_pass_when_max_loops_below_min_loops(self):
        env = DispEnv(); self.addCleanup(env.restore)
        env.patch("SHARED", env.tmp / "shared")
        (env.tmp / "shared" / "j1").mkdir(parents=True, exist_ok=True)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        cfg["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": 2}
        j = mkjob("j1")
        j.update({"state": "needs-review", "device": "nuc2", "key": "k1", "attempts": [], "history": []})
        d = env.install(cfg, [j], FakeReports({"nuc2": 50}))
        d.self_review = lambda d_: (9.5, 5, "")
        disp.D.review(d, cfg)  # DispEnv.install replaces the d.review attribute with a no-op
        self.assertNotEqual(j["state"], "ready-for-qa", "min_loops 5 > max_loops 2 must not pass")
        self.assertEqual(j["state"], "needs-fix", "an inconsistent review window fails closed to needs-fix")
        why = (j.get("reason") or "") + (j.get("needs_fix") or {}).get("reason", "")
        self.assertIn("review window max_loops 2 < min_loops 5", why)
        review_md = (env.tmp / "shared" / "j1" / "review.md").read_text(encoding="utf-8")
        self.assertIn("Pass rule:", review_md)
        self.assertIn("min_loops <= max_loops (5/2)", review_md)
        self.assertIn("Verdict: FAIL", review_md)
        # A huge integer pass_score must not crash review() and must never pass.
        cfg2 = copy.deepcopy(cfg)
        cfg2["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 10 ** 400,
                          "min_loops": 5, "max_loops": 5}
        j.update({"state": "needs-review", "attempts": [], "history": []})
        j.pop("reason", None)
        disp.D.review(d, cfg2)
        self.assertNotEqual(j["state"], "ready-for-qa", "huge pass_score must fail closed")
        self.assertEqual(j["state"], "needs-fix")

    def test_95_review_window_absent_passes_null_or_zero_fail_closed_and_malformed_safe(self):
        env = DispEnv(); self.addCleanup(env.restore)
        env.patch("SHARED", env.tmp / "shared")
        (env.tmp / "shared" / "j1").mkdir(parents=True, exist_ok=True)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        cfg["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5}
        j = mkjob("j1")
        j.update({"state": "needs-review", "device": "nuc2", "key": "k1", "attempts": [], "history": []})
        d = env.install(cfg, [j], FakeReports({"nuc2": 50}))
        d.self_review = lambda d_: (9.5, 5, "")
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "ready-for-qa", "absent max_loops uses the shipped default 5 and passes min_loops 5")
        for okval in (None, "abc"):
            cfg2 = copy.deepcopy(cfg)
            cfg2["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": okval}
            j.update({"state": "needs-review", "attempts": [], "history": []})
            j.pop("reason", None); j.pop("needs_fix", None)
            disp.D.review(d, cfg2)
            self.assertEqual(j["state"], "ready-for-qa", "null or non-numeric max_loops %r resets to the default 5" % (okval,))
        for bad in (0, -3):
            cfg2 = copy.deepcopy(cfg)
            cfg2["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": bad}
            j.update({"state": "needs-review", "attempts": [], "history": []})
            j.pop("reason", None); j.pop("needs_fix", None)
            disp.D.review(d, cfg2)
            self.assertEqual(j["state"], "needs-fix", "explicit max_loops %r must fail closed" % (bad,))
        cfg3 = copy.deepcopy(cfg)
        cfg3["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9, "min_loops": "bad",
                          "max_loops": "worse"}
        j.update({"state": "needs-review", "attempts": [], "history": []})
        j.pop("reason", None); j.pop("needs_fix", None)
        disp.D.review(d, cfg3)
        self.assertEqual(j["state"], "ready-for-qa",
                         "malformed min/max loops reset to the shipped 5/5 defaults and never crash review")

    def test_84_kill_pid_refuses_forbidden_head_local_and_malformed_devices(self):
        env = DispEnv(); self.addCleanup(env.restore)
        calls = []
        env.patch("run", lambda *a, **k: (calls.append(a) or (0, "", "")))
        for name, dev in (("scar", {"ssh": "scar"}), ("acer", {"ssh": "acer"}),
                          ("nuc", {"local": True}), ("nuc1", {"ssh": "nuc1"}),
                          ("lh", {"ssh": "127.0.0.1"}), ("bad", "yes"), ("none", None),
                          ("empty", {}), ("opt", {"ssh": "-oProxyCommand=calc"})):
            self.assertFalse(disp.kill_pid(name, dev, 4242), name)
        self.assertEqual(calls, [], "no taskkill/ssh may run for a refused device")
        self.assertTrue(disp.kill_pid("nuc2", {"ssh": "nuc2"}, 4242))
        self.assertTrue(calls and "taskkill" in calls[0][0][-1])

    def test_85_disabled_worker_is_still_probed_and_running_job_collected(self):
        env = DispEnv(); self.addCleanup(env.restore)
        (env.tmp / "shared").mkdir(parents=True, exist_ok=True)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                        "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}})
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "k1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 5,
                  "attempts": [{"key": "k1", "state": "running"}]})
        rep = FakeReports({"nuc2": 50, "nuc3": 50})
        d = env.install(cfg, [j], rep)

        def fake_pull(name, dev, key, dest):
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "output.txt").write_text("finished output", encoding="utf-8")
            return True

        env.patch("pull_results", fake_pull)
        cfg["devices"]["nuc2"]["disabled"] = True
        rep.calls.clear()
        d.refresh_reports(cfg)
        self.assertIn("nuc2", rep.calls, "disabled remote worker must still be probed")
        self.assertIn("nuc2", d.reports, "its report must not be dropped (would duplicate the job)")
        self.assertFalse(d.can_take(cfg, "nuc2")[0], "no new work on a disabled device")
        d.reports["nuc2"]["jobs"] = {"k1": {"state": "done", "exit": 0}}
        d.collect(cfg)
        self.assertEqual(j["state"], "done", "the running job on a disabled worker is collected normally")
        rep.calls.clear()
        d.refresh_reports(cfg)
        self.assertNotIn("nuc2", rep.calls, "idle disabled worker is not probed")
        self.assertNotIn("nuc2", d.reports)

    def test_86_invalid_job_id_fails_once_and_does_not_touch_worker_reports(self):
        env = DispEnv(); self.addCleanup(env.restore)
        (env.tmp / "shared").mkdir(parents=True, exist_ok=True)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        bad = mkjob("job (1)")
        good = mkjob("jgood")
        rep = FakeReports({"nuc2": 50})
        d = env.install(cfg, [bad, good], rep)
        d.refresh_reports(cfg)
        self.assertIn("nuc2", d.reports)
        cfg["slack"]["enabled"] = True
        env.patch("notify_thread", lambda c, text, job=None: env.slacks.append(text))
        bad["notify"] = True
        env.slacks.clear()
        self.assertFalse(d.launch(cfg, bad, "nuc2"), "unsafe job id must not launch")
        self.assertEqual(bad["state"], "failed", "unsafe job id goes to a terminal state once")
        self.assertIn("nuc2", d.reports, "the healthy worker report must stay intact")
        # Contained folder id ("job (1)"): status.json on disk and a FAILED notice are written.
        disk = json.loads((env.tmp / "shared" / "job (1)" / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(disk["state"], "failed")
        self.assertEqual(disk.get("reason"), "invalid job id")
        self.assertTrue(any("FAILED" in s and "invalid job id" in s for s in env.slacks),
                        "the requester must get a FAILED notice; saw %r" % (env.slacks,))
        for bad_id in ("../x", "/tmp/x", "C:/x", "", ".", 123, None):
            jb = mkjob("tmp")
            jb["id"] = bad_id
            jb["notify"] = True
            env.slacks.clear()
            self.assertFalse(d.launch(cfg, jb, "nuc2"), bad_id)
            self.assertEqual(jb["state"], "failed", bad_id)
            self.assertIn("nuc2", d.reports, bad_id)
            self.assertTrue(any("invalid job id" in s for s in env.slacks), bad_id)
        self.assertFalse((env.tmp / "x").exists(), "an escaping id must never create files")
        esc = mkjob("tmp")
        esc["id"] = "../escape"
        esc["notify"] = True
        d.jobs["../escape"] = esc
        self.assertFalse(d.launch(cfg, esc, "nuc2"))
        self.assertEqual(esc["state"], "failed")
        saved = json.loads((env.tmp / "base" / "dispatcher-state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"]["../escape"]["state"], "failed",
                         "state is saved even when no job-dir file can be written")
        self.assertFalse((env.tmp / "escape").exists(),
                         "an escaping id must never create files or folders")
        # An orphan folder with an unsafe id is failed once on disk and never adopted again.
        od = env.tmp / "shared" / "job (2)"
        od.mkdir(parents=True, exist_ok=True)
        (od / "brief.md").write_text("title: t\n", encoding="utf-8")
        (od / "status.json").write_text('{"state": "queued", "id": "job (2)"}', encoding="utf-8")
        env.slacks.clear()
        self.assertEqual(d.adopt_orphans(cfg), [])
        st = json.loads((od / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(st["state"], "failed")
        self.assertEqual(st.get("reason"), "invalid job id")
        self.assertNotIn("job (2)", d.jobs)
        self.assertEqual(d.adopt_orphans(cfg), [], "a failed orphan is not adopted again")
        self.assertTrue(d.launch(cfg, good, "nuc2"), "the valid job behind it still launches")
        self.assertEqual(good["state"], "running")

    def test_86b_dropped_marker_and_escaping_dropped_id_never_touch_sibling_or_escape_files(self):
        env = DispEnv(); self.addCleanup(env.restore)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        (env.tmp / "shared" / "job (1)").mkdir(parents=True, exist_ok=True)
        (env.tmp / "shared" / "job (1)" / "DROPPED.md").write_text("x", encoding="utf-8")
        dropped = mkjob("job (1)")
        esc = mkjob("../dropesc")
        esc["state"] = "dropped"
        d = env.install(cfg, [dropped, esc], FakeReports({"nuc2": 50}))
        d.refresh_reports(cfg)
        cfg["slack"]["enabled"] = True
        env.patch("notify_thread", lambda c, text, job=None: env.slacks.append(text))
        self.assertFalse(d.launch(cfg, dropped, "nuc2"))
        self.assertEqual(dropped["state"], "dropped", "DROPPED.md wins over the invalid-id failure")
        disk = json.loads((env.tmp / "shared" / "job (1)" / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(disk["state"], "dropped")
        self.assertFalse(any("invalid job id" in s for s in env.slacks))
        d.jobs[esc["id"]] = esc
        self.assertFalse(d.launch(cfg, esc, "nuc2"))
        self.assertEqual(esc["state"], "dropped")
        self.assertFalse((env.tmp / "dropesc").exists(), "escaping dropped id writes no files")
        saved = json.loads((env.tmp / "base" / "dispatcher-state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"]["../dropesc"]["state"], "dropped",
                         "state is still saved for an escaping dropped id")
        self.assertEqual(env.slacks, [])

    def test_89_trailing_dot_and_reserved_ids_cannot_alias_a_sibling_folder(self):
        env = DispEnv(); self.addCleanup(env.restore)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        sib = env.tmp / "shared" / "job"
        sib.mkdir(parents=True, exist_ok=True)
        (sib / "status.json").write_text('{"state": "running", "id": "job"}', encoding="utf-8")
        j = mkjob("job.")
        j["notify"] = True
        d = env.install(cfg, [j], FakeReports({"nuc2": 50}))
        d.refresh_reports(cfg)
        env.patch("notify_thread", lambda c, text, job=None: env.slacks.append(text))
        for rid in ("job.", "CON", "nul.txt", "COM1"):
            self.assertFalse(d._safe_contained_id(rid), rid)
        self.assertFalse(d.launch(cfg, j, "nuc2"))
        self.assertEqual(j["state"], "failed")
        self.assertEqual((sib / "status.json").read_text(encoding="utf-8"),
                         '{"state": "running", "id": "job"}',
                         "the sibling folder status.json must not be overwritten")
        self.assertTrue(any("invalid job id" in s for s in env.slacks))

    def test_87_head_alias_suffixes_refused_and_out_of_range_score_cannot_pass(self):
        for h in ("nuc.lan", "nuc.local", "nuc-pc", "head.lan", "head-hq"):
            self.assertTrue(disp.is_head_device("box", {"ssh": h}), h)
            self.assertTrue(disp.has_remote_ssh({"ssh": h}), h)
        for h in ("nuc2", "nuc-2", "nuc10", "nuc-10", "nuc2.lan"):
            self.assertFalse(disp.is_head_device("box", {"ssh": h}), h)
        env = DispEnv(); self.addCleanup(env.restore)
        (env.tmp / "shared" / "j1").mkdir(parents=True, exist_ok=True)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        cfg["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9,
                         "min_loops": 5, "max_loops": 5}
        j = mkjob("j1")
        j.update({"state": "needs-review", "device": "nuc2", "key": "k1", "attempts": [], "history": []})
        d = env.install(cfg, [j], FakeReports({"nuc2": 50}))
        d.self_review = lambda d_: (11.0, 5, "")
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-fix", "a self-score of 11/10 must never pass")
        j.update({"state": "needs-review", "attempts": [], "history": []})
        j.pop("reason", None); j.pop("needs_fix", None)
        d.self_review = lambda d_: (9.0, 5, "")
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "ready-for-qa", "a normal 9/10 score still passes at pass_score 9")



    def test_88_sanitize_explicit_null_max_jobs_fails_closed_and_absent_is_unlimited(self):
        c = copy.deepcopy(disp.DEFAULT_CFG)
        c["devices"] = {"nuc2": {"ssh": "nuc2", "max_jobs": None},
                        "nuc3": {"ssh": "nuc3"},
                        "nuc4": {"ssh": "nuc4", "max_jobs": "abc"},
                        "nuc5": {"ssh": "nuc5", "max_jobs": 99}}
        out = disp.sanitize_cfg(c)["devices"]
        self.assertEqual(out["nuc2"]["max_jobs"], 0, "explicit null fails closed to 0")
        self.assertNotIn("max_jobs", out["nuc3"], "absent max_jobs stays unset (unlimited, capped at 14)")
        self.assertEqual(out["nuc4"]["max_jobs"], 0, "invalid max_jobs fails closed to 0")
        self.assertEqual(out["nuc5"]["max_jobs"], 14, "ceiling never raised above 14")
        env = DispEnv(); self.addCleanup(env.restore)
        cfg = disp.sanitize_cfg(make_cfg({"nuc2": {"ssh": "nuc2", "max_jobs": None},
                                          "nuc3": {"ssh": "nuc3"}}))
        d = env.install(cfg, [], FakeReports({"nuc2": 50, "nuc3": 50}))
        self.assertEqual(d._job_cap(cfg, "nuc2"), 0, "explicit null means no jobs through _job_cap")
        self.assertEqual(d._job_cap(cfg, "nuc3"), disp.MAX_JOBS_PER_DEVICE, "absent max_jobs caps at 14")
        # Shipped defaults must still be routable after sanitize (no self-inflicted max_jobs 0).
        clean = disp.sanitize_cfg(copy.deepcopy(disp.DEFAULT_CFG))["devices"]
        self.assertEqual(clean["nuc2"].get("max_jobs"), None)
        self.assertEqual(clean["nuc3"].get("max_jobs"), None)

    def test_89_review_mode_is_forced_to_hermes_self_and_non_dict_review_reset(self):
        for mode in ("external", "opus", "none", "", None):
            c = copy.deepcopy(disp.DEFAULT_CFG)
            c["review"] = {"enabled": False, "mode": mode, "min_loops": 1, "max_loops": 99}
            rv = disp.sanitize_cfg(c)["review"]
            self.assertEqual(rv["mode"], "hermes-self", "mode %r must be normalized" % (mode,))
            self.assertTrue(rv["enabled"])
            self.assertGreaterEqual(rv["min_loops"], 5)
            self.assertLessEqual(rv["max_loops"], 10)

    def test_90_local_device_policy_refused_by_every_helper(self):
        local = {"local": True}
        env = DispEnv(); self.addCleanup(env.restore)
        self.assertIsNone(disp.report("fast", local))
        self.assertFalse(disp.push_brief("fast", local, "k1", "src"))
        self.assertFalse(disp.pull_results("fast", local, "k1", env.tmp / "pull_dest"))
        self.assertFalse(disp.kill_pid("fast", local, 4242))
        with self.assertRaises(ValueError):
            disp.remote_report_args(local)
        cfg = make_cfg({"fast": {"local": True, "ram_gate_pct": 92, "max_jobs": None},
                        "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        d = env.install(cfg, [], FakeReports({"fast": 5, "nuc2": 50}))
        d.reports = {"fast": {"at": time.time() + 5, "ram": 5, "worker_alive": True, "jobs": {}},
                     "nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}}}
        ok, why = d.can_take(cfg, "fast")
        self.assertFalse(ok)
        self.assertIn("local", why)
        self.assertFalse(d.launch(cfg, mkjob("j1"), "fast"))


    def test_91_symlink_or_junction_job_folder_escape_fails_closed(self):
        env = DispEnv(); self.addCleanup(env.restore)
        shared = env.tmp / "shared"
        outside = env.tmp / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        link = shared / "jsym"
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                              capture_output=True, text=True)
        if made.returncode != 0:
            self.skipTest("cannot create junction on this host: %s" % (made.stderr or made.stdout))
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        j = mkjob("jsym")
        j["notify"] = True
        d = env.install(cfg, [j], FakeReports({"nuc2": 50}))
        d.refresh_reports(cfg)
        env.patch("notify_thread", lambda c, text, job=None: env.slacks.append(text))
        self.assertFalse(d._safe_contained_id("jsym"), "a junction escaping SHARED is not a safe folder")
        self.assertFalse(d.launch(cfg, j, "nuc2"), "a syntactically valid id escaping SHARED must not launch")
        self.assertEqual(j["state"], "failed")
        self.assertEqual(j.get("reason"), "invalid job id")
        self.assertFalse((outside / "status.json").exists(), "no status.json may be written outside SHARED")
        self.assertTrue(any("FAILED" in t and "invalid job id" in t for t in env.slacks))
        saved = json.loads((env.tmp / "base" / "dispatcher-state.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"]["jsym"]["state"], "failed")

    def test_92_windows_invalid_chars_and_long_ids_fail_without_job_dir(self):
        env = DispEnv(); self.addCleanup(env.restore)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        bad_ids = ["job?x", "job*x", "job<x", "job>x", "a|b", 'q"x', "tab\tx", "nul\x01x", "n" * 260]
        jobs = []
        for i, bid in enumerate(bad_ids):
            jb = mkjob("slot%d" % i)
            jb["id"] = bid
            jb["notify"] = True
            jobs.append(jb)
        d = env.install(cfg, jobs, FakeReports({"nuc2": 50}))
        d.refresh_reports(cfg)
        env.patch("notify_thread", lambda c, text, job=None: env.slacks.append(text))
        for jb in jobs:
            self.assertFalse(d._safe_contained_id(jb["id"]), repr(jb["id"])[:30])
            self.assertFalse(d.launch(cfg, jb, "nuc2"), repr(jb["id"])[:30])
            self.assertEqual(jb["state"], "failed", repr(jb["id"])[:30])
            self.assertEqual(jb.get("reason"), "invalid job id")
        shared_entries = set(os.listdir(env.tmp / "shared"))
        self.assertEqual(shared_entries, set(), "unsafe ids write no job folder: %r" % (shared_entries,))
        self.assertTrue(any("FAILED" in t and "invalid job id" in t for t in env.slacks))

    def test_93_remote_report_args_refuses_forbidden_head_and_local_targets(self):
        for dev in ({"ssh": "scar"}, {"ssh": "user@scar"}, {"hostname": "Acer"},
                    {"ssh": "nuc1"}, {"ssh": "localhost"}, {"ssh": "127.0.0.1"}, {"ssh": "nuc"},
                    {"local": True, "ssh": "nuc2"}, {"local": True, "ssh": "scar"}, {}):
            with self.assertRaises(ValueError, msg=repr(dev)):
                disp.remote_report_args(dev)
        args = disp.remote_report_args({"ssh": "nuc2"})
        self.assertEqual(args[-2], "nuc2")
        self.assertTrue(args[-1].startswith("powershell -NoProfile -EncodedCommand "))

    def test_94_inconsistent_review_window_logs_required_migration(self):
        logs = []
        env = DispEnv(); self.addCleanup(env.restore)
        env.patch("log", lambda m: logs.append(m))
        c = copy.deepcopy(disp.DEFAULT_CFG)
        c["review"] = {"enabled": True, "mode": "hermes-self", "min_loops": 5, "max_loops": 2}
        rv = disp.sanitize_cfg(c)["review"]
        self.assertEqual(rv["max_loops"], 2, "max_loops stays as configured, never raised silently")
        self.assertTrue(any("CFG-REVIEW-WINDOW" in m and "max_loops 2 < min_loops 5" in m for m in logs),
                        logs)
        logs.clear()
        c2 = copy.deepcopy(c)
        c2["review"]["max_loops"] = 5
        disp.sanitize_cfg(c2)
        self.assertEqual(logs, [], "a consistent window logs no migration warning")


    def test_96_refresh_reports_cleans_refused_and_disabled_reports_regardless_of_names(self):
        env = DispEnv(); self.addCleanup(env.restore)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                        "scar": {"ssh": "scar", "ram_gate_pct": 92, "max_jobs": None},
                        "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None, "disabled": True}})
        d = env.install(cfg, [], FakeReports({"nuc2": 50}))
        d.reports = {"scar": {"worker_alive": True, "mem_free_gb": 1.0},
                     "nuc3": {"worker_alive": True, "mem_free_gb": 1.0},
                     "nuc2": {"worker_alive": True, "mem_free_gb": 1.0}}
        d.refresh_reports(cfg, names=["nuc2"], only_alive=True)
        self.assertNotIn("scar", d.reports, "refused device report dropped even when names excludes it")
        self.assertNotIn("nuc3", d.reports, "idle disabled device report dropped even when only_alive skips it")
        self.assertIn("nuc2", d.reports)

    def test_97_adopt_orphans_skips_junction_folder_escaping_shared(self):
        env = DispEnv(); self.addCleanup(env.restore)
        shared = env.tmp / "shared"
        outside = env.tmp / "outside"
        outside.mkdir(parents=True, exist_ok=True)
        (outside / "brief.md").write_text("title: t\n", encoding="utf-8")
        (outside / "status.json").write_text('{"state": "queued", "id": "jsym"}', encoding="utf-8")
        link = shared / "jsym"
        shared.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)],
                                  capture_output=True, text=True)
            self.assertEqual(made.returncode, 0, "mklink /J failed: %s" % (made.stderr or made.stdout))
        else:
            os.symlink(outside, link, target_is_directory=True)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        d = env.install(cfg, [], FakeReports({"nuc2": 50}))
        self.assertEqual(d.adopt_orphans(cfg), [], "a junction folder escaping SHARED is never adopted")
        self.assertNotIn("jsym", d.jobs)
        self.assertEqual(json.loads((outside / "status.json").read_text(encoding="utf-8"))["state"], "queued",
                         "no status.json write may escape SHARED through the junction")
        self.assertEqual((outside / "brief.md").read_text(encoding="utf-8"), "title: t\n",
                         "brief.md outside SHARED is untouched")


    def test_98_review_direct_caller_clamps_pass_score_and_min_loops(self):
        env = DispEnv(); self.addCleanup(env.restore)
        env.patch("SHARED", env.tmp / "shared")
        (env.tmp / "shared" / "j1").mkdir(parents=True, exist_ok=True)
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}})
        cfg["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 0, "min_loops": 0, "max_loops": 5}
        j = mkjob("j1")
        j.update({"state": "needs-review", "device": "nuc2", "key": "k1", "attempts": [], "history": []})
        d = env.install(cfg, [j], FakeReports({"nuc2": 50}))
        d.self_review = lambda d_: (8.9, 1, "")
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-fix", "pass_score 0 must clamp to 9 and min_loops 0 to 5")
        review_md = (env.tmp / "shared" / "j1" / "review.md").read_text(encoding="utf-8")
        self.assertIn("self-score >= 9", review_md)
        self.assertIn("at least 5 loops", review_md)
        cfg2 = copy.deepcopy(cfg)
        cfg2["review"] = {"enabled": True, "mode": "hermes-self", "pass_score": 9.1, "min_loops": 5.1, "max_loops": 9}
        j.update({"state": "needs-review", "attempts": [], "history": []})
        j.pop("reason", None); j.pop("needs_fix", None)
        d.self_review = lambda d_: (9.5, 5, "")
        disp.D.review(d, cfg2)
        self.assertEqual(j["state"], "needs-fix", "pass_score 9.1 ceils to 10 and min_loops 5.1 ceils to 6")
        review_md = (env.tmp / "shared" / "j1" / "review.md").read_text(encoding="utf-8")
        self.assertIn("self-score >= 10", review_md)
        self.assertIn("at least 6 loops", review_md)


class TestOpus56Round1Fixes(unittest.TestCase):
    """Fixes for the Opus 5.6 round 1 findings on PR #6 (paused jobs, offline duplicate, stale output)."""

    def _env(self, jobs):
        cfg = make_cfg({"nuc2": {"ssh": "nuc2", "max_jobs": None}}, batch_launch=False, dispatch_wait_max_s=0.1)
        env = DispEnv()
        self.addCleanup(env.restore)
        d = env.install(cfg, jobs, FakeReports({"nuc2": 50}))
        return env, cfg, d

    def test_paused_job_with_done_result_finishes_during_pause(self):
        j = mkjob("j1"); j.update({"state": "running", "device": "nuc2", "key": "k1", "started": time.time()})
        env, cfg, d = self._env([j])
        (env.tmp / "base" / "PAUSED").write_text("paused", encoding="utf-8")
        src = env.tmp / "shared" / "j1"; src.mkdir(parents=True)
        (src / "output.txt").write_text("ok", encoding="utf-8")
        env.patch("pull_results", lambda name, dev, key, dest: True)
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True,
                             "jobs": {"k1": {"state": "done", "exit": 0}}, "pending": []}
        d.collect(cfg)
        self.assertEqual(j["state"], "done", "a finished result must not be stranded by a pause")

    def test_paused_job_resumes_to_queued_after_unpause(self):
        j = mkjob("j1"); j.update({"state": "paused", "device": "nuc2", "key": "k1", "paused_at": time.time()})
        env, cfg, d = self._env([j])
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}
        resumed = d.resume_paused(cfg)
        self.assertEqual(resumed, ["j1"])
        self.assertEqual(j["state"], "queued")
        self.assertNotIn("paused_at", j)

    def test_paused_job_still_running_on_worker_resumes_to_running(self):
        j = mkjob("j1"); j.update({"state": "paused", "device": "nuc2", "key": "k1"})
        env, cfg, d = self._env([j])
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True,
                             "jobs": {"k1": {"state": "running", "pid": 123}}, "pending": []}
        d.resume_paused(cfg)
        self.assertEqual(j["state"], "running")

    def test_offline_requeue_records_orphan_and_kills_it_on_reconnect(self):
        j = mkjob("j1"); j.update({"state": "running", "device": "nuc2", "key": "k1", "started": time.time() - 500})
        env, cfg, d = self._env([j])
        (env.tmp / "shared" / "j1").mkdir(parents=True)
        d.down_since["nuc2"] = time.time() - 500
        d.reports.pop("nuc2", None)
        d.collect(cfg)
        self.assertEqual(j["state"], "queued")
        self.assertEqual(j.get("orphan"), {"device": "nuc2", "key": "k1"})
        killed = []
        env.patch("kill_pid", lambda name, dev, pid: killed.append(pid) or True)
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True,
                             "jobs": {"k1": {"state": "running", "pid": 4321}}, "pending": []}
        d.collect(cfg)
        self.assertEqual(killed, [4321], "old attempt still running after reconnect must be killed")
        self.assertNotIn("orphan", j)

    def test_pull_results_clears_stale_output_when_copy_fails(self):
        env = DispEnv(); self.addCleanup(env.restore)
        env.install(make_cfg({"nuc2": {"ssh": "nuc2", "max_jobs": None}}), [], FakeReports({"nuc2": 50}))
        dest = env.tmp / "shared" / "j1"; dest.mkdir(parents=True)
        (dest / "output.txt").write_text("OLD RESULT", encoding="utf-8")
        env.patch("run", lambda *a, **k: (1, "", "scp: connection refused"))
        self.assertFalse(disp.pull_results("nuc2", {"ssh": "nuc2"}, "jobkey1", dest))
        self.assertFalse((dest / "output.txt").exists(), "stale output from an earlier attempt must be removed")


if __name__ == "__main__":
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)