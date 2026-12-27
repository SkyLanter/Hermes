#!/usr/bin/env python3
"""Orphan queued job dir adoption tests for device-router/dispatcher.py.

Run from the repo root:
    python device-router/tests/test_orphan_adoption.py
Or override the copy under test:
    STAGED_DIR=<dir with device-router/dispatcher.py> python device-router/tests/test_orphan_adoption.py

Stdlib unittest only. Covers:
  A. queued job dir missing from dispatcher-state.json jobs map is re-adopted and routed in one tick
  B. re-adoption persists to dispatcher-state.json and gives the job a start/attempt record
  C. queued orphan with no room yet is adopted, saved, and routed once a worker has room
  D. known jobs and non-queued dirs are never re-adopted; stale runtime fields are dropped
  E. idempotent: a second tick does not duplicate history or re-adopt
  F. paused dispatcher leaves orphans alone
"""
import copy
import importlib.util
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def find_staged():
    cands = [os.environ.get("STAGED_DIR", ""), str(HERE.parents[1]) if len(HERE.parents) > 1 else ""]
    for c in cands:
        if c and (Path(c) / "device-router" / "dispatcher.py").exists():
            return Path(c)
    raise RuntimeError("dispatcher copy not found; checked: %r" % (cands,))


STAGED = find_staged()


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


disp = load_mod("staged_dispatcher_orphans", STAGED / "device-router" / "dispatcher.py")


class FakeReports:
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
    c["dispatch_wait_s"] = 0
    c["dispatch_wait_max_s"] = 0
    c.update(kw)
    return c


DEV2 = {"nuc2": {"ssh": "nuc2", "ram_gate_pct": 92, "max_jobs": None},
        "nuc3": {"ssh": "nuc3", "ram_gate_pct": 92, "max_jobs": None}}


def write_job(shared, jid, state="queued", brief=True, **extra):
    d = shared / jid
    d.mkdir(parents=True, exist_ok=True)
    if brief:
        (d / "brief.md").write_text("# job " + jid + "\n\ndifficulty: hard\n", encoding="utf-8")
    st = {"id": jid, "title": jid, "difficulty": "hard", "review": True, "notify": False,
          "state": state, "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
          "stage": "", "queued_at": time.time() - 60, "game": jid, "history": [], "attempts": []}
    st.update(extra)
    (d / "status.json").write_text(json.dumps(st, indent=1), encoding="utf-8")
    return d


class OrphanEnv:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="orph_disp_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.pushes = []
        self.slacks = []
        self.orig = {}

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def install(self, cfg, jobs, reports, seed_state=None):
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("PAUSED", self.tmp / "PAUSED")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        self.patch("report", reports)
        self.patch("slack", lambda c, text, job=None: self.slacks.append(text))

        def fake_push(name, dev, key, src):
            self.pushes.append((name, key))
            return True

        self.patch("push_brief", fake_push)
        if seed_state is not None:
            (self.tmp / "base" / "dispatcher-state.json").write_text(
                json.dumps(seed_state), encoding="utf-8")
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
        return d

    def shared(self):
        return self.tmp / "shared"

    def state(self):
        return json.loads((self.tmp / "base" / "dispatcher-state.json").read_text(encoding="utf-8"))

    def logtext(self):
        p = self.tmp / "base" / "dispatcher.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""

    def running(self):
        return [j for j in self.d.jobs.values() if j["state"] == "running"]

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


class TestOrphanQueuedAdoption(unittest.TestCase):
    def make(self, cfg=None, jobs=None, rams=None, seed_state=None):
        env = OrphanEnv()
        self.addCleanup(env.restore)
        rep = FakeReports(rams if rams is not None else {"nuc2": 50, "nuc3": 50})
        d = env.install(cfg or make_cfg(DEV2), jobs or [], rep, seed_state=seed_state)
        return env, d, rep

    def test_1_orphan_queued_dir_missing_from_state_is_adopted_and_routed(self):
        env, d, rep = self.make(seed_state={"jobs": {}})
        jid = "20261226-120000-o-aaaa1111-p1s1"
        write_job(env.shared(), jid, state="queued")
        self.assertEqual(d.jobs, {}, "precondition: dispatcher state does not know the orphan")
        d.tick()
        self.assertIn(jid, d.jobs, "orphan queued dir must be re-added to the jobs map")
        j = d.jobs[jid]
        self.assertEqual(j["state"], "running", "adopted orphan must be routed in the same tick")
        self.assertIn(j.get("device"), ("nuc2", "nuc3"))
        self.assertEqual(env.pushes, [(j["device"], jid + "__a1")], "orphan must get a real worker push")
        self.assertEqual(len(env.running()), 1)
        self.assertTrue(any(h.get("event") == "adopted-orphan" for h in j["history"]))
        self.assertIn("ADOPT-ORPHAN " + jid, env.logtext())
        st = json.loads((env.shared() / jid / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(st["state"], "running")
        self.assertEqual(st["key"], jid + "__a1")
        saved = env.state()
        self.assertIn(jid, saved["jobs"], "adoption must be saved to dispatcher-state.json")
        self.assertEqual(saved["jobs"][jid]["state"], "running")

    def test_2_adoption_survives_a_fresh_state_load(self):
        env, d, rep = self.make(seed_state={"jobs": {}})
        jid = "20261226-120100-o-bbbb2222-p1s1"
        write_job(env.shared(), jid, state="queued")
        d.tick()
        self.assertIn(jid, env.state()["jobs"])
        fresh = disp.D()
        self.assertIn(jid, fresh.jobs, "a new dispatcher built from saved state must know the adopted job")
        self.assertEqual(fresh.jobs[jid]["state"], "running")

    def test_3_orphan_adopted_with_no_room_then_routed_when_room_opens(self):
        env, d, rep = self.make(rams={"nuc2": [95, 50], "nuc3": [95, 50]}, seed_state={"jobs": {}})
        jid = "20261226-120200-o-cccc3333-p1s1"
        write_job(env.shared(), jid, state="queued")
        d.tick()
        self.assertIn(jid, d.jobs, "orphan must be adopted even when no worker has room")
        self.assertEqual(d.jobs[jid]["state"], "queued")
        self.assertEqual(env.pushes, [])
        self.assertIn(jid, env.state()["jobs"])
        d.tick()
        self.assertEqual(d.jobs[jid]["state"], "running", "adopted orphan must route once room opens")
        self.assertEqual(len(env.pushes), 1)

    def test_4_known_job_and_non_queued_dirs_are_not_adopted(self):
        known = {"id": "20261226-120300-o-dddd4444-p1s1", "title": "known", "difficulty": "easy",
                 "review": False, "notify": False, "state": "running", "attempt": 1, "counted_attempts": 1,
                 "retries": 0, "review_loops": 0, "stage": "", "queued_at": time.time() - 120,
                 "game": "known", "device": "nuc2", "key": "k", "started": time.time() - 10,
                 "history": [], "attempts": []}
        env, d, rep = self.make(jobs=[known], seed_state={"jobs": {"20261226-120300-o-dddd4444-p1s1": known}})
        write_job(env.shared(), "20261226-120400-o-eeee5555-p1s1", state="done")
        write_job(env.shared(), "20261226-120500-o-ffff6666-p1s1", state="failed")
        write_job(env.shared(), "20261226-120600-o-gggg7777-p1s1", state="running")
        nodir = env.shared() / "20261226-120700-o-hhhh8888-p1s1"
        nodir.mkdir(parents=True, exist_ok=True)
        (nodir / "brief.md").write_text("no status file\n", encoding="utf-8")
        d.tick()
        for jid in ("20261226-120400-o-eeee5555-p1s1", "20261226-120500-o-ffff6666-p1s1",
                    "20261226-120600-o-gggg7777-p1s1", "20261226-120700-o-hhhh8888-p1s1"):
            self.assertNotIn(jid, d.jobs, "only state=queued dirs may be adopted")
        self.assertIn("20261226-120300-o-dddd4444-p1s1", d.jobs)
        self.assertEqual([h.get("event") for h in d.jobs["20261226-120300-o-dddd4444-p1s1"]["history"]],
                         [], "a known job is never re-adopted")

    def test_5_stale_runtime_fields_are_cleared_and_not_routed_to_old_device(self):
        env, d, rep = self.make(seed_state={"jobs": {}})
        jid = "20261226-120800-o-iiii9999-p1s1"
        write_job(env.shared(), jid, state="queued", device="scar", key="old__a1", started=1.0,
                  last_progress=2.0, stalled=True, ended=3.0, reason="old")
        d.tick()
        j = d.jobs[jid]
        self.assertEqual(j["state"], "running")
        self.assertIn(j["device"], ("nuc2", "nuc3"), "stale scar device must be replaced by a real worker")
        self.assertEqual(j["key"], jid + "__a1")
        self.assertNotIn("scar", [p[0] for p in env.pushes])
        self.assertNotIn("ended", j)
        self.assertNotIn("reason", j)

    def test_6_queued_dir_without_brief_is_skipped_with_log(self):
        env, d, rep = self.make(seed_state={"jobs": {}})
        jid = "20261226-120900-o-jjjj0000-p1s1"
        write_job(env.shared(), jid, state="queued", brief=False)
        d.tick()
        self.assertNotIn(jid, d.jobs)
        self.assertIn("ADOPT-SKIP " + jid, env.logtext())
        self.assertEqual(env.pushes, [])

    def test_7_second_tick_does_not_duplicate_adoption(self):
        env, d, rep = self.make(seed_state={"jobs": {}})
        jid = "20261226-121000-o-kkkk1111-p1s1"
        write_job(env.shared(), jid, state="queued")
        d.tick()
        d.tick()
        adopted = [h for h in d.jobs[jid]["history"] if h.get("event") == "adopted-orphan"]
        self.assertEqual(len(adopted), 1, "adoption must happen exactly once")
        self.assertEqual(len(env.pushes), 1, "already routed job must not be dispatched twice")

    def test_8_paused_dispatcher_leaves_orphans_alone(self):
        env, d, rep = self.make(seed_state={"jobs": {}})
        jid = "20261226-121100-o-llll2222-p1s1"
        write_job(env.shared(), jid, state="queued")
        (env.tmp / "PAUSED").write_text("paused", encoding="utf-8")
        d.tick()
        self.assertNotIn(jid, d.jobs)
        self.assertEqual(env.pushes, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
