#!/usr/bin/env python3
"""Admission sizing tests for device-router/dispatcher.py (RAM-sized slots, 1.2 GB reserve).

Run from the repo root:
    python device-router/tests/test_admission_sizing.py
Or point at another copy of the repo:
    STAGED_DIR=<dir with device-router/dispatcher.py> python device-router/tests/test_admission_sizing.py

Why Python and not Rust: the code under test (device-router/dispatcher.py) is Python and the
existing dispatcher tests are stdlib unittest; this test runs in the same harness.

Root cause covered: the dispatcher used a fixed MAX_JOBS_PER_DEVICE = 14 ceiling, so on a
15.5 GB worker (about 0.15-0.4 GB RAM per Hermes job) a worker filled to roughly 60-65% and the
92% RAM gate could never be reached. Admission is now sized from the live RAM reading in GB:

    slots = floor((free_gb - floor_gb - reserved_gb) / job_ram_gb)
    floor_gb = max(1.2 GB reserve, gate headroom = total_gb * (100 - 92) / 100)

Every launched job holds one job_ram_gb reservation until a later live reading shows the free
RAM drop, so a burst of launches cannot overshoot the gate or the 1.2 GB reserve.
"""
import copy
import importlib.util
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
CANDIDATES = [
    os.environ.get("STAGED_DIR", ""),
    str(HERE.parents[1]) if len(HERE.parents) > 1 else "",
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


disp = load_mod("admission_sizing_dispatcher", STAGED / "device-router" / "dispatcher.py")


class AdmissionSizingCalcTests(unittest.TestCase):
    """Pure sizing calculation (no dispatcher I/O)."""

    def test_01_16gb_at_50pct_sizes_19_slots_above_old_fixed_14(self):
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, reserve_gb=1.2, job_ram_gb=0.35)
        # free 8.0 GB, floor = max(1.2, 8% of 16 = 1.28) = 1.28, budget 6.72, / 0.35 = 19.2 -> 19
        self.assertEqual(sz["free_gb"], 8.0)
        self.assertEqual(sz["floor_gb"], 1.28)
        self.assertEqual(sz["budget_gb"], 6.72)
        self.assertEqual(sz["slots"], 19)
        self.assertTrue(sz["allowed"])
        self.assertGreater(sz["slots"], 14, "sizing must exceed the removed fixed 14 job cap")

    def test_02_reserve_floor_governs_on_small_ram_and_never_drops_below_1_2gb(self):
        # 8 GB worker: 8% gate headroom = 0.64 GB, so the 1.2 GB reserve is the higher floor.
        sz = disp.admission_sizing({"ram": 80.0, "ram_total_gb": 8.0})
        self.assertEqual(sz["gate_free_gb"], 0.64)
        self.assertEqual(sz["reserve_gb"], 1.2)
        self.assertEqual(sz["floor_gb"], 1.2)
        self.assertEqual(sz["free_gb"], 1.6)
        self.assertEqual(sz["slots"], 1)  # 0.4 GB budget / 0.35
        # at 82%: free 1.44 GB, budget 0.24 GB < 0.35 -> nothing admitted, 1.2 GB reserve kept
        self.assertEqual(disp.admission_sizing({"ram": 82.0, "ram_total_gb": 8.0})["slots"], 0)
        # at 86%: free 1.12 GB is already under the 1.2 GB reserve -> nothing admitted
        self.assertEqual(disp.admission_sizing({"ram": 86.0, "ram_total_gb": 8.0})["slots"], 0)

    def test_03_16gb_floor_is_the_92_pct_gate_headroom(self):
        # 8% of 16 GB = 1.28 GB > 1.2 GB reserve, so the gate headroom is the floor.
        self.assertEqual(disp.admission_sizing({"ram": 90.0, "ram_total_gb": 16.0})["floor_gb"], 1.28)
        # 90%: free 1.6, budget 0.32 < 0.35 -> no slot
        self.assertEqual(disp.admission_sizing({"ram": 90.0, "ram_total_gb": 16.0})["slots"], 0)
        # 89%: free 1.76, budget 0.48 -> one slot
        self.assertEqual(disp.admission_sizing({"ram": 89.0, "ram_total_gb": 16.0})["slots"], 1)

    def test_04_hard_92_gate_refuses_even_with_plenty_of_free_bytes(self):
        for ram in (92.0, 92.1, 99.0):
            sz = disp.admission_sizing({"ram": ram, "ram_total_gb": 64.0, "mem_free_gb": 10.0})
            self.assertEqual(sz["slots"], 0, "ram %s must refuse" % ram)
            self.assertFalse(sz["allowed"])

    def test_05_in_flight_reservations_reduce_slots(self):
        base = disp.admission_sizing({"ram": 60.0, "ram_total_gb": 16.0})
        self.assertEqual(base["slots"], 14)  # (6.4 - 1.28) / 0.35 = 14.6
        held = disp.admission_sizing({"ram": 60.0, "ram_total_gb": 16.0}, reserved_gb=3.5)
        self.assertEqual(held["slots"], 4)   # (6.4 - 1.28 - 3.5) / 0.35 = 4.6
        full = disp.admission_sizing({"ram": 60.0, "ram_total_gb": 16.0}, reserved_gb=5.2)
        self.assertEqual(full["slots"], 0)

    def test_06_worker_report_bytes_override_the_percent_fallback(self):
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 32.0, "mem_free_gb": 10.0})
        self.assertEqual(sz["free_gb"], 10.0)
        self.assertEqual(sz["floor_gb"], 2.56)  # 8% of 32 GB
        self.assertEqual(sz["budget_gb"], 7.44)
        self.assertEqual(sz["slots"], 21)       # 7.44 / 0.35 = 21.25
        # no bytes in report: free GB falls back to total * (100 - ram) / 100
        fb = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0})
        self.assertEqual(fb["free_gb"], 8.0)

    def test_07_reserve_config_can_raise_never_lower_the_1_2gb_floor(self):
        cfg = {"reserve_gb": 0, "devices": {"nuc2": {"reserve_gb": 0}}}
        self.assertEqual(disp.reserve_gb_for(cfg, "nuc2"), 1.2)
        cfg2 = {"reserve_gb": 2.0, "devices": {"nuc3": {"reserve_gb": 3.0}}}
        self.assertEqual(disp.reserve_gb_for(cfg2, "nuc3"), 3.0)
        sz = disp.admission_sizing({"ram": 80.0, "ram_total_gb": 8.0}, reserve_gb=0.0)
        self.assertEqual(sz["reserve_gb"], 1.2)
        self.assertEqual(sz["slots"], 1)


# ======================================================================================
# Dispatcher integration with a simulated worker whose RAM grows per launch
# ======================================================================================
def mkjob(jid, queued_at=None):
    return {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
            "game": jid, "history": [], "attempts": []}


class SizeModel:
    """One 16 GB worker; every launch adds piece_gb of real RAM."""

    def __init__(self, ram_pct, piece_gb, total_gb=16.0):
        self.total = total_gb
        self.ram = float(ram_pct)
        self.piece_gb = float(piece_gb)
        self.reads = []
        self.launches = []

    def free_gb(self):
        return round(self.total * (100.0 - self.ram) / 100.0, 4)

    def report(self, name, dev):
        self.reads.append(round(self.ram, 3))
        return {"at": time.time() + 1.0, "ram": round(self.ram, 3), "worker_alive": True,
                "jobs": {}, "pending": [], "hostname": name,
                "ram_total_gb": self.total, "mem_free_gb": self.free_gb()}

    def allocate(self):
        self.ram += self.piece_gb / self.total * 100.0
        self.launches.append(round(self.ram, 3))


class Env:
    def __init__(self, model, jobs):
        self.tmp = Path(tempfile.mkdtemp(prefix="adm_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.model = model
        self.orig = {}
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        cfg = copy.deepcopy(disp.DEFAULT_CFG)
        cfg["devices"] = {"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}
        cfg["primary"] = "nuc2"
        cfg["balance_devices"] = ["nuc2"]
        cfg["difficulty_map"] = {"hard": ["nuc2"], "easy": ["nuc2"]}
        cfg["slack"] = dict(cfg["slack"], enabled=False)
        cfg["review"] = dict(cfg["review"], enabled=False)
        cfg["batch_launch"] = False
        cfg["dispatch_wait_s"] = 0
        cfg["dispatch_wait_max_s"] = 0
        self.cfg = cfg
        self.patch("cfg", lambda: copy.deepcopy(self.cfg))
        self.patch("report", model.report)
        self.patch("slack", lambda c, text, job=None: None)

        def fake_push(name, dev, key, src):
            model.allocate()
            return True

        self.patch("push_brief", fake_push)
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in jobs}
        d.last_launch = {}
        d.reports = {}
        d.reserved_gb = {}
        d.down_since = {}
        d.last_status_post = 0
        d.review = lambda c: None
        self.d = d

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def close(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def running(self):
        return [j for j in self.d.jobs.values() if j["state"] == "running"]


class AdmissionDispatchTests(unittest.TestCase):
    def test_08_live_dispatch_fills_above_old_14_cap_and_keeps_reserve(self):
        # 16 GB at 50%, each job really uses 0.32 GB (2%): 19 slots > old cap 14.
        model = SizeModel(50.0, 0.32)
        env = Env(model, [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(30)])
        self.addCleanup(env.close)
        env.d.tick()
        self.assertEqual(len(env.running()), 19, "19 pieces launch where the old fixed cap stopped at 14")
        self.assertEqual(len([j for j in env.d.jobs.values() if j["state"] == "queued"]), 11)
        self.assertEqual(model.ram, 88.0)  # 50 + 19*2
        self.assertTrue(all(r < 92.0 for r in model.reads), model.reads[-3:])
        self.assertGreaterEqual(model.free_gb(), 1.2, "1.2 GB reserve kept free after the burst")
        self.assertEqual(len(model.reads), 20, "1 top-of-tick read + 19 post-launch reads")

    def test_09_reservation_prevents_overshoot_before_memory_shows_up(self):
        # The post-launch reading lags: RAM does not move until the model says so. Reservations
        # must still cap the burst at the sized slot count and keep the 1.2 GB reserve.
        model = SizeModel(50.0, 0.32)
        env = Env(model, [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(30)])
        self.addCleanup(env.close)
        # Simulate lag: after each launch keep reporting the pre-launch RAM for the immediate refresh.
        orig_allocate = model.allocate
        model.allocate = lambda: None  # memory appears only later, not in the instant report
        env.d.tick()
        launched_with_lag = len(env.running())
        self.assertEqual(launched_with_lag, 19, "reservations alone cap the burst at 19 slots")
        self.assertGreaterEqual((100.0 - model.ram) * 16.0 / 100.0, 1.2)
        model.allocate = orig_allocate

    def test_10_reservation_releases_as_real_memory_appears(self):
        model = SizeModel(40.0, 0.35)  # free 9.6 GB, budget 8.32 GB, 23 slots
        env = Env(model, [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(10)])
        self.addCleanup(env.close)
        d = env.d
        d._set_report("nuc2", {"ram": 40.0, "ram_total_gb": 16.0, "mem_free_gb": 9.6, "worker_alive": True})
        d.reserved_gb["nuc2"] = 1.05  # three launched jobs not yet visible
        self.assertEqual(d._sizing(env.cfg, "nuc2")["slots"], 20)  # 9.6 - 1.28 - 1.05 = 7.27 -> 20
        # A later reading shows 0.35 GB of that memory arrived: reservation drops to 0.70 GB.
        d._set_report("nuc2", {"ram": 40.0, "ram_total_gb": 16.0, "mem_free_gb": 9.25, "worker_alive": True})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.70, places=6)
        self.assertEqual(d._sizing(env.cfg, "nuc2")["slots"], 20)  # 9.25 - 1.28 - 0.70 = 7.27 -> 20
        # Free RAM rising again (a job exited) only opens real budget; it never cancels a
        # reservation for a job whose memory has not been seen yet.
        d._set_report("nuc2", {"ram": 40.0, "ram_total_gb": 16.0, "mem_free_gb": 9.9, "worker_alive": True})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.70, places=6)
        self.assertEqual(d._sizing(env.cfg, "nuc2")["slots"], 22)  # 9.9 - 1.28 - 0.70 = 7.92 -> 22


class ReviewFixTests(unittest.TestCase):
    """DeepSeek review findings on PR 98: reservations kept on failure paths, missing-ram
    reports refused, and non-positive job_ram_gb clamped in admission_sizing."""

    def test_11_missing_or_unparseable_ram_without_free_bytes_is_refused(self):
        for bad in ({}, {"ram": None}, {"ram": "n/a"}, {"ram": ""}, {"worker_alive": True}):
            sz = disp.admission_sizing(dict(bad, ram_total_gb=16.0))
            self.assertEqual(sz["slots"], 0, bad)
            self.assertFalse(sz["allowed"], bad)
            self.assertFalse(sz.get("usable", True), bad)
            with self.assertRaises(ValueError):
                disp.report_mem_gb(dict(bad))
        # An explicit free-bytes field is enough even when "ram" is absent.
        sz = disp.admission_sizing({"ram_avail_gb": 6.0, "ram_total_gb": 16.0})
        self.assertEqual(sz["free_gb"], 6.0)
        self.assertEqual(sz["slots"], 13)  # (6.0 - 1.28) / 0.35 = 13.4
        self.assertTrue(sz["allowed"])
        sz2 = disp.admission_sizing({"mem_free_gb": 4.0, "ram_total_gb": 16.0})
        self.assertEqual(sz2["free_gb"], 4.0)
        self.assertGreater(sz2["slots"], 0)
        self.assertTrue(sz2["allowed"])

    def test_12_can_take_refuses_report_with_no_ram_reading(self):
        env = Env(SizeModel(50.0, 0.32), [])
        self.addCleanup(env.close)
        d, cfg = env.d, env.cfg
        now = time.time() + 100
        for bad in ({"worker_alive": True, "at": now},
                    {"worker_alive": True, "at": now, "ram": "bad"}):
            d.reports["nuc2"] = dict(bad)
            ok, why = d.can_take(cfg, "nuc2")
            self.assertFalse(ok, bad)
            self.assertIn("no usable RAM reading", why)
        d.reports["nuc2"] = {"worker_alive": True, "at": now, "ram_total_gb": 16.0, "mem_free_gb": 8.0}
        ok, why = d.can_take(cfg, "nuc2")
        self.assertTrue(ok, why)

    def test_13_zero_or_negative_job_ram_gb_is_clamped_not_zero_division(self):
        for bad in (0, 0.0, -1.0):
            sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, job_ram_gb=bad)
            self.assertEqual(sz["job_ram_gb"], 0.35)
            self.assertEqual(sz["slots"], 19)
            self.assertTrue(sz["allowed"])
        # Unparseable job_ram_gb falls back to the default 0.35 GB size.
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, job_ram_gb="x")
        self.assertEqual(sz["job_ram_gb"], 0.35)
        self.assertEqual(sz["slots"], 19)
        # Clamping still applies when the RAM reading is missing (refused, no exception).
        sz = disp.admission_sizing({}, job_ram_gb=0)
        self.assertEqual(sz["slots"], 0)
        self.assertFalse(sz["allowed"])

    def test_14_failure_paths_drop_report_only_and_keep_reservations(self):
        env = Env(SizeModel(50.0, 0.32), [mkjob("j0")])
        self.addCleanup(env.close)
        d, cfg = env.d, env.cfg
        good = {"ram": 50.0, "ram_total_gb": 16.0, "worker_alive": True, "at": time.time() + 50}
        d._set_report("nuc2", good)
        d.reserved_gb["nuc2"] = 1.05
        # refresh_reports worker read failure: cached report dropped, reservation kept.
        env.patch("report", lambda name, dev: None)
        d.refresh_reports(cfg, ["nuc2"])
        self.assertNotIn("nuc2", d.reports)
        self.assertAlmostEqual(d.reserved_gb.get("nuc2", 0.0), 1.05, places=6)
        # launch() push_brief failure: same.
        d._set_report("nuc2", dict(good))
        env.patch("push_brief", lambda name, dev, key, src: False)
        self.assertFalse(d.launch(cfg, d.jobs["j0"], "nuc2"))
        self.assertNotIn("nuc2", d.reports)
        self.assertAlmostEqual(d.reserved_gb.get("nuc2", 0.0), 1.05, places=6)
        # launch_batch failure path: same.
        j1 = mkjob("j1", queued_at=1001)
        d.jobs["j1"] = j1
        d._set_report("nuc2", dict(good))
        self.assertEqual(d.launch_batch(cfg, [(d.jobs["j0"], "nuc2"), (j1, "nuc2")]), 0)
        self.assertAlmostEqual(d.reserved_gb.get("nuc2", 0.0), 1.05, places=6)
        # _set_report(name, None) also keeps reservations.
        d._drop_report("nuc2")
        self.assertAlmostEqual(d.reserved_gb.get("nuc2", 0.0), 1.05, places=6)

    def test_15_unusable_report_never_releases_reservation(self):
        env = Env(SizeModel(50.0, 0.32), [])
        self.addCleanup(env.close)
        d = env.d
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0})
        d.reserved_gb["nuc2"] = 1.05
        d._set_report("nuc2", {"ram": None, "ram_total_gb": 16.0})
        self.assertAlmostEqual(d.reserved_gb.get("nuc2", 0.0), 1.05, places=6)
        # A real report showing a free-RAM drop does release the matching reservation.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.65})
        self.assertAlmostEqual(d.reserved_gb.get("nuc2", 0.0), 0.70, places=6)


class Round2FixTests(unittest.TestCase):
    """Round 2 DeepSeek review findings on PR 98: safe ram parse in can_take/has_live_worker,
    total-hint consistency in _set_report, and wait_for_finish with zero running jobs."""

    def test_16_can_take_non_numeric_or_none_ram_with_free_bytes_does_not_raise(self):
        env = Env(SizeModel(50.0, 0.32), [])
        self.addCleanup(env.close)
        d, cfg = env.d, env.cfg
        now = time.time() + 100
        for rep in ({"worker_alive": True, "at": now, "ram": None, "ram_total_gb": 16.0, "mem_free_gb": 4.0},
                    {"worker_alive": True, "at": now, "ram": "n/a", "ram_total_gb": 16.0, "free_gb": 4.0},
                    {"worker_alive": True, "at": now, "ram": None, "ram_total_gb": 16.0, "ram_avail_gb": 4.0}):
            d.reports["nuc2"] = dict(rep)
            ok, why = d.can_take(cfg, "nuc2")
            self.assertTrue(ok, (rep, why))
            self.assertEqual(why, "ok")
            self.assertTrue(d.has_live_worker(cfg), "has_live_worker must not raise on %r" % (rep,))
            sz = d._sizing(cfg, "nuc2")
            self.assertAlmostEqual(sz["ram"], 75.0, places=6, msg=rep)
        # Derived percent at/over the 92% gate still refuses cleanly from free bytes alone.
        for rep in ({"worker_alive": True, "at": now, "ram": None, "ram_total_gb": 16.0, "mem_free_gb": 1.0},
                    {"worker_alive": True, "at": now, "ram": "n/a", "ram_total_gb": 16.0, "free_gb": 1.0}):
            d.reports["nuc2"] = dict(rep)
            ok, why = d.can_take(cfg, "nuc2")
            self.assertFalse(ok, rep)
            self.assertIn("RAM", why)
            self.assertIn("93.75", why)
            # Non-wait callers keep the #80 gate-only rule: an alive, eligible worker under its
            # cap still counts (reviewer note 1); only wait_for_finish=True needs a running job
            # or a sized slot.
            self.assertTrue(d.has_live_worker(cfg), rep)
            self.assertTrue(d.has_live_worker(cfg, wait_for_finish=False), rep)
            self.assertFalse(d.has_live_worker(cfg, wait_for_finish=True), rep)

    def test_17_set_report_uses_total_hint_for_8gb_and_32gb_workers(self):
        # 8 GB worker: a real 0.35 GB drop (4.0 -> 3.65 free) must release 0.35, not 0.70.
        env = Env(SizeModel(50.0, 0.32), [])
        self.addCleanup(env.close)
        d, cfg = env.d, env.cfg
        cfg["devices"]["nuc2"]["ram_total_gb"] = 8.0
        d._set_report("nuc2", {"ram": 50.0, "worker_alive": True, "at": 1.0})
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 4.0, places=6)
        d.reserved_gb["nuc2"] = 1.05
        d._set_report("nuc2", {"ram": 54.375, "worker_alive": True, "at": 2.0})
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 3.65, places=6)
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.70, places=6)
        # The previous baseline is also measured with the same hint (drop from prev reading).
        env2 = Env(SizeModel(50.0, 0.32), [])
        self.addCleanup(env2.close)
        d2, cfg2 = env2.d, env2.cfg
        d2.reports["nuc2"] = {"ram": 50.0, "worker_alive": True, "at": 1.0}
        d2.reserved_gb["nuc2"] = 1.05
        d2._set_report("nuc2", {"ram": 54.375, "worker_alive": True, "at": 2.0}, total_hint=8.0)
        self.assertAlmostEqual(d2.last_free_gb["nuc2"], 3.65, places=6)
        self.assertAlmostEqual(d2.reserved_gb["nuc2"], 0.70, places=6)
        # 32 GB worker: a real 0.35 GB drop (16.0 -> 15.65 free) must release 0.35, not 0.175.
        env3 = Env(SizeModel(50.0, 0.32), [])
        self.addCleanup(env3.close)
        d3, cfg3 = env3.d, env3.cfg
        cfg3["devices"]["nuc2"]["ram_total_gb"] = 32.0
        d3._set_report("nuc2", {"ram": 50.0, "worker_alive": True, "at": 1.0})
        self.assertAlmostEqual(d3.last_free_gb["nuc2"], 16.0, places=6)
        d3.reserved_gb["nuc2"] = 1.05
        d3._set_report("nuc2", {"ram": 51.09375, "worker_alive": True, "at": 2.0})
        self.assertAlmostEqual(d3.last_free_gb["nuc2"], 15.65, places=6)
        self.assertAlmostEqual(d3.reserved_gb["nuc2"], 0.70, places=6)
        # A report carrying its own ram_total_gb still wins over the hint (16 fallback would differ).
        env4 = Env(SizeModel(50.0, 0.32), [])
        self.addCleanup(env4.close)
        d4 = env4.d
        d4._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 8.0, "worker_alive": True, "at": 1.0})
        self.assertAlmostEqual(d4.last_free_gb["nuc2"], 4.0, places=6)

    def test_18_has_live_worker_wait_for_finish_needs_running_or_slot(self):
        env = Env(SizeModel(50.0, 0.32), [])
        self.addCleanup(env.close)
        d, cfg = env.d, env.cfg
        # Zero running jobs, reading at/over the 92% gate: must not claim the wait loop can open room.
        d.reports["nuc2"] = {"worker_alive": True, "ram": 95.0, "ram_total_gb": 16.0, "at": 10.0}
        self.assertFalse(d.has_live_worker(cfg, wait_for_finish=True))
        # wait_for_finish=False keeps the earlier #80 rule: alive, eligible, under the cap -> True
        # (reviewer note 1: only the wait_for_finish=True branch changed). It makes the non-wait
        # dispatch wait loop re-read RAM after its sleep and retry the queued piece, never fail it.
        self.assertTrue(d.has_live_worker(cfg, wait_for_finish=False))
        self.assertTrue(d.has_live_worker(cfg))
        # Same from free bytes only with a non-numeric ram field (0.5 GB free on 16 GB = 96.9%).
        d.reports["nuc2"] = {"worker_alive": True, "ram": None, "mem_free_gb": 0.5,
                             "ram_total_gb": 16.0, "at": 10.0}
        self.assertFalse(d.has_live_worker(cfg, wait_for_finish=True))
        # One running job at/over the gate: that job can finish and open room -> True.
        j = mkjob("j0")
        j["state"] = "running"
        j["device"] = "nuc2"
        d.jobs["j0"] = j
        d.reports["nuc2"] = {"worker_alive": True, "ram": 95.0, "ram_total_gb": 16.0, "at": 10.0}
        self.assertTrue(d.has_live_worker(cfg, wait_for_finish=True))
        # Zero running jobs, under the gate with a sized slot: True (can take a piece directly).
        d.jobs.pop("j0")
        d.reports["nuc2"] = {"worker_alive": True, "ram": 50.0, "ram_total_gb": 16.0, "at": 10.0}
        self.assertTrue(d.has_live_worker(cfg, wait_for_finish=True))
        # One-at-a-time wait loop always passes wait_for_finish=True: an idle worker at/over the
        # gate with zero running jobs has nothing to wait for, so the loop returns at once and
        # leaves the queued job queued for the next tick (never fails, reroutes or parks it).
        env.patch("report", lambda name, dev: {"worker_alive": True, "ram": 95.0,
                                               "ram_total_gb": 16.0, "at": time.time() + 100})
        d.reports["nuc2"] = {"worker_alive": True, "ram": 95.0, "ram_total_gb": 16.0, "at": 10.0}
        d.jobs["j1"] = mkjob("j1", queued_at=1001)
        cfg["dispatch_wait_s"] = 0.05
        cfg["dispatch_wait_max_s"] = 0.3
        t0 = time.monotonic()
        launches = d._dispatch_one_at_a_time(cfg)
        elapsed = time.monotonic() - t0
        self.assertEqual(launches, 0)
        self.assertLess(elapsed, 0.25, "idle worker at gate must not spin the wait loop: %.2fs" % elapsed)
        self.assertEqual(d.jobs["j1"]["state"], "queued", "queued job must stay queued, not failed or parked")


class Round3FixTests(unittest.TestCase):
    """Reviewer notes 2, 3 and 5: release reservations when a job leaves running, keep the
    release baseline from rising while reservations are outstanding, bound free bytes by total
    RAM and sanitize reserve/gate config values."""

    def _env(self, jobs=None):
        env = Env(SizeModel(50.0, 0.35), jobs if jobs is not None else [])
        self.addCleanup(env.close)
        return env

    def test_19_reservation_released_when_job_leaves_running(self):
        env = self._env([mkjob("j0")])
        d, cfg = env.d, env.cfg
        # Launch one job through the real launch path (push_brief faked by Env).
        d.reports["nuc2"] = {"ram": 50.0, "ram_total_gb": 16.0, "worker_alive": True, "at": time.time() + 100}
        self.assertTrue(d.launch(cfg, d.jobs["j0"], "nuc2"))
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        self.assertIn("j0", d.job_res_gb)
        # Job finishes (collect path sets state done), its reservation is released even though
        # no later RAM reading ever showed the drop.
        d.jobs["j0"]["state"] = "done"
        d._release_job_reservation(d.jobs["j0"])  # explicit done-path call
        self.assertAlmostEqual(d.reserved_gb.get("nuc2", 0.0), 0.0, places=6)
        self.assertNotIn("j0", d.job_res_gb)
        # Reconcile catches any exit path that missed the explicit call.
        j = mkjob("j1")
        d.jobs["j1"] = j
        d._reserve_for_job(cfg, j, "nuc2")
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        j["state"] = "failed"
        d._reconcile_job_reservations()
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertFalse(d.job_res_gb)
        # Per-job release never releases other running jobs' reservations.
        ja, jb = mkjob("ja"), mkjob("jb")
        ja["state"] = "running"; jb["state"] = "running"
        d.jobs["ja"], d.jobs["jb"] = ja, jb
        d._reserve_for_job(cfg, ja, "nuc2")
        d._reserve_for_job(cfg, jb, "nuc2")
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.70, places=6)
        d.fail_job(cfg, ja, "test exit")
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        # A free-RAM drop releases the observed amount and consumes the job ledger, so the
        # later job exit does not release the same memory twice.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                               "worker_alive": True, "at": time.time() + 200})
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.65,
                               "worker_alive": True, "at": time.time() + 201})
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertFalse(d.job_res_gb)
        jb["state"] = "done"
        d._release_job_reservation(jb)
        self.assertNotIn("nuc2", d.reserved_gb)

    def test_22_quick_fail_releases_ledger_and_never_ratchets(self):
        # A job that dies before any reading sees its memory used to leave its whole 0.35 GB
        # reservation behind; repeat 40 quick-fail cycles and admission must still be full.
        env = self._env([mkjob("seed")])
        d, cfg = env.d, env.cfg
        env.model.allocate = lambda: None  # no memory ever shows up in a reading
        base = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, reserve_gb=1.2, job_ram_gb=0.35)
        self.assertEqual(base["slots"], 19)
        for i in range(40):
            jid = "q%02d" % i
            j = mkjob(jid, queued_at=1000 + i)
            d.jobs[jid] = j
            d.reports["nuc2"] = {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                                 "worker_alive": True, "at": time.time() + 1000 + i}
            self.assertTrue(d.launch(cfg, j, "nuc2"), jid)
            self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
            self.assertIn(jid, d.job_res_gb)
            # Quick fail: job exits before any reading caught its memory.
            d.fail_job(cfg, j, "quick fail before first reading")
            self.assertNotIn("nuc2", d.reserved_gb)
            self.assertNotIn(jid, d.job_res_gb)
        self.assertEqual(d._sizing(cfg, "nuc2")["slots"], 19,
                         "40 quick-fail cycles must not shrink admission")
        d.reports["nuc2"]["at"] = time.time() + 5000
        ok, why = d.can_take(cfg, "nuc2")
        self.assertTrue(ok, why)

    def test_23_small_drop_releases_observed_part_and_finish_releases_remainder(self):
        # A job really uses 0.15 GB of its 0.35 GB reservation. The reading releases only the
        # observed 0.15 GB; the job finishing releases the remaining 0.20 GB so nothing stays.
        env = self._env([])
        d, cfg = env.d, env.cfg
        env.model.allocate = lambda: None
        free = 8.0
        for i in range(10):
            jid = "s%02d" % i
            j = mkjob(jid, queued_at=2000 + i)
            d.jobs[jid] = j
            d.reports["nuc2"] = {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": free,
                                 "worker_alive": True, "at": time.time() + 1.0}
            self.assertTrue(d.launch(cfg, j, "nuc2"), jid)
            self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
            free = round(free - 0.15, 4)
            # Reading inside the job warm-up window: only the observed drop releases.
            d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": free,
                                   "worker_alive": True, "at": time.time() + 1.0})
            self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.20, places=6)
            self.assertAlmostEqual(d.job_res_gb[jid]["gb"], 0.20, places=6)
            j["state"] = "done"
            d._release_job_reservation(j)
            self.assertNotIn("nuc2", d.reserved_gb)
            self.assertFalse(d.job_res_gb)
            rep = {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": free}
            self.assertEqual(d._sizing(cfg, "nuc2")["slots"],
                             disp.admission_sizing(rep, reserve_gb=1.2, job_ram_gb=0.35)["slots"], jid)

    def test_24_collected_finished_job_reconciles_without_explicit_release(self):
        # The collect path sets the job state to done/failed; even if the explicit release call
        # is missed, the next sizing pass reconciles the ledger by job id.
        env = self._env([mkjob("c0")])
        d, cfg = env.d, env.cfg
        d.reports["nuc2"] = {"ram": 50.0, "ram_total_gb": 16.0, "worker_alive": True, "at": time.time() + 100}
        self.assertTrue(d.launch(cfg, d.jobs["c0"], "nuc2"))
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        d.jobs["c0"]["state"] = "done"  # collected as finished, no explicit release called
        self.assertEqual(d._sizing(cfg, "nuc2")["slots"], 19)
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertFalse(d.job_res_gb)

    def test_20_baseline_does_not_rise_while_reservations_outstanding(self):
        env = self._env([])
        d = env.d
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0})
        d.reserved_gb["nuc2"] = 0.70  # two jobs not yet visible
        # Falls 0.35 -> releases 0.35.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.65})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 7.65, places=6)
        # Free RAM rises back to 8.0: no release, baseline must not rise.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 7.65, places=6)
        # Falls again to the same 7.65: an oscillation, not new memory -> no second release.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.65})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        # A real further fall to 7.3 releases the last 0.35.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.3})
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 7.3, places=6)

    def test_21_free_bytes_bounded_and_reserve_gate_sanitized(self):
        # Free bytes above total RAM are clamped to total RAM, never a burst bigger than the box.
        total, free = disp.report_mem_gb({"ram_total_gb": 16.0, "mem_free_gb": 999.0})
        self.assertEqual(total, 16.0)
        self.assertEqual(free, 16.0)
        sz = disp.admission_sizing({"ram_total_gb": 16.0, "mem_free_gb": 999.0})
        self.assertEqual(sz["free_gb"], 16.0)
        self.assertEqual(sz["slots"], int((16.0 - 1.28) // 0.35))
        # Non-finite / NaN / non-positive reserve and gate fall back to the safe defaults.
        for bad in (float("inf"), float("-inf"), float("nan"), "x", None, -5):
            self.assertEqual(disp.reserve_gb_for({"devices": {"nuc2": {"reserve_gb": bad}}}, "nuc2"), 1.2)
            self.assertEqual(disp._sanitize_gate(bad), 92.0)
        for bad in (float("inf"), float("nan"), 200, -1, "x"):
            sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, gate=bad)
            self.assertEqual(sz["slots"], 19, bad)  # bad gate falls back to default 92
        for bad in (float("inf"), float("nan"), -1, "x", None):
            sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, reserve_gb=bad)
            self.assertEqual(sz["reserve_gb"], 1.2, bad)
            self.assertEqual(sz["slots"], 19, bad)
        # A finite reserve above the worker's total RAM is bounded to the total (zero slots).
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, reserve_gb=200)
        self.assertEqual(sz["reserve_gb"], 16.0)
        self.assertEqual(sz["slots"], 0)
        self.assertFalse(sz["allowed"])
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, reserved_gb=float("nan"))
        self.assertEqual(sz["reserved_gb"], 0.0)
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, reserved_gb=float("inf"))
        self.assertEqual(sz["reserved_gb"], 0.0)


    def test_25_churn_reservations_expire_and_do_not_stay_stuck(self):
        env = self._env([])
        d, cfg = env.d, env.cfg
        # 10 jobs each really use 0.25 GB while reserved 0.35 GB each (3.5 GB held).
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0})
        for i in range(10):
            j = mkjob("c%d" % i)
            j["state"] = "running"
            d.jobs[j["id"]] = j
            d._reserve_for_job(cfg, j, "nuc2")
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 3.5, places=6)
        # Reading shows 2.5 GB of real use: 2.5 GB released, 1.0 GB remainders still held.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 5.5})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 1.0, places=6)
        # Churn replaces jobs at the same free level; drop is 0, so the baseline holding rule keeps
        # the remainder. After the 60 s warm-up, reconcile expires the leftover reservations.
        for ent in d.job_res_gb.values():
            ent["t"] = time.time() - 61.0
        d._reconcile_job_reservations()
        self.assertNotIn("nuc2", d.reserved_gb)
        # A job launched after expiry gets a fresh reservation and releases on exit.
        jn = mkjob("cn")
        jn["state"] = "running"
        d.jobs["cn"] = jn
        d._reserve_for_job(cfg, jn, "nuc2")
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        self.assertGreater(d.job_res_gb["cn"]["t"], time.time() - 5)
        d._release_job_reservation(jn)
        self.assertNotIn("nuc2", d.reserved_gb)

    def test_26_job_ram_gb_sanitized_and_unknown_total_is_conservative(self):
        for bad in (float("nan"), float("inf"), float("-inf"), 0, -1, "x", None, True):
            self.assertEqual(disp.job_ram_gb_for({"devices": {"nuc2": {"job_ram_gb": bad}}}, "nuc2"),
                             0.35, bad)
        self.assertEqual(disp.job_ram_gb_for({"devices": {"nuc2": {"job_ram_gb": "0.5"}}}, "nuc2"), 0.5)
        self.assertEqual(disp.job_ram_gb_for({"devices": {"nuc2": {"job_ram_gb": 0.01}}}, "nuc2"), 0.05)
        # Numeric strings parse for reserve and gate too.
        self.assertEqual(disp.reserve_gb_for({"devices": {"nuc2": {"reserve_gb": "2.0"}}}, "nuc2"), 2.0)
        self.assertEqual(disp._sanitize_gate("85"), 85.0)
        # No total in report and no hint: conservative 8 GB fallback, never 16 GB.
        sz = disp.admission_sizing({"ram": 50.0})
        self.assertEqual(sz["total_gb"], 8.0)
        self.assertEqual(sz["free_gb"], 4.0)
        self.assertLessEqual(sz["slots"], 8)
        # A configured hint (8 GB worker) is still honored.
        sz2 = disp.admission_sizing({"ram": 80.0}, total_hint=8.0)
        self.assertEqual(sz2["free_gb"], 1.6)

    def test_27_reservation_ledger_persists_across_restart(self):
        env = self._env([])
        d, cfg = env.d, env.cfg
        j = mkjob("p0")
        j["state"] = "running"
        d.jobs["p0"] = j
        d._reserve_for_job(cfg, j, "nuc2")
        d.save()
        d2 = disp.D()
        self.assertIn("p0", d2.job_res_gb)
        self.assertAlmostEqual(d2.reserved_gb["nuc2"], 0.35, places=6)


class Round4FixTests(unittest.TestCase):
    """DeepSeek review findings on head d1694d6: missing/invalid ledger timestamps, non-finite
    persisted reservations, total-hint change between readings, running job with unusable report,
    and rise -> fall -> exit -> fall release idempotence."""

    def _env(self, jobs=None):
        env = Env(SizeModel(50.0, 0.35), jobs if jobs is not None else [])
        self.addCleanup(env.close)
        return env

    def test_28_reconcile_expires_missing_or_invalid_timestamp(self):
        env = self._env([])
        d, cfg = env.d, env.cfg
        for bad_t in (None, "bad", float("nan"), float("inf")):
            j = mkjob("t_%r" % (bad_t,))
            j["state"] = "running"
            d.jobs[j["id"]] = j
            d._reserve_for_job(cfg, j, "nuc2")
            self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
            d.job_res_gb[j["id"]]["t"] = bad_t
            d._reconcile_job_reservations()
            self.assertNotIn("nuc2", d.reserved_gb, bad_t)
            self.assertNotIn(j["id"], d.job_res_gb, bad_t)

    def test_29_init_skips_nonfinite_persisted_reservations(self):
        env = self._env([])
        state = {
            "jobs": {}, "last_launch": {},
            "job_res_gb": {
                "ok": {"device": "nuc2", "gb": 0.35, "t": time.time()},
                "inf": {"device": "nuc2", "gb": float("inf"), "t": time.time()},
                "nan": {"device": "nuc2", "gb": float("nan"), "t": time.time()},
                "neg": {"device": "nuc2", "gb": -2.0, "t": time.time()},
                "bad": {"device": "nuc2", "gb": "x", "t": time.time()},
            },
        }
        (env.tmp / "base" / "dispatcher-state.json").write_text(
            __import__("json").dumps(state), encoding="utf-8")
        d2 = disp.D()
        self.assertEqual(list(d2.job_res_gb.keys()), ["ok"])
        self.assertAlmostEqual(d2.reserved_gb["nuc2"], 0.35, places=6)

    def test_30_set_report_rescales_baseline_when_total_hint_changes(self):
        env = self._env([])
        d = env.d
        d._set_report("nuc2", {"ram": 50.0, "worker_alive": True}, total_hint=16.0)
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 8.0, places=6)
        d.reserved_gb["nuc2"] = 1.05
        # Same 50% reading, now on an 8 GB basis: free 4.0, baseline rescaled 8.0 -> 4.0, no drop.
        d._set_report("nuc2", {"ram": 50.0, "worker_alive": True}, total_hint=8.0)
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 4.0, places=6)
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 1.05, places=6)
        # 60% on 8 GB = 3.2 free: real 0.8 GB drop releases 0.8.
        d._set_report("nuc2", {"ram": 60.0, "worker_alive": True}, total_hint=8.0)
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.25, places=6)

    def test_31_has_live_worker_running_job_with_unusable_report_false(self):
        env = self._env([mkjob("r0")])
        d, cfg = env.d, env.cfg
        j = d.jobs["r0"]
        j["state"] = "running"; j["device"] = "nuc2"
        d.reports["nuc2"] = {"worker_alive": True, "ram": None, "at": 10.0}
        self.assertFalse(d.has_live_worker(cfg, wait_for_finish=True))
        d.reports["nuc2"] = {"worker_alive": True, "ram": 95.0, "ram_total_gb": 16.0, "at": 10.0}
        self.assertTrue(d.has_live_worker(cfg, wait_for_finish=True))

    def test_32_rise_fall_exit_fall_no_double_release(self):
        env = self._env([mkjob("x0")])
        d = env.d
        j = d.jobs["x0"]
        j["state"] = "running"; j["device"] = "nuc2"
        d.job_res_gb = {"x0": {"device": "nuc2", "gb": 0.70, "t": time.time()}}
        d.reserved_gb = {"nuc2": 0.70}
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0})
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.65})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        self.assertAlmostEqual(d.job_res_gb["x0"]["gb"], 0.35, places=6)
        # Rise while reservations outstanding: baseline must not rise, no release.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 7.65, places=6)
        # Job exits: remaining 0.35 released once, ledger empty.
        j["state"] = "done"
        d._reconcile_job_reservations()
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertFalse(d.job_res_gb)
        # Another fall after exit must not release anything or go negative.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.0})
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertFalse(d.job_res_gb)


class Round5FixTests(unittest.TestCase):
    """DeepSeek review findings on head 166e965: max_jobs 0 cap, dropped-report baseline,
    bool totals/job_ram_gb, idle dropped worker wait, exact boundary slot counts."""

    def _env(self, jobs=None):
        env = Env(SizeModel(50.0, 0.35), jobs if jobs is not None else [])
        self.addCleanup(env.close)
        return env

    def test_33_max_jobs_zero_is_zero_cap_and_invalid_fails_closed(self):
        env = self._env([])
        d, cfg = env.d, env.cfg
        d.reports["nuc2"] = {"worker_alive": True, "ram": 50.0, "ram_total_gb": 16.0, "at": time.time() + 100}
        for bad, want in ((0, 0), (-3, 0), ("x", 0), (None, None), (3, 3)):
            cfg["devices"]["nuc2"]["max_jobs"] = bad
            self.assertEqual(d._config_job_cap(cfg, "nuc2"), want, bad)
        cfg["devices"]["nuc2"]["max_jobs"] = 0
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok)
        self.assertIn("max_jobs 0", why)

    def test_34_drop_report_keeps_baseline_and_releases_on_lower_report(self):
        env = self._env([])
        d = env.d
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0})
        d.reserved_gb["nuc2"] = 0.70
        d._drop_report("nuc2")
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 8.0, places=6)
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.65})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)

    def test_35_bool_totals_rejected(self):
        for rep in ({"ram": 50.0, "ram_total_gb": True}, {"ram": 50.0, "mem_total_gb": True}):
            total, free = disp.report_mem_gb(rep)
            self.assertEqual(total, 8.0, rep)
            self.assertEqual(free, 4.0, rep)
        sz = disp.admission_sizing({"ram": 50.0}, total_hint=True)
        self.assertEqual(sz["total_gb"], 8.0)
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": True}, total_hint=True)
        self.assertEqual(sz["total_gb"], 8.0)

    def test_36_bool_job_ram_gb_rejected(self):
        for bad in (True, False):
            sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0}, job_ram_gb=bad)
            self.assertEqual(sz["job_ram_gb"], 0.35, bad)

    def test_37_idle_dropped_worker_not_waitable_and_exact_boundaries(self):
        env = self._env([mkjob("w0")])
        d, cfg = env.d, env.cfg
        d.dropped_reports = {"nuc2"}
        self.assertFalse(d.has_live_worker(cfg, wait_for_finish=True, include_dropped=True))
        j = d.jobs["w0"]
        j["state"] = "running"; j["device"] = "nuc2"
        self.assertTrue(d.has_live_worker(cfg, wait_for_finish=True, include_dropped=True))
        # Exact slot counts at the gate boundary for 8/16/32 GB workers (reserve 1.2, job 0.35).
        expected = {
            8.0: {50.0: 8, 89.0: 0, 90.0: 0, 91.9: 0, 92.0: 0},
            16.0: {50.0: 19, 89.0: 1, 90.0: 0, 91.9: 0, 92.0: 0},
            32.0: {50.0: 38, 89.0: 2, 90.0: 1, 91.9: 0, 92.0: 0},
        }
        for total, cases in expected.items():
            for ram, slots in cases.items():
                sz = disp.admission_sizing({"ram": ram, "ram_total_gb": total},
                                           reserve_gb=1.2, job_ram_gb=0.35, gate=92.0)
                self.assertEqual(sz["slots"], slots, (total, ram))
                self.assertEqual(sz["allowed"], slots > 0, (total, ram))



class MeasuredJobSizeTests(unittest.TestCase):
    """The live RAM-gate retry: a fixed 0.35 GB admitted size against jobs that really use
    0.15 GB stopped the burst 5-9 points below the 92% gate with reservations left holding
    0.20 GB per job. Admission now calibrates to the measured drop and releases a job's
    leftover reservation once a reading taken after the 4 s warm-up includes its memory."""

    def test_33_observed_drop_calibrates_job_ram_below_default(self):
        env = Env(SizeModel(50.0, 0.15), [])
        self.addCleanup(env.close)
        d, cfg = env.d, env.cfg
        now = time.time()
        d.last_free_gb = {"nuc2": 8.0}
        d.observed_job_gb = {}
        d.cal_anchor = {}
        d.job_res_gb = {}
        d.reserved_gb = {}
        # Anchor reading before any job runs.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                               "worker_alive": True, "at": now - 6.0})
        for i in range(6):
            j = mkjob("cal%d" % i)
            j["state"] = "running"
            j["device"] = "nuc2"
            d.jobs[j["id"]] = j
            d.job_res_gb[j["id"]] = {"device": "nuc2", "gb": 0.35, "t": now - 5.0}
        d.reserved_gb["nuc2"] = 6 * 0.35
        # Steady-state reading after warm-up: free fell 0.90 GB for 6 new jobs = 0.15 GB each.
        d._set_report("nuc2", {"ram": 55.625, "ram_total_gb": 16.0, "mem_free_gb": 7.10,
                               "worker_alive": True, "at": now})
        self.assertAlmostEqual(d.observed_job_gb["nuc2"], 0.15, places=3)
        sz = d._sizing(cfg, "nuc2")
        self.assertAlmostEqual(sz["job_ram_gb"], 0.15 * disp.JOB_CAL_MARGIN, places=2)
        self.assertLess(sz["job_ram_gb"], 0.35)
        # A reported drop of 0.15 GB per job never raises admission above the 0.35 GB ceiling.
        d.observed_job_gb["nuc2"] = 0.5
        self.assertEqual(d._effective_job_ram_gb(cfg, "nuc2"), 0.35)

    def test_34_leftover_reservation_released_when_reading_after_warmup(self):
        env = Env(SizeModel(50.0, 0.35), [mkjob("w0")])
        self.addCleanup(env.close)
        d, cfg = env.d, env.cfg
        env.model.allocate = lambda: None
        now = time.time()
        d.reports["nuc2"] = {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                             "worker_alive": True, "at": now}
        self.assertTrue(d.launch(cfg, d.jobs["w0"], "nuc2"))
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        # Reading 1 s after launch (inside warm-up), no drop: reservation stays.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                               "worker_alive": True, "at": now + 1.0})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        # Reading JOB_WARMUP_S after launch includes the job's memory: leftover is released.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.85,
                               "worker_alive": True, "at": now + disp.JOB_WARMUP_S + 0.5})
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertFalse(d.job_res_gb)

    def test_35_burst_of_light_jobs_fills_to_92_gate_and_holds(self):
        # 16 GB worker at 50%, real jobs 0.15 GB each (NUC 3 measured Hermes job processes).
        # Old fixed 0.35 sizing stopped around 85-88% with 0.20 GB phantom per job. With
        # calibration + warm-up release the burst climbs to the 92% gate, stays under it,
        # keeps the 1.2 GB reserve and leaves no queued piece idle while a slot is free.
        # Deterministic fake clock: one reading per simulated second, no wall-clock sleeps.
        model = SizeModel(50.0, 0.15)
        env = Env(model, [mkjob("f%02d" % i, queued_at=1000 + i) for i in range(60)])
        self.addCleanup(env.close)
        d, cfg = env.d, env.cfg

        class FakeClock:
            def __init__(self):
                self.t = 1000000.0
            def time(self):
                return self.t
            def monotonic(self):
                return self.t
            def sleep(self, s):
                self.t += float(s)
            def strftime(self, *a):
                return time.strftime(*a)

        clock = FakeClock()
        env.patch("time", clock)
        orig_report = model.report
        def report_at(name, dev):
            rep = orig_report(name, dev)
            rep["at"] = clock.t
            return rep
        model.report = report_at

        def read():
            d._set_report("nuc2", model.report("nuc2", {}), total_hint=16.0)

        read()  # anchor reading before any job runs
        idle_steps = 0
        for _ in range(120):
            queued = [j for j in d.jobs.values() if j["state"] == "queued"]
            if not queued:
                break
            slots = d._sizing(cfg, "nuc2")["slots"]
            launched = 0
            for j in queued[:slots]:
                if d.launch(cfg, j, "nuc2"):
                    launched += 1
            clock.t += 1.0
            read()
            if launched == 0:
                idle_steps += 1
                if idle_steps >= 12:
                    break
            else:
                idle_steps = 0
        peak = max(model.reads)
        self.assertGreaterEqual(peak, 90.8, "burst fills to the 92%% gate (peak %.2f%%)" % peak)
        self.assertLess(peak, 92.0, "never crosses the 92%% gate (peak %.2f%%)" % peak)
        self.assertGreaterEqual(model.free_gb(), 1.2, "1.2 GB reserve kept free at peak")
        self.assertGreaterEqual(len(env.running()), 40)
        self.assertLess(len(env.running()), 60, "not every queued piece can fit; stops at gate")
        ok, why = d.can_take(cfg, "nuc2")
        self.assertFalse(ok, "no queued piece is admitted while at the gate: " + why)
        self.assertEqual(len([j for j in d.jobs.values() if j["state"] == "queued"]),
                         60 - len(env.running()))

class Round6FixTests(unittest.TestCase):
    """DeepSeek review findings on head 8138e71: malformed persisted device/gb, future
    timestamps, missing baseline metadata, and job_ram_gb non-positive fallback."""

    def _env(self, jobs=None):
        env = Env(SizeModel(50.0, 0.35), jobs if jobs is not None else [])
        self.addCleanup(env.close)
        return env

    def test_38_init_rejects_unhashable_device_and_bool_gb(self):
        env = self._env([])
        state = {
            "jobs": {}, "last_launch": {},
            "job_res_gb": {
                "listdev": {"device": [], "gb": 0.35, "t": time.time()},
                "dictdev": {"device": {}, "gb": 0.35, "t": time.time()},
                "boolgb": {"device": "nuc2", "gb": True, "t": time.time()},
                "strgb": {"device": "nuc2", "gb": "0.5", "t": time.time()},
            },
        }
        (env.tmp / "base" / "dispatcher-state.json").write_text(
            __import__("json").dumps(state), encoding="utf-8")
        d2 = disp.D()
        self.assertEqual(list(d2.job_res_gb.keys()), ["strgb"])
        self.assertEqual(d2.job_res_gb["strgb"]["gb"], 0.5)
        self.assertAlmostEqual(d2.reserved_gb["nuc2"], 0.5, places=6)

    def test_39_release_and_consume_defensive_on_bad_gb(self):
        env = self._env([])
        d = env.d
        d.job_res_gb = {"bad": {"device": "nuc2", "gb": "oops"}}
        d.reserved_gb = {"nuc2": 0.5}
        self.assertEqual(d._release_job_reservation("bad"), 0.0)
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.5, places=6)
        d.job_res_gb = {"bad": {"device": "nuc2", "gb": "oops"}}
        d._consume_job_reservations("nuc2", 0.5)
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.5, places=6)

    def test_40_reconcile_expires_future_timestamp(self):
        env = self._env([])
        d, cfg = env.d, env.cfg
        j = mkjob("fut")
        j["state"] = "running"
        d.jobs["fut"] = j
        d._reserve_for_job(cfg, j, "nuc2")
        d.job_res_gb["fut"]["t"] = time.time() + 10000.0
        d._reconcile_job_reservations()
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertNotIn("fut", d.job_res_gb)

    def test_41_set_report_missing_meta_no_release(self):
        env = self._env([])
        d = env.d
        d.last_free_gb = {"nuc2": 8.0}
        d.last_free_meta = {}
        d.reserved_gb = {"nuc2": 0.70}
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 7.0})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.70, places=6)
        self.assertAlmostEqual(d.last_free_gb["nuc2"], 7.0, places=6)
        self.assertEqual(d.last_free_meta["nuc2"]["src"], "bytes")
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 6.65})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)


class Round7FixTests(unittest.TestCase):
    """DeepSeek review findings on head 1569c70: future-dated report at, previous-report
    baseline hint, bool max_jobs, one-at-a-time wait_for_finish, persisted baseline,
    calibration anchor reset, ledger/aggregate reconcile, collect() done release."""

    def _env(self, jobs=None):
        env = Env(SizeModel(50.0, 0.35), jobs if jobs is not None else [])
        self.addCleanup(env.close)
        return env

    def test_42_config_job_cap_rejects_bool(self):
        env = self._env([])
        d, cfg = env.d, env.cfg
        cfg["devices"]["nuc2"]["max_jobs"] = True
        self.assertEqual(d._config_job_cap(cfg, "nuc2"), 0)
        cfg["devices"]["nuc2"]["max_jobs"] = False
        self.assertEqual(d._config_job_cap(cfg, "nuc2"), 0)
        cfg["devices"]["nuc2"]["max_jobs"] = 3
        self.assertEqual(d._config_job_cap(cfg, "nuc2"), 3)

    def test_43_future_dated_report_at_does_not_release_warmup(self):
        env = self._env([mkjob("w0")])
        d = env.d
        j = d.jobs["w0"]
        j["state"] = "running"; j["device"] = "nuc2"
        d.job_res_gb = {"w0": {"device": "nuc2", "gb": 0.35, "t": time.time() - 1000}}
        d.reserved_gb = {"nuc2": 0.35}
        d.last_free_gb = {"nuc2": 8.0}
        d.last_free_meta = {"nuc2": {"total": 16.0, "src": "bytes"}}
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                               "worker_alive": True, "at": time.time() + 10000})
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.35, places=6)
        self.assertIn("w0", d.job_res_gb)

    def test_44_previous_report_baseline_uses_recorded_hint(self):
        env = self._env([])
        d = env.d
        d.reports = {"nuc2": {"ram": 50.0, "worker_alive": True}}
        d.report_hint = {"nuc2": 16.0}
        d.reserved_gb = {"nuc2": 1.0}
        d._set_report("nuc2", {"ram": 60.0, "worker_alive": True}, total_hint=8.0)
        # prev baseline 8.0 on 16 GB rescaled to 4.0 on 8 GB; current 3.2 -> 0.8 GB drop released.
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.2, places=6)

    def test_45_last_free_baseline_persists_across_restart(self):
        env = self._env([])
        d = env.d
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                               "worker_alive": True})
        d.save()
        d2 = disp.D()
        self.assertAlmostEqual(d2.last_free_gb["nuc2"], 8.0, places=6)
        self.assertEqual(d2.last_free_meta["nuc2"]["src"], "bytes")
        self.assertEqual(d2.last_free_meta["nuc2"]["total"], 16.0)

    def test_46_cal_anchor_reset_while_reservations_outstanding(self):
        env = self._env([mkjob("a0")])
        d = env.d
        j = d.jobs["a0"]
        j["state"] = "running"; j["device"] = "nuc2"
        d.job_res_gb = {"a0": {"device": "nuc2", "gb": 0.35, "t": time.time()}}
        d.reserved_gb = {"nuc2": 0.35}
        # Stale anchor says 3 running; only 1 is running now (job churn while reserved).
        d.cal_anchor = {"nuc2": {"free": 8.0, "running": 3}}
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                               "worker_alive": True})
        self.assertEqual(d.cal_anchor["nuc2"]["running"], 1)
        self.assertAlmostEqual(d.cal_anchor["nuc2"]["free"], 8.0, places=6)

    def test_47_consume_reconciles_reserved_gb_with_ledger(self):
        env = self._env([])
        d = env.d
        d.job_res_gb = {"a": {"device": "nuc2", "gb": 0.5}}
        d.reserved_gb = {"nuc2": 2.0}
        d._consume_job_reservations("nuc2", 0.2)
        self.assertAlmostEqual(d.job_res_gb["a"]["gb"], 0.3, places=6)
        self.assertAlmostEqual(d.reserved_gb["nuc2"], 0.3, places=6)

    def test_48_collect_done_releases_reservation(self):
        env = self._env([mkjob("d0")])
        d, cfg = env.d, env.cfg
        j = d.jobs["d0"]
        j["state"] = "running"; j["device"] = "nuc2"; j["key"] = "d0__a1"
        j["started"] = time.time() - 10; j["last_progress"] = time.time()
        d.job_res_gb = {"d0": {"device": "nuc2", "gb": 0.35, "t": time.time()}}
        d.reserved_gb = {"nuc2": 0.35}
        d.reports["nuc2"] = {"ram": 50.0, "ram_total_gb": 16.0, "worker_alive": True,
                             "at": time.time(), "jobs": {"d0__a1": {"state": "done", "exit": 0}}}
        env.patch("PAUSED", env.tmp / "base" / "PAUSED")
        env.patch("pull_results", lambda name, dev, key, dest: None)
        outdir = env.tmp / "shared" / "d0"
        outdir.mkdir(parents=True, exist_ok=True)
        (outdir / "output.txt").write_text("ok", encoding="utf-8")
        d.collect(cfg)
        self.assertEqual(j["state"], "done")
        self.assertNotIn("nuc2", d.reserved_gb)
        self.assertFalse(d.job_res_gb)


class Round8FixTests(unittest.TestCase):
    """Round 8: input bounds and behavioral coverage for free-bytes fields, the 1.2 GB floor,
    observed_job_gb learning/persistence, and garbled totals."""

    def _env(self, jobs=None):
        env = Env(SizeModel(50.0, 0.35), jobs if jobs is not None else [])
        self.addCleanup(env.close)
        return env

    def test_49_garbled_free_bytes_ignored_and_free_bounded_to_total(self):
        # Garbled / NaN / inf / negative free-bytes fields are refused (ignored) and the live
        # percent reading is used instead; a free value above total RAM is bounded to total.
        for bad in ("nan", "inf", "garbage", float("nan"), float("inf"), -1.0):
            sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": bad})
            self.assertAlmostEqual(sz["free_gb"], 8.0, places=6, msg="bad mem_free_gb %r" % (bad,))
            self.assertEqual(sz["slots"], 19)
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 999.0})
        self.assertAlmostEqual(sz["free_gb"], 16.0, places=6)
        # Garbled ram_total_gb falls back to the conservative 8 GB default, never 16 GB.
        sz = disp.admission_sizing({"ram": 50.0, "ram_total_gb": "nan"})
        self.assertAlmostEqual(sz["total_gb"], 8.0, places=6)
        self.assertAlmostEqual(sz["free_gb"], 4.0, places=6)

    def test_50_one_point_two_gb_floor_boundary(self):
        # 8 GB worker: 8% gate headroom is 0.64 GB, so the 1.2 GB reserve is the floor.
        # At 85% used free is exactly 1.2 GB -> budget 0 -> nothing admitted.
        sz = disp.admission_sizing({"ram": 85.0, "ram_total_gb": 8.0})
        self.assertEqual(sz["floor_gb"], 1.2)
        self.assertEqual(sz["slots"], 0)
        # At 84% used free is 1.28 GB -> budget 0.08 GB -> one 0.05 GB job fits, 0.35 GB does not.
        sz = disp.admission_sizing({"ram": 84.0, "ram_total_gb": 8.0}, job_ram_gb=0.05)
        self.assertEqual(sz["slots"], 1)
        sz = disp.admission_sizing({"ram": 84.0, "ram_total_gb": 8.0})
        self.assertEqual(sz["slots"], 0)

    def test_51_observed_job_gb_learned_and_persisted(self):
        env = self._env([mkjob("o0")])
        d = env.d
        # Steady-state baseline: no running jobs, 8.0 GB free on a 16 GB worker.
        d._set_report("nuc2", {"ram": 50.0, "ram_total_gb": 16.0, "mem_free_gb": 8.0,
                               "worker_alive": True, "at": time.time()})
        # One job starts and free RAM drops 0.3 GB -> observed per-job size 0.3 GB.
        j = d.jobs["o0"]
        j["state"] = "running"; j["device"] = "nuc2"
        d._set_report("nuc2", {"ram": 51.875, "ram_total_gb": 16.0, "mem_free_gb": 7.7,
                               "worker_alive": True, "at": time.time() + 1})
        self.assertAlmostEqual(d.observed_job_gb["nuc2"], 0.3, places=6)
        # save() persists it and a fresh D() restores it.
        d.save()
        d2 = disp.D()
        self.assertAlmostEqual(d2.observed_job_gb["nuc2"], 0.3, places=6)


def main():
    print("dispatcher copy:", STAGED)
    print("dispatcher.py bytes:", (STAGED / "device-router" / "dispatcher.py").stat().st_size)
    unittest.main(verbosity=2)


if __name__ == "__main__":
    main()
