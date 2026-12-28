#!/usr/bin/env python3
"""Repro check for the device-router queue fix (o-26a0956a3ed0-p1s1, PR #23).

Runs two cases against device-router/dispatcher.py and prints one line each:
  A. PILE-UP (regression check): NUC 2 at 60% RAM with 6 pending pieces, NUC 3 full at 95%.
     The router dispatches one piece at a time on the fresh RAM reading, never sitting queued.
  B. WAIT-LOOP: both workers start full at 95%. NUC 3 frees to 50% during the short wait loop,
     so the piece dispatches in the same tick the moment room opens. No avoid mark is used or
     honored (Boss Dec 26 rule: one at a time as room opens, no avoid mark).

Usage: python device-router/tests/repro_queue_fix.py   (exit 0 = both cases dispatch)
"""
import copy
import importlib.util
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
DISP = HERE.parent / "dispatcher.py"


def load():
    spec = importlib.util.spec_from_file_location("repro_dispatcher", str(DISP))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def main():
    disp = load()
    tmp = Path(tempfile.mkdtemp(prefix="repro-queue-"))
    orig = {k: getattr(disp, k) for k in ("BASE", "SHARED", "QUEUE", "DROPPED", "PAUSED", "STATEF", "LOG", "cfg", "report", "slack", "push_brief")}
    pushes = []

    def fake_report(rams):
        def r(name, dev):
            v = rams.get(name, 50)
            if isinstance(v, list):
                ram = v.pop(0) if len(v) > 1 else v[0]
            else:
                ram = v
            return {"at": time.time() + 1.0, "ram": ram, "worker_alive": True, "jobs": {},
                    "pending": ["p1", "p2", "p3", "p4", "p5", "p6"] if name == "nuc2" else [], "hostname": name}
        return r

    def mkjob(jid, queued_at):
        return {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
                "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0, "review_loops": 0,
                "stage": "", "queued_at": queued_at, "game": "", "history": [], "attempts": []}

    case = {"n": 0}

    def setup(rams, jobs):
        case["n"] += 1
        root = tmp / ("case%d" % case["n"])
        disp.BASE = root / "base"; disp.SHARED = root / "shared"; disp.QUEUE = root / "queue"
        disp.DROPPED = root / "dropped"; disp.STATEF = root / "base" / "dispatcher-state.json"
        disp.PAUSED = root / "base" / "PAUSED"
        disp.LOG = root / "base" / "dispatcher.log"
        disp.slack = lambda c, text, job=None: None
        disp.push_brief = lambda name, dev, key, src: (pushes.append((name, key)) or True)
        disp.report = fake_report(rams)
        cfg = copy.deepcopy(disp.DEFAULT_CFG)
        cfg["devices"] = {"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None},
                          "nuc3": {"local": True, "ram_gate_pct": 92, "max_jobs": None}}
        cfg["primary"] = "nuc2"; cfg["balance_devices"] = ["nuc2", "nuc3"]
        cfg["difficulty_map"] = {"hard": ["nuc2", "nuc3"], "easy": ["nuc2", "nuc3"]}
        cfg["slack"] = dict(cfg["slack"], enabled=False)
        cfg["review"] = dict(cfg["review"], enabled=False)
        cfg["batch_launch"] = False
        cfg["dispatch_wait_s"] = 0.01; cfg["dispatch_wait_max_s"] = 0.2
        disp.cfg = lambda: copy.deepcopy(cfg)
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in jobs}; d.last_launch = {}; d.reports = {}
        d.down_since = {}; d.last_status_post = 0; d.review = lambda c: None
        return d, cfg

    ok = True
    try:
        pushes.clear()
        d, cfg = setup({"nuc2": [60, 65, 70, 75, 80, 85, 90], "nuc3": 95},
                       [mkjob("j%d" % i, 1000 + i) for i in range(6)])
        d.tick()
        running = [j for j in d.jobs.values() if j["state"] == "running" and j.get("device") == "nuc2"]
        queued = [j for j in d.jobs.values() if j["state"] == "queued"]
        a_ok = len(running) == 6 and not queued
        ok = ok and a_ok
        print("A PILE-UP: %s (running on nuc2=%d, queued=%d)" % ("PASS" if a_ok else "FAIL", len(running), len(queued)))

        pushes.clear()
        # Both workers start full; nuc3 frees to 50% during the wait loop.
        d, cfg = setup({"nuc2": 95, "nuc3": [95, 95, 50, 50, 50]}, [mkjob("j1", 1000)])
        t0 = time.time()
        d.tick()
        elapsed = time.time() - t0
        running = [j for j in d.jobs.values() if j["state"] == "running" and j.get("device") == "nuc3"]
        queued = [j for j in d.jobs.values() if j["state"] == "queued"]
        b_ok = len(running) == 1 and not queued and elapsed < 1.0
        ok = ok and b_ok
        print("B WAIT-LOOP: %s (running on nuc3=%d, queued=%d, %.2fs)" % (
            "PASS" if b_ok else "FAIL", len(running), len(queued), elapsed))
    finally:
        for k, v in orig.items():
            setattr(disp, k, v)
        shutil.rmtree(tmp, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
