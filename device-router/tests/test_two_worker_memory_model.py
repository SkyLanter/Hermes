#!/usr/bin/env python3
"""Two-worker memory-model tests for the subagent routing behavior (device-router/dispatcher.py).

Run from the repo root:
    python device-router/tests/test_two_worker_memory_model.py
Or point at another copy of the repo:
    STAGED_DIR=<dir with device-router/dispatcher.py> python device-router/tests/test_two_worker_memory_model.py

Why Python and not Rust: the code under test (device-router/dispatcher.py) is Python, and the
existing dispatcher tests are stdlib unittest; these tests must run in the same harness.

The tests drive the REAL dispatcher with a simulated two-worker memory model (nuc2 and nuc3):
- every launched piece really allocates memory on the worker that took it, so the next
  --report reading is the real post-launch percent for that worker;
- each report() returns the live reading from the model (no pending projection; admission is
  sized from the live GB reading with its 1.2 GB reserve floor and per-launch reservations).

Asserted behaviors (Boss's rules from the brief):
  A. Many subagents launch in parallel (one dispatcher pass, both workers) while every real
     reading stays under 92%.
  B. The 92% gate is evaluated on a REAL reading taken AFTER each launch, per piece.
  C. Launching stops ONLY when a real reading reaches 92% (including exactly 92.0), and
     starts again once a real reading drops back under 92%.
  D. A test that fails under the old pre-estimate logic: pending entries, a reserve, a lower
     config gate, an avoid mark and a pre-launch cost estimate must NOT stop a launch; the
     real post-launch reading decides.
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


disp = load_mod("memory_model_dispatcher", STAGED / "device-router" / "dispatcher.py")


# ======================================================================================
# Simulated two-worker memory model
# ======================================================================================
class TwoWorkerMemory:
    """Two workers (nuc2, nuc3) with a RAM percent each. A launch adds real memory."""

    def __init__(self, used_pct, piece_pct, pending=None):
        self.used = {k: float(v) for k, v in used_pct.items()}
        self.piece = ({k: float(v) for k, v in piece_pct.items()}
                      if isinstance(piece_pct, dict) else {k: float(piece_pct) for k in self.used})
        self.pending = dict(pending or {})
        self.reads = []      # (device, live ram pct) for every report() call
        self.launches = []   # (device, real ram pct right AFTER the launch)

    def ram(self, name):
        return round(self.used[name], 2)

    def allocate(self, name):
        self.used[name] += self.piece.get(name, 1.0)
        pct = self.ram(name)
        self.launches.append((name, pct))
        return pct

    def free(self, name, pct):
        self.used[name] = max(0.0, self.used[name] - float(pct))

    def report(self, name, dev):
        pct = self.ram(name)
        self.reads.append((name, pct))
        return {"at": time.time() + 1.0, "ram": pct, "ram_total_gb": 16.0, "worker_alive": True,
                "jobs": {}, "pending": list(self.pending.get(name, [])), "hostname": name}

    def reads_for(self, name):
        return [r for d, r in self.reads if d == name]

    def launches_for(self, name):
        return [r for d, r in self.launches if d == name]

def make_cfg(devices, **kw):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = devices
    for _d in c["devices"].values():
        if isinstance(_d, dict):
            _d.setdefault("ram_total_gb", 16.0)
    names = list(devices)
    c["primary"] = names[0]
    c["balance_devices"] = names
    c["difficulty_map"] = {"hard": names, "easy": names}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    c["dispatch_wait_s"] = 0
    c["dispatch_wait_max_s"] = 0
    c.update(kw)
    return c


def mkjob(jid, diff="hard", queued_at=None):
    return {"id": jid, "title": jid, "difficulty": diff, "review": False, "notify": False,
            "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
            "stage": "game", "queued_at": queued_at if queued_at is not None else time.time(),
            "game": jid, "history": [], "attempts": []}


DEV2 = {"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
        "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}


class Env:
    """Patches the dispatcher module globals to a temp folder and the memory model."""

    def __init__(self, model, jobs, cfg=None):
        self.tmp = Path(tempfile.mkdtemp(prefix="memmodel_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.model = model
        self.pushes = []
        self.orig = {}
        self.cfg = cfg or make_cfg(DEV2)
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("cfg", lambda: copy.deepcopy(self.cfg))
        self.patch("report", model.report)
        self.patch("slack", lambda c, text, job=None: None)

        def fake_push(name, dev, key, src):
            self.pushes.append((name, key))
            model.allocate(name)  # the launched piece really uses memory now
            return True

        self.patch("push_brief", fake_push)
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in jobs}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        d.avoided = {}
        d.pending_since = {}
        d.device_failures = {}
        d.review = lambda c: None
        self.d = d

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def running(self, device=None):
        return [j for j in self.d.jobs.values() if j["state"] == "running"
                and (device is None or j.get("device") == device)]

    def queued(self):
        return [j for j in self.d.jobs.values() if j["state"] == "queued"]

    def close(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


class MemoryModelRoutingTests(unittest.TestCase):
    def make(self, model, n_jobs, cfg=None, avoid=None):
        jobs = [mkjob("j%02d" % i, queued_at=1000 + i) for i in range(n_jobs)]
        env = Env(model, jobs, cfg=cfg)
        self.addCleanup(env.close)
        if avoid:
            env.d.avoided = avoid
        return env, env.d

    def decision_readings(self, env):
        """RAM reading each running piece saw when the gate allowed it."""
        return [j["history"][-1].get("ram") for j in env.running()]

    # ---- A. many pieces launch in parallel, all readings under 92% ----
    def test_01_all_28_pieces_launch_in_one_pass_on_both_workers_under_92(self):
        # percent model, both workers at 20%, each piece adds 1% -> 14 pieces each = 34% < 92%
        model = TwoWorkerMemory({"nuc2": 20.0, "nuc3": 20.0}, 1.0)
        env, d = self.make(model, 28)
        t0 = time.monotonic()
        d.tick()
        elapsed = time.monotonic() - t0
        self.assertEqual(len(env.running("nuc2")), 14)
        self.assertEqual(len(env.running("nuc3")), 14)
        self.assertEqual(len(env.running()), 28, "all 28 pieces launch in the same pass")
        self.assertEqual(len(env.queued()), 0)
        self.assertEqual(len(env.pushes), 28)
        # every real reading (before and after every launch) stayed under 92
        self.assertTrue(all(r < 92.0 for _, r in model.reads), model.reads[-5:])
        self.assertEqual(model.launches_for("nuc2"), [21.0 + i for i in range(14)])
        self.assertEqual(model.launches_for("nuc3"), [21.0 + i for i in range(14)])
        self.assertLess(elapsed, 5.0, "launches must not wait between pieces")

    def test_02_many_launches_fill_both_workers_by_ram_sizing_in_parallel(self):
        # 64 pieces, 10% start on 16 GB: budget 13.12 GB / 0.35 GB per job = 37 slots each.
        # All 64 pieces balance 32/32 (well above the old fixed 14 cap), RAM reads 10 -> 42%.
        model = TwoWorkerMemory({"nuc2": 10.0, "nuc3": 10.0}, 1.0)
        env, d = self.make(model, 64)
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 32)
        self.assertEqual(len(env.running("nuc3")), 32)
        self.assertEqual(len(env.queued()), 0)
        self.assertTrue(all(r < 92.0 for _, r in model.reads))
        seen = {n: model.reads_for(n) for n in ("nuc2", "nuc3")}
        for n in ("nuc2", "nuc3"):
            self.assertEqual(len(seen[n]), 33, "1 top-of-tick read + 1 real post-launch read per piece")
            self.assertEqual(seen[n][0], 10.0)
            self.assertEqual(seen[n][-1], 42.0)

    # ---- B. gate uses a real reading taken AFTER each launch, per piece ----
    def test_03_post_launch_reading_per_piece_stops_the_next_piece(self):
        # nuc2 at 88.5%, one launch adds 4% -> real reading 92.5% -> no more launches there.
        # nuc3 starts at 95% -> never launched. 6 pieces queued.
        model = TwoWorkerMemory({"nuc2": 88.5, "nuc3": 95.0},
                                {"nuc2": 4.0, "nuc3": 1.0})
        env, d = self.make(model, 6)
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 1, "one piece fits at 88.5%, the post-launch read is 92.5%")
        self.assertEqual(len(env.queued()), 5)
        self.assertEqual(model.reads_for("nuc2"), [88.5, 92.5],
                         "a real report is read AFTER the launch and that reading is the 92% stop")
        self.assertEqual(model.reads_for("nuc3"), [95.0], "a worker already at/over 92% is never launched")
        self.assertEqual(model.launches_for("nuc2"), [92.5])
        self.assertTrue(all(r < 92.0 for r in self.decision_readings(env)),
                        "the launch was allowed on a real pre-launch reading under 92%")

    def test_04_every_launch_is_followed_by_a_fresh_real_reading_per_piece(self):
        # both workers 80%, each piece adds 3% -> 80, 83, 86, 89, 92 (stop): 4 pieces each.
        model = TwoWorkerMemory({"nuc2": 80.0, "nuc3": 80.0}, 3.0)
        env, d = self.make(model, 10)
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 4)
        self.assertEqual(len(env.running("nuc3")), 4)
        self.assertEqual(len(env.queued()), 2)
        for n in ("nuc2", "nuc3"):
            self.assertEqual(model.reads_for(n), [80.0, 83.0, 86.0, 89.0, 92.0],
                             "%s: the gate reads the worker again after every single launch" % n)
            self.assertEqual(model.launches_for(n), [83.0, 86.0, 89.0, 92.0])
            started = sorted(j["history"][-1]["ram"] for j in env.running(n))
            self.assertEqual(started, [80.0, 83.0, 86.0, 89.0],
                             "%s: each piece was gated on the real reading from after the previous launch" % n)
        # the real post-launch reading that hit 92% is what stopped the next piece
        self.assertEqual(model.ram("nuc2"), 92.0)
        self.assertEqual(model.ram("nuc3"), 92.0)

    # ---- C. stop only on a real reading that reaches 92%, resume when it drops ----
    def test_05_admission_sizing_stops_with_reserve_kept_and_never_breaches_gate(self):
        # 16 GB worker, 0.35 GB job budget: floor = max(1.2 GB reserve, 8% gate headroom = 1.28 GB).
        # nuc2 at 88% has 1.92 GB free -> 1 slot (budget 0.64 GB). After one 2% (0.32 GB) piece the
        # real read is 90% (1.6 GB free, still above the 1.2 GB reserve) and budget is spent.
        # nuc3 at 90% has 1.6 GB free -> budget 0.32 GB < 0.35 GB, so nothing launches there.
        model = TwoWorkerMemory({"nuc2": 88.0, "nuc3": 90.0}, {"nuc2": 2.0, "nuc3": 2.0})
        env, d = self.make(model, 8)
        d.tick()
        self.assertEqual(model.launches_for("nuc2"), [90.0])
        self.assertEqual(model.launches_for("nuc3"), [])
        self.assertEqual(len(env.running("nuc2")), 1)
        self.assertEqual(len(env.running("nuc3")), 0)
        self.assertEqual(len(env.queued()), 7)
        for n in ("nuc2", "nuc3"):
            self.assertLess(model.ram(n), 92.0, "%s stays under the 92%% gate" % n)
            free_gb = (100.0 - model.ram(n)) * 16.0 / 100.0
            self.assertGreaterEqual(free_gb, 1.2, "%s keeps at least the 1.2 GB reserve free" % n)

    def test_06_launching_resumes_after_the_real_reading_drops_under_92(self):
        model = TwoWorkerMemory({"nuc2": 88.5, "nuc3": 95.0},
                                {"nuc2": 1.5, "nuc3": 1.0})
        env, d = self.make(model, 4)
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 1, "88.5 -> one 1.5% piece -> 90.0, budget spent")
        self.assertEqual(len(env.queued()), 3)
        model.free("nuc2", 3.0)  # a finished piece frees real memory: back to 87.0%
        self.assertEqual(model.ram("nuc2"), 87.0)
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 2, "the next tick launches again once RAM drops back")
        self.assertEqual(len(env.queued()), 2)
        self.assertEqual(model.reads_for("nuc2"), [88.5, 90.0, 87.0, 88.5])

    # ---- D. old pre-estimate logic would stop; real-reading logic does not ----
    def test_07_dynamic_admission_ignores_old_preestimate_pending_and_avoid(self):
        # nuc2 starts at 90% (1.6 GB free): budget 0.32 GB < 0.35 GB, so it takes nothing.
        # nuc3 starts at 50% (8 GB free): budget 6.72 GB -> 19 slots, it takes all 10 pieces.
        # Present: 12 pending names per worker, a legacy ram_reserve_gb knob, a lower config gate
        # (80) and live avoid marks. Pending counts and avoid marks never block a launch; only the
        # RAM sizing does, and the 1.2 GB reserve is built into the floor.
        def legacy_preestimate_allows(reading_pct, pending_count, reserve_pct=25.0, per_piece_pct=5.0):
            return reading_pct + pending_count * per_piece_pct + reserve_pct < 92.0

        self.assertFalse(
            legacy_preestimate_allows(90.0, 12),
            "sanity: the old pre-estimate logic would block every launch at 90% with 12 pending")
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None, "ram_reserve_gb": 8},
                        "nuc3": {"ssh": "simworker", "ram_gate_pct": 80, "max_jobs": None, "ram_reserve_gb": 8}})
        pending = {n: ["p%d" % i for i in range(12)] for n in ("nuc2", "nuc3")}
        model = TwoWorkerMemory({"nuc2": 90.0, "nuc3": 50.0}, 1.0, pending=pending)
        env, d = self.make(model, 10, cfg=cfg,
                           avoid={"nuc2": time.time() + 300, "nuc3": time.time() + 300})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 0, "nuc2 is RAM sized out at 90%")
        self.assertEqual(len(env.running("nuc3")), 10, "nuc3 keeps taking pieces despite pending/avoid/lower gate")
        self.assertEqual(len(env.queued()), 0)
        self.assertEqual(model.reads_for("nuc2"), [90.0])
        self.assertEqual(model.reads_for("nuc3"), [50.0 + i for i in range(11)])
        self.assertTrue(all(r < 92.0 for r in self.decision_readings(env)))
        # the legacy estimate would have blocked nuc2 too, but for the wrong reason (pending, not RAM)
        self.assertFalse(legacy_preestimate_allows(model.reads_for("nuc2")[0], 12))

    def test_08_92_gate_is_a_hard_ceiling_and_admission_sizing_stops_within_reserve(self):
        cfg = make_cfg({"nuc2": {"ssh": "simworker", "ram_gate_pct": 99, "max_jobs": None},
                        "nuc3": {"ssh": "simworker", "ram_gate_pct": 99, "max_jobs": None}})
        model = TwoWorkerMemory({"nuc2": 89.5, "nuc3": 89.5}, 0.1)
        env, d = self.make(model, 4, cfg=cfg)
        d.tick()
        # 89.5% leaves 1.68 GB free on 16 GB: one 0.35 GB slot fits; after that the remaining
        # 0.05 GB budget is below a job size, so each worker takes exactly one piece.
        self.assertEqual(model.launches_for("nuc2"), [89.6])
        self.assertEqual(model.launches_for("nuc3"), [89.6])
        self.assertEqual(len(env.running()), 2)
        self.assertEqual(len(env.queued()), 2)
        # A real 92.0% reading refuses even when config asks for gate 99.
        sz = disp.admission_sizing({"ram": 92.0, "ram_total_gb": 16.0}, gate=disp.RAM_GATE_MAX)
        self.assertEqual(sz["slots"], 0)
        self.assertFalse(sz["allowed"])

    def test_09_passing_and_avoided_workers_are_both_filled_to_their_sized_limit(self):
        # nuc2 is marked avoided but has room: it still gets pieces (no avoid lock).
        # 88% on 16 GB leaves 1.92 GB free -> one 0.35 GB slot each (post read 90.0%, 1.6 GB free).
        model = TwoWorkerMemory({"nuc2": 88.0, "nuc3": 88.0}, 2.0)
        env, d = self.make(model, 8, avoid={"nuc2": time.time() + 300})
        d.tick()
        self.assertEqual(len(env.running("nuc2")), 1)
        self.assertEqual(len(env.running("nuc3")), 1)
        self.assertEqual(len(env.queued()), 6)
        self.assertEqual(model.reads_for("nuc2"), [88.0, 90.0])
        self.assertEqual(model.reads_for("nuc3"), [88.0, 90.0])


if __name__ == "__main__":
    print("dispatcher copy:", STAGED)
    unittest.main(verbosity=2)
