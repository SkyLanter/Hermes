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
        d.avoided = {}
        d.pending_seen = {}
        d.pending_logged = set()
        d.device_failures = {}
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

    def test_48_stale_avoid_mark_expires_and_is_cleared(self):
        cfg = make_cfg(DEV2)
        env, d, _ = self.make(cfg, [mkjob("j1")], {"nuc2": 50, "nuc3": 60})
        d.avoided = {"nuc2": time.time() - 1, "nuc3": time.time() + 300}
        d.prune_avoided()
        self.assertNotIn("nuc2", d.avoided)
        self.assertIn("nuc3", d.avoided)
        self.assertFalse(d.is_avoided("nuc2"))
        d.avoided = {"nuc2": time.time() - 5}
        d.tick()
        self.assertEqual(d.jobs["j1"]["device"], "nuc2", "expired avoid mark must not divert a job")

    def test_49_soft_avoid_mark_falls_back_and_clears_on_launch(self):
        cfg = make_cfg(DEV2)
        env, d, _ = self.make(cfg, [mkjob("j1")], {"nuc2": 50, "nuc3": 95})
        d.mark_avoid("nuc2", 300, "test")
        d.tick()
        self.assertEqual(d.jobs["j1"]["device"], "nuc2", "avoided worker still used when it is the only one with room")
        self.assertNotIn("nuc2", d.avoided, "a successful launch clears the soft avoid mark")

    def test_50_single_failure_does_not_avoid_a_worker(self):
        cfg = make_cfg(DEV2)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time()})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        d.requeue(cfg, j, "exit=1")
        self.assertEqual(j["state"], "queued")
        self.assertNotIn("nuc2", d.avoided)
        self.assertFalse(d.is_avoided("nuc2"))
        d.tick()
        self.assertEqual(len(env.running()), 1, "one failure must not stop the worker taking the retry")

    def test_51_repeated_failures_only_then_soft_avoid(self):
        cfg = make_cfg(DEV2)
        env, d, _ = self.make(cfg, [], {"nuc2": 50, "nuc3": 50})
        d.note_device_failure(cfg, "nuc2", "exit=1")
        self.assertNotIn("nuc2", d.avoided)
        d.note_device_failure(cfg, "nuc2", "exit=1")
        self.assertNotIn("nuc2", d.avoided)
        d.note_device_failure(cfg, "nuc2", "exit=1")
        self.assertTrue(d.is_avoided("nuc2"))

    def _rep(self, pending, ram=50, jobs=None):
        return {"at": time.time() + 5, "ram": ram, "worker_alive": True,
                "jobs": copy.deepcopy(jobs or {}), "pending": list(pending)}

    def test_52_pending_entry_for_running_job_is_held_past_ttl_not_requeued(self):
        # Opus 5.6 review: a pending name for a still-running piece that the worker legitimately
        # holds past pending_ttl_s must NOT be requeued (that risks a duplicate dispatch).
        cfg = make_cfg(DEV2, pending_ttl_s=5)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 600})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        d.pending_seen = {("nuc2", "j1__a1"): time.time() - 600}
        d.reports = {"nuc2": self._rep(["j1__a1"]), "nuc3": self._rep([])}
        d.collect(cfg)
        self.assertEqual(j["state"], "running", "age alone must never requeue a validly held piece")
        self.assertEqual(d.live_pending("nuc2"), ["j1__a1"], "no dead evidence, so the pending name stays live")

    def test_52b_pending_entry_for_dead_piece_is_dropped_and_job_requeued(self):
        # dead_confirm_s=0: after PR #27 an exit-1 no-output report fails fast to needs-fix after the grace.
        cfg = make_cfg(DEV2, dead_confirm_s=0)
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 600})
        env, d, _ = self.make(cfg, [j], {"nuc2": 50, "nuc3": 50})
        # Worker report already shows the piece ended with an exit code: phantom pending, dead evidence.
        d.reports = {"nuc2": self._rep(["j1__a1"], jobs={"j1__a1": {"state": "failed", "exit": 1}}),
                     "nuc3": self._rep([])}
        d.collect(cfg)
        # Dead dispatch (failed, exit 1, no output) fails fast to needs-fix since PR #27 merged into main.
        self.assertEqual(j["state"], "needs-fix", "dead pending entry no longer holds the job")
        self.assertEqual(d.live_pending("nuc2"), [], "dead worker-report entry drops the pending name")

    def test_52c_pending_entry_for_finished_cancelled_or_orphan_piece_is_dropped(self):
        done = mkjob("j-done")
        done.update({"key": "k-done", "state": "done"})
        cancel = mkjob("j-cancel")
        cancel.update({"key": "k-cancel", "state": "cancelled"})
        live = mkjob("j-live")
        live.update({"key": "k-live", "state": "running", "device": "nuc2", "attempt": 1})
        env, d, _ = self.make(make_cfg(DEV2), [done, cancel, live], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": self._rep(["k-done", "k-cancel", "k-orphan", "k-live"]),
                     "nuc3": self._rep([])}
        self.assertEqual(d.live_pending("nuc2"), ["k-live"],
                         "finished, cancelled and unowned names are dropped; nothing holds on them")

    def test_52d_dead_attempt_is_dropped_but_running_retry_with_same_key_stays_protected(self):
        # Key reuse: the latest attempt with the key is the running one, so the pending name is live.
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "k1", "attempt": 2, "counted_attempts": 2,
                  "started": time.time() - 30, "attempts": [
                      {"key": "k1", "state": "failed", "exit": 1},
                      {"key": "k1", "state": "running"}]})
        env, d, _ = self.make(make_cfg(DEV2), [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": self._rep(["k1"], jobs={"k1": {"state": "failed", "exit": 1}}),
                     "nuc3": self._rep([])}
        self.assertEqual(d.live_pending("nuc2"), ["k1"], "a running retry keeps its pending protection")
        j["state"] = "queued"
        j["attempts"] = [{"key": "k1", "state": "failed", "exit": 1}]
        self.assertEqual(d.live_pending("nuc2"), [], "a queued job after a dead attempt is not held pending")

    def test_52i_dead_current_key_attempt_without_report_entry_is_stale(self):
        # A running job whose latest attempt on its current key already died is dead evidence even
        # when the worker report has no jobs entry for that key. The pending name must not hold it.
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 600,
                  "attempts": [{"key": "j1__a1", "state": "failed", "exit": 1}]})
        env, d, _ = self.make(make_cfg(DEV2), [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": self._rep(["j1__a1"], jobs={}), "nuc3": self._rep([])}
        self.assertEqual(d.live_pending("nuc2"), [],
                         "dead latest attempt on the current key drops the pending name")
        d.collect(make_cfg(DEV2))
        self.assertEqual(j["state"], "queued", "no pending hold, started past 120 s: requeued")

    def test_52j_dead_evidence_within_120s_holds_job_until_started_guard_passes(self):
        # Dead evidence drops the pending name at once, but collect still keeps the 120 s started-at
        # guard before requeuing a job the worker report has no jobs entry for.
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a1", "attempt": 1,
                  "counted_attempts": 1, "started": time.time() - 30,
                  "attempts": [{"key": "j1__a1", "state": "failed", "exit": 1}]})
        env, d, _ = self.make(make_cfg(DEV2), [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": self._rep(["j1__a1"], jobs={}), "nuc3": self._rep([])}
        self.assertEqual(d.live_pending("nuc2"), [])
        d.collect(make_cfg(DEV2))
        self.assertEqual(j["state"], "running", "started 30 s ago: the 120 s guard holds the requeue")
        j["started"] = time.time() - 600
        d.collect(make_cfg(DEV2))
        self.assertEqual(j["state"], "queued", "past the guard the dead-evidence job is requeued")

    def test_52f_can_take_and_pick_have_no_pending_projection_math(self):
        src = inspect.getsource(disp.D.can_take) + inspect.getsource(disp.D.pick)
        for banned in ("pending_pct", "projected"):
            self.assertNotIn(banned, src.lower(), "projection term %r returned to can_take/pick" % banned)
        full = Path(disp.__file__).read_text(encoding="utf-8")
        self.assertNotIn("pending_pct", full, "pending_pct projection math returned to dispatcher.py")

    def test_52g_stale_pending_name_logged_once_across_polls_and_collect(self):
        done = mkjob("j-done")
        done.update({"key": "k-done", "state": "done"})
        run = mkjob("j-run")
        run.update({"key": "k-run", "state": "running", "device": "nuc2", "attempt": 1,
                    "started": time.time() - 30})
        env, d, _ = self.make(make_cfg(DEV2), [done, run], {"nuc2": 50, "nuc3": 50})
        logs = []
        env.patch("log", logs.append)
        for _ in range(3):  # raw worker report each poll, as refresh_reports stores it unpruned
            d.reports = {"nuc2": self._rep(["k-done", "k-run", "k-done2"]), "nuc3": self._rep([])}
            d.live_pending("nuc2")
            d.collect(make_cfg(DEV2))
        drops = [x for x in logs if "PENDING-DROP" in x]
        self.assertEqual(len(drops), 2, "one PENDING-DROP per stale name, not per poll: %r" % drops)
        self.assertTrue(any("k-done " in x for x in drops) and any("k-done2 " in x for x in drops))
        self.assertEqual(d.reports["nuc2"]["pending"], ["k-done", "k-run", "k-done2"],
                         "stored report keeps the raw pending list so collect never clears the marker")

    def test_52h_old_attempt_key_pending_is_stale_while_job_retries_on_new_key(self):
        j = mkjob("j1")
        j.update({"state": "running", "device": "nuc2", "key": "j1__a2", "attempt": 2, "counted_attempts": 2,
                  "started": time.time() - 30, "attempts": [
                      {"key": "j1__a1", "state": "failed", "exit": 1},
                      {"key": "j1__a2", "state": "running"}]})
        env, d, _ = self.make(make_cfg(DEV2), [j], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": self._rep(["j1__a1", "j1__a2"]), "nuc3": self._rep([])}
        self.assertEqual(d.live_pending("nuc2"), ["j1__a2"],
                         "the failed attempt's key is stale; only the current key is held")

    def test_52e_pruned_pending_list_is_stable_across_polls(self):
        done = mkjob("j-done")
        done.update({"key": "k-done", "state": "done"})
        nxt = mkjob("j-next")
        nxt.update({"key": "k-next", "state": "running", "device": "nuc2", "attempt": 1})
        env, d, _ = self.make(make_cfg(DEV2), [done, nxt], {"nuc2": 50, "nuc3": 50})
        d.reports = {"nuc2": self._rep(["k-done", "k-next"]), "nuc3": self._rep([])}
        self.assertEqual(d.live_pending("nuc2"), ["k-next"])
        self.assertEqual(d.live_pending("nuc2"), ["k-next"], "dropped name stays dropped on later polls")
        self.assertNotIn(("nuc2", "k-done"), d.pending_seen)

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


if __name__ == "__main__":
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)