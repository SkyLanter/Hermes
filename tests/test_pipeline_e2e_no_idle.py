#!/usr/bin/env python3
"""End-to-end pipeline run with no manual step and no idle worker while pieces wait.

Run: python -m unittest tests.test_pipeline_e2e_no_idle -v

A brand new work plan (what the orchestrator saves for a board item) flows through the real
code of both programs in one process, with temp folders only:

  1. orchestrator.advance -> writes the phase-1 briefs into the queue. With two workers that
     each report free slots in device-router-status.json, EVERY ready piece is queued in one
     tick (the old code queued only one piece per worker per tick).
  2. device-router dispatcher.tick -> real intake reads those briefs, creates the job folders,
     launches each piece to a fake local worker (its push is the real push_brief into the
     dispatcher inbox), collect and the Hermes self-review gate run on the worker result.
  3. orchestrator.advance -> records the finished pieces, queues the phase-2 check piece the
     moment its inputs passed, then marks the plan done and write_summary reports it
     (RESULTS-FOR-HERMES.md carries the work id, "done (N/N)" and "Verdict: PASS").

Only the worker report (RAM/job state), the worker result files and the live-only review_gate
sibling module are stand-ins; every queue, dispatch, review and report step is the repo code.
"""
import importlib.util
import json
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
ORCH_DIR = REPO / "orchestrator"
DISPATCHER = REPO / "device-router" / "dispatcher.py"
sys.path.insert(0, str(ORCH_DIR))
import hyper_proactive as hp  # noqa: E402


def _load_orchestrator():
    """orchestrator.py imports the live review_gate module, which is not in this repo copy."""
    added = []
    if "review_gate" not in sys.modules:
        g = types.ModuleType("review_gate")
        g.load_settings = lambda p: {}
        g.collect = lambda *a, **k: None
        g.sticky = lambda plan: False
        g.reason = lambda plan: ""
        g.tick = lambda plan, cfg, slot_busy=False, refuse=None, start_review=None: "done"
        g.filter_reports = lambda plan, reports, cfg, name: reports
        g.result_tag = lambda plan, cfg: "result"
        g.status_line = lambda plan: ""
        sys.modules["review_gate"] = g
        added.append("review_gate")
    if "review_runner" not in sys.modules:
        r = types.ModuleType("review_runner")
        r.busy = lambda d: False
        r.unsupported = lambda rv: ""
        r.launch = lambda od, pl, folders: None
        sys.modules["review_runner"] = r
        added.append("review_runner")
    was_orchestrator = sys.modules.pop("orchestrator", None)
    import orchestrator
    for name in added:
        sys.modules.pop(name, None)
    if was_orchestrator is None:
        sys.modules.pop("orchestrator", None)
    else:
        sys.modules["orchestrator"] = was_orchestrator
    return orchestrator


O = _load_orchestrator()


def load_dispatcher(home: Path):
    """Load dispatcher.py with every base path pointed at a temp folder for this test."""
    env = {
        "DEVICE_ROUTER_BASE": str(home / "base"),
        "DEVICE_ROUTER_SHARED": str(home / "shared"),
        "DEVICE_ROUTER_JOBS_LOCAL": str(home / "jobs-local"),
        "DEVICE_ROUTER_HERMES_HOME": str(home / "hermes-home"),
    }
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        spec = importlib.util.spec_from_file_location("dispatcher_e2e", DISPATCHER)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


PIECE_RESULT = (
    "Verdict: PASS\n\n"
    "Ran on nuc2.\n\n"
    "What changed:\n"
    "- finished the assigned piece in the temporary workspace\n\n"
    "Verified:\n"
    "- python -m unittest tests.test_pipeline_e2e_no_idle: passed\n\n"
    "Self-score: 9.2/10\n"
    "Completed 5 loops\n"
)


class PipelineNoIdleE2E(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        home = Path(self.tmp.name)
        self.home = home
        self.shared = home / "shared"
        self.queue = self.shared / "queue"
        self.od = self.shared / "orchestrator"
        (self.od / "plans").mkdir(parents=True)
        (self.od / "inbox").mkdir()
        (self.od / "processed").mkdir()
        self.queue.mkdir(parents=True)
        self.mod = load_dispatcher(home)
        self.base = self.mod.BASE
        self.jobs_local = self.mod.JOBS_LOCAL
        self.base.mkdir(parents=True, exist_ok=True)
        cfg = {
            "enabled": True,
            "devices": {
                "nuc": {"local": True, "head": True, "ram_gate_pct": 92, "max_jobs": None},
                # Workers are remote (ssh) devices: local:true marks the dispatcher host (NUC 1),
                # which is a head device and never takes jobs. push/pull are faked below.
                "nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
                "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
            },
            "primary": "nuc2",
            "balance_devices": ["nuc2", "nuc3"],
            "difficulty_map": {"hard": ["nuc2", "nuc3"], "easy": ["nuc2", "nuc3"]},
            "slack": {"enabled": False},
            "dispatch_wait_s": 0.01,
            "dispatch_wait_max_s": 0.05,
            "batch_launch": False,
        }
        (self.base / "config.json").write_text(json.dumps(cfg), encoding="utf-8")

        # Two online workers, both reporting 0 jobs: 14 free slots each, 28 in total.
        self.write_status({"nuc": "54.2% RAM, 0 jobs, head only, no dispatched jobs",
                           "nuc2": "30.0% RAM, 0 jobs",
                           "nuc3": "31.0% RAM, 0 jobs"})
        # Fake worker fleet: key -> state (running/done), key -> device. The dispatcher's own
        # status file is overwritten by every tick, so the fake report mirrors live job counts.
        self.worker_jobs = {}
        self.worker_dev = {}
        mod = self.mod

        def fake_report(name, dev):
            jobs = {k: {"state": st, "exit": 0 if st == "done" else None, "pid": 0}
                    for k, st in self.worker_jobs.items() if self.worker_dev.get(k) == name}
            return {"ram": 30.0 + 0.5 * len(jobs), "worker_alive": True,
                    "at": time.time() + 0.001, "jobs": jobs}

        mod.report = fake_report
        self._fake_report = fake_report

        def fake_push_brief(name, dev, key, src):
            (mod.BASE / "inbox").mkdir(parents=True, exist_ok=True)
            tmp = mod.BASE / "inbox" / (key + ".tmp")
            import shutil as _sh
            _sh.copyfile(str(src), str(tmp))
            os.replace(tmp, mod.BASE / "inbox" / (key + ".md"))
            return True

        def fake_pull_results(name, dev, key, dest):
            dest.mkdir(parents=True, exist_ok=True)
            import shutil as _sh
            for f in ("output.txt", "result.md", "usage.json", "err.log"):
                s = self.jobs_local / key / f
                if s.exists():
                    _sh.copyfile(str(s), str(dest / f))

        mod.push_brief = fake_push_brief
        mod.pull_results = fake_pull_results

    def write_status(self, devices, enabled=True):
        p = self.shared / "device-router-status.json"
        p.write_text(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"), "enabled": enabled,
                                 "devices": devices}), encoding="utf-8")

    def plan(self):
        briefs = []
        for i in range(1, 5):
            briefs.append({"stem": f"o-e2e000000000-p1s{i}", "phase": 1, "kind": "coding",
                           "piece": f"work piece {i}", "done_means": "proof in result.md",
                           "owns": [f"work/p{i}.txt"], "queued": False})
        briefs.append({"stem": "o-e2e000000000-p2s1", "phase": 2, "kind": "review", "needs": [1, 2, 3, 4],
                       "check": True, "piece": "check the four work pieces", "done_means": "verdict line",
                       "owns": ["qa/check/"], "queued": False})
        plan = {"work_id": "W-E2E-1", "goal": "prove the pipeline moves a new item with no manual step",
                "state": "running", "count": len(briefs), "briefs": briefs, "decided_at": O.now_s()}
        (self.od / "plans" / "W-E2E-1.json").write_text(json.dumps(plan), encoding="utf-8")
        return plan

    def read_plan(self):
        return json.loads((self.od / "plans" / "W-E2E-1.json").read_text(encoding="utf-8"))

    def queue_briefs(self):
        return sorted(p.name for p in self.queue.glob("*.md"))

    def age_queue(self, seconds=60):
        old = time.time() - seconds
        for p in self.queue.glob("*.md"):
            os.utime(p, (old, old))

    def dispatch_tick(self):
        d = self.mod.D()
        c = d.tick()
        return d, c

    def test_new_item_flows_queue_dispatch_review_report_without_manual_step(self):
        # In a full discovery run another test module may already have put a shared review_gate
        # stub in sys.modules whose tick returns "running"; pin this test's review gate outcome
        # so the result does not depend on test import order.
        orig_tick = O.review_gate.tick
        O.review_gate.tick = lambda *a, **k: "done"
        self.addCleanup(setattr, O.review_gate, "tick", orig_tick)
        self.plan()
        self.assertEqual(O.advance(self.shared, self.queue, self.shared, lambda m: None), 4,
                         "every ready piece must be queued while both workers have free slots")
        self.assertEqual(len(self.queue_briefs()), 4)
        self.assertFalse((self.queue / "o-e2e000000000-p2s1.md").exists())  # check waits for its inputs

        # --- dispatcher: intake the 4 briefs and launch all 4 to the two workers ---
        self.age_queue()
        d, c = self.dispatch_tick()
        launched = [j for j in d.jobs.values() if j.get("state") == "running"]
        self.assertEqual(len(launched), 4, [j.get("state") for j in d.jobs.values()])
        self.assertEqual(sorted(self.queue_briefs()), [])
        by_dev = {}
        for j in launched:
            by_dev.setdefault(j["device"], []).append(j)
            self.worker_dev[j["key"]] = j["device"]
            self.worker_jobs[j["key"]] = "running"
            # the brief really left the queue and landed in the worker inbox
            self.assertTrue((self.base / "inbox" / (j["key"] + ".md")).exists())
        self.assertEqual(sorted(by_dev), ["nuc2", "nuc3"])
        self.assertEqual(sorted(len(v) for v in by_dev.values()), [2, 2])

        # --- fake workers finish; one dispatcher tick collects and self-reviews all 4 ---
        for jid, j in list(d.jobs.items()):
            key = j["key"]
            wdir = self.jobs_local / key
            wdir.mkdir(parents=True, exist_ok=True)
            (wdir / "output.txt").write_text("done\n", encoding="utf-8")
            (wdir / "result.md").write_text(PIECE_RESULT, encoding="utf-8")
            self.worker_jobs[key] = "done"
        d, c = self.dispatch_tick()
        states = sorted(j["state"] for j in d.jobs.values())
        self.assertEqual(states, ["ready-for-qa"] * 4, states)
        self.assertTrue(all((self.shared / j["id"] / "review.md").exists() for j in d.jobs.values()))
        self.assertIn("Verdict: PASS", (self.shared / d.jobs[list(d.jobs)[0]]["id"] / "review.md").read_text(encoding="utf-8"))

        # --- orchestrator: 4/4 work pieces passed; the phase-2 check piece is queued at once ---
        self.assertEqual(O.advance(self.shared, self.queue, self.shared, lambda m: None), 1)
        self.assertEqual(self.queue_briefs(), ["o-e2e000000000-p2s1.md"])
        self.age_queue()

        d, c = self.dispatch_tick()
        check = [j for j in d.jobs.values() if j.get("state") == "running"]
        self.assertEqual(len(check), 1)
        key = check[0]["key"]
        self.worker_dev[key] = check[0]["device"]
        wdir = self.jobs_local / key
        wdir.mkdir(parents=True, exist_ok=True)
        (wdir / "output.txt").write_text("done\n", encoding="utf-8")
        (wdir / "result.md").write_text(PIECE_RESULT, encoding="utf-8")
        self.worker_jobs[key] = "done"
        d, c = self.dispatch_tick()
        self.assertEqual(d.jobs[check[0]["id"]]["state"], "ready-for-qa")

        # --- orchestrator reports the finished plan ---
        self.assertEqual(O.advance(self.shared, self.queue, self.shared, lambda m: None), 0)
        plan = self.read_plan()
        self.assertEqual(plan["state"], "done")
        self.assertEqual(plan["finished"], 5)
        O.write_summary(self.shared)
        report = (self.od / "RESULTS-FOR-HERMES.md").read_text(encoding="utf-8")
        self.assertIn("## W-E2E-1: done (5/5)", report)
        self.assertIn("Verdict: PASS", report)


if __name__ == "__main__":
    unittest.main(verbosity=2)
