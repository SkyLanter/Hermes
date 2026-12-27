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
  F.   short poll, no settle wait, fresh RAM reading after each launch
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
import time
import unittest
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
    c.update(kw)
    return c


def mkjob(jid, diff="hard", queued_at=None):
    return {"id": jid, "title": jid, "difficulty": diff, "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
            "game": jid, "history": [], "attempts": []}


DEV2 = {"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None},
        "nuc3": {"local": True, "ram_gate_pct": 92, "max_jobs": None}}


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

    def test_23_several_jobs_run_concurrently_on_one_worker_with_fresh_readings(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(5)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 5, "one worker takes several jobs in one tick when RAM allows")
        self.assertGreaterEqual(rep.calls.count("nuc2"), 6, "RAM re-read after every launch (1 top + 5)")
        self.assertLess(time.time() - min(j["started"] for j in env.running()), 5)

    def test_24_ram_gate_92_is_a_hard_ceiling_even_if_config_is_higher(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 99, "max_jobs": None},
                        "nuc3": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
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
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
        env, d, _ = self.make(cfg, [], {"nuc2": 50})
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 92.0, "worker_alive": True, "jobs": {}, "pending": []}
        ok, _why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        d.reports["nuc2"]["ram"] = 92.1
        self.assertFalse(d.can_take(cfg, "nuc2")[0])
        d.reports["nuc2"]["ram"] = 91.9
        self.assertTrue(d.can_take(cfg, "nuc2")[0])

    def test_26_lower_config_gate_is_ignored_only_the_92_gate_applies(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 80, "max_jobs": None}})
        env, d, _ = self.make(cfg, [mkjob("j1")], {"nuc2": 85})
        d.tick()
        self.assertEqual(len(env.running()), 1, "only the 92% gate decides room; a lower config gate is ignored")
        self.assertEqual(len(env.queued()), 0)
        self.assertTrue(d.can_take(cfg, "nuc2")[0])

    def test_27_ram_spike_read_after_a_launch_stops_further_launches_in_same_tick(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(4)]
        # top-of-tick reading 50%, then after the first launch the worker reads 93% (ceilings holds)
        env, d, rep = self.make(cfg, jobs, {"nuc2": [50, 93, 93, 93, 93]})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 1, "must stop launching once the fresh reading is at 93%")
        self.assertEqual(len(env.queued()), 3)

    def test_28_job_cap_14_per_worker_hard_ceiling(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": 99}})
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(18)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 14, "15th job must be refused even with config max_jobs 99")
        self.assertEqual(len(env.queued()), 4)
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        self.assertIn("max_jobs 14", why)

    def test_29_job_cap_null_config_still_caps_at_14(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(16)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 14)
        self.assertEqual(len(env.queued()), 2)

    def test_30_lower_config_job_cap_is_respected(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": 3}})
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(6)]
        env, d, rep = self.make(cfg, jobs, {"nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 3)
        self.assertEqual(len(env.queued()), 3)

    # ---- E. Scar and Acer never chosen ----
    def test_31_scar_and_acer_refused_by_can_take_even_when_healthy(self):
        cfg = make_cfg({"scar": {"ssh": "scar", "ram_gate_pct": 85, "max_jobs": None},
                        "acer": {"ssh": "acer", "ram_gate_pct": 85, "max_jobs": None},
                        "nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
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
                        "nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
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
                        "nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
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
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
        env, d, rep = self.make(cfg, [mkjob("j1")], {"nuc2": 50})
        t0 = time.time()
        d.tick()
        self.assertEqual(len(env.running()), 1)
        self.assertLess(time.time() - t0, 2.0, "no settle sleep before the first launch")
        self.assertEqual(d.jobs["j1"]["device"], "nuc2")

    def test_38_back_to_back_ticks_launch_next_job_without_20s_settle_wait(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}}, settle_s=20)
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
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None},
                        "nuc3": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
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
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None},
                        "nuc3": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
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
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
        env, d, rep = self.make(cfg, [mkjob("j1")], {"nuc2": 50})
        d.tick()
        d.tick()
        d.tick()
        self.assertEqual(len(env.pushes), 1, "a running job leaves the queued pool at once")
        self.assertEqual(d.jobs["j1"]["attempt"], 1)

    def test_43_two_queued_briefs_with_distinct_stems_get_distinct_ids_and_both_launch(self):
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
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
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None, "ram_reserve_gb": 2}})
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
        self.assertTrue(d.pending_holds(j),
                        "latest attempt for the key is running, so the pending hold applies")
        j["attempts"][-1]["state"] = "failed"
        self.assertFalse(d.pending_holds(j),
                         "terminal latest attempt is dead evidence, not a hold")
        d.reports = {"nuc2": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {},
                              "pending": "xk1x"},
                     "nuc3": {"at": time.time() + 5, "ram": 50, "worker_alive": True, "jobs": {}, "pending": []}}
        j["attempts"][-1]["state"] = "running"
        d.collect(cfg)
        self.assertEqual(j["state"], "queued",
                         "non-list pending string containing the key is ignored by the list guard, guard requeues")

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
        cfg = make_cfg({"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None}})
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(5)]
        # top of tick 50, then after launch 1 -> 60, launch 2 -> 70, launch 3 -> 93 (stop)
        env, d, rep = self.make(cfg, jobs, {"nuc2": [50, 60, 70, 93, 93, 93]})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 3, "keeps spawning until the fresh post-launch read hits 92%")
        self.assertEqual(len(env.queued()), 2)
        self.assertGreaterEqual(rep.calls.count("nuc2"), 4, "one RAM read after every launch")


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
        devices = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None},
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
        devices = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}
        running2 = mkjob("r2"); running2.update({"state": "running", "device": "nuc2"})
        running3 = mkjob("r3"); running3.update({"state": "running", "device": "nuc3"})
        j = mkjob("j1")
        env, d, cfg, _ = self.make(devices, jobs=[running2, running3, j], rams={"nuc": 5, "nuc2": 50, "nuc3": 50})
        self.assertEqual(d.pick(cfg, j), "nuc2", "must pick the least-loaded worker, never the idle head")

    def test_48_pick_returns_none_when_only_head_has_room(self):
        devices = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": 1},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": 1}}
        runs = []
        for i, dev in enumerate(("nuc2", "nuc3")):
            r = mkjob("full%d" % i); r.update({"state": "running", "device": dev}); runs.append(r)
        j = mkjob("j1")
        env, d, cfg, _ = self.make(devices, jobs=runs + [j], rams={"nuc": 5, "nuc2": 50, "nuc3": 50})
        self.assertIsNone(d.pick(cfg, j), "when both workers are full the job waits; it is never sent to NUC 1")

    def test_49_pick_skips_head_listed_as_primary_and_uses_worker(self):
        devices = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None},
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
        devices = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None},
                   "nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None}}
        jobs = [mkjob("j%d" % i, queued_at=1000 + i) for i in range(3)]
        env, d, cfg, rep = self.make(devices, jobs=jobs, rams={"nuc": 5, "nuc2": 50})
        d.tick()
        self.assertEqual(len(env.running("nuc")), 0, "the head device must never run a dispatched job")
        self.assertEqual(len(env.running("nuc2")), 3)
        self.assertTrue(all(p[0] == "nuc2" for p in env.pushes))

    def test_51_direct_launch_on_head_is_refused(self):
        devices = {"nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": None},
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

    def test_59_disabled_device_with_running_job_is_still_collected(self):
        devices = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "k1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 5,
                  "attempts": [{"key": "k1", "state": "running"}]})
        env, d, cfg, rep = self.make(devices, [j], {"nuc2": 50, "nuc3": 50})

        def fake_pull(name, dev, key, dest):
            dest.mkdir(parents=True, exist_ok=True)
            (dest / "output.txt").write_text("finished output", encoding="utf-8")
            return True

        env.patch("pull_results", fake_pull)
        cfg["devices"]["nuc2"]["disabled"] = True
        rep.calls.clear()
        d.refresh_reports(cfg)
        self.assertIn("nuc2", rep.calls, "disabled device with a running job must still be probed")
        self.assertIn("nuc2", d.reports)
        self.assertFalse(d.can_take(cfg, "nuc2")[0], "a disabled device still takes no new work")
        d.reports["nuc2"]["jobs"] = {"k1": {"state": "done", "exit": 0}}
        d.collect(cfg)
        self.assertEqual(j["state"], "done", "collect() finishes the running job on a disabled device")
        rep.calls.clear()
        d.refresh_reports(cfg)
        self.assertNotIn("nuc2", rep.calls, "disabled device with no running jobs is not probed")

    def test_60_removed_or_malformed_device_requeues_and_tick_survives(self):
        devices = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}
        j = mkjob("j1")
        j.update({"state": "running", "device": "gone", "key": "k1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 5,
                  "attempts": [{"key": "k1", "state": "running"}]})
        env, d, cfg, rep = self.make(devices, [j], {"nuc2": 50, "nuc3": 50})
        d.down_since = {}
        d.collect(cfg)
        self.assertIn("gone", d.down_since, "a device missing from config starts the offline clock once")
        first = d.down_since["gone"]
        d.collect(cfg)
        self.assertEqual(d.down_since["gone"], first, "the offline clock must not restart every tick")
        d.down_since["gone"] = time.time() - 600
        d.collect(cfg)
        self.assertEqual(j["state"], "queued", "running job on a removed device requeues after offline_requeue_s")
        cfg["devices"]["bad"] = None
        cfg["devices"]["str"] = "nuc2"
        ok, why = d.can_take(cfg, "bad")
        self.assertFalse(ok)
        ok, why = d.can_take(cfg, "str")
        self.assertFalse(ok)
        cfg["devices"]["nossh"] = {}
        self.assertIsNone(env.orig["report"]("nossh", {"ram_gate_pct": 92}),
                          "report() with no ssh target must return None, not raise KeyError")
        d.reports["nossh"] = {"at": time.time() + 5, "ram": 5, "worker_alive": True, "jobs": {}}
        d.refresh_reports(cfg)
        self.assertNotIn("nossh", d.reports, "a no-ssh device loses any stale report")
        self.assertIn("nossh", d.down_since)
        self.assertFalse(d.can_take(cfg, "nossh")[0], "a no-ssh dict device is malformed for can_take")
        disp.pull_results("nossh", {"ram_gate_pct": 92}, "k1", env.tmp / "nodest")
        self.assertFalse((env.tmp / "nodest").exists(), "pull_results() with no ssh target does nothing")
        d.tick()  # a malformed device entry must not crash the tick

    def test_61_removed_device_with_stale_running_report_requeues(self):
        devices = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
                   "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc3", "key": "k1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 5,
                  "attempts": [{"key": "k1", "state": "running"}]})
        env, d, cfg, rep = self.make(devices, [j], {"nuc2": 50, "nuc3": 50})
        d.down_since = {}
        d.reports["nuc3"]["jobs"] = {"k1": {"state": "running"}}
        del cfg["devices"]["nuc3"]
        d.refresh_reports(cfg)
        self.assertNotIn("nuc3", d.reports, "removed device loses its stale report")
        self.assertIn("nuc3", d.down_since)
        d.down_since["nuc3"] = time.time() - 600
        d.collect(cfg)
        self.assertEqual(j["state"], "queued", "running job on a removed device requeues after offline_requeue_s")
        # stale report says failed while router thinks it is running: collect must not raise
        j.update({"state": "running", "device": "nuc3", "key": "k2", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 5,
                  "attempts": [{"key": "k2", "state": "running"}]})
        d.reports["nuc3"] = {"at": time.time() + 5, "ram": 50, "worker_alive": True,
                             "jobs": {"k2": {"state": "failed", "exit": 1}}}
        d.refresh_reports(cfg)
        self.assertNotIn("nuc3", d.reports)
        d.collect(cfg)  # no KeyError from pull_results on a removed/empty device entry


if __name__ == "__main__":
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)