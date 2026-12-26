#!/usr/bin/env python3
"""Fail-fast needs-fix tests for dead dispatches (gateway down signature).

Run from the repo root:
    python device-router/tests/test_fail_fast_needs_fix.py
Or override the copy under test:
    STAGED_DIR=<dir with device-router/dispatcher.py and orchestrator/orchestrator.py> \
        python device-router/tests/test_fail_fast_needs_fix.py

Stdlib unittest only. Covers:
  A. is_dead_dispatch truth table (state failed + exit 1 + no output only)
  B. dispatcher collect(): first dead attempt -> state needs-fix, no requeue, reason recorded
  C. a second collect() does nothing (no second dead attempt is ever launched)
  D. non-signature failures (exit 2, or exit 1 with output) still requeue as before
  E. orchestrator: needs-fix is a BAD state; plan blocks at once with reason "piece N needs a fix"
"""
import copy
import hashlib
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import types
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


disp = load_mod("staged_dispatcher_ff", STAGED / "device-router" / "dispatcher.py")


def _install_orch_stubs():
    rg = types.ModuleType("review_gate")
    rr = types.ModuleType("review_runner")
    rg.load_settings = lambda p: {}
    rg.collect = lambda *a, **k: None
    rg.sticky = lambda plan: False
    rg.reason = lambda plan: ""
    rg.tick = lambda plan, cfg, slot_busy=False, refuse=None, start_review=None: "running"
    rg.filter_reports = lambda plan, reports, cfg, name: reports
    rr.busy = lambda p: False
    rr.unsupported = lambda *a, **k: False
    rr.launch = lambda *a, **k: None
    sys.modules.setdefault("review_gate", rg)
    sys.modules.setdefault("review_runner", rr)


def load_orch():
    _install_orch_stubs()
    return load_mod("staged_orchestrator_ff", STAGED / "orchestrator" / "orchestrator.py")


orch = load_orch()


class DispEnv:
    def __init__(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="ff_disp_"))
        for sub in ("queue", "dropped", "shared", "base"):
            (self.tmp / sub).mkdir(parents=True, exist_ok=True)
        self.orig = {}
        self.d = None

    def patch(self, name, value):
        if name not in self.orig:
            self.orig[name] = getattr(disp, name)
        setattr(disp, name, value)

    def install(self, cfg, jobs):
        self.patch("BASE", self.tmp / "base")
        self.patch("SHARED", self.tmp / "shared")
        self.patch("QUEUE", self.tmp / "queue")
        self.patch("DROPPED", self.tmp / "dropped")
        self.patch("PAUSED", self.tmp / "paused")
        self.patch("STATEF", self.tmp / "base" / "dispatcher-state.json")
        self.patch("LOG", self.tmp / "base" / "dispatcher.log")
        self.patch("cfg", lambda: copy.deepcopy(cfg))
        self.patch("report", lambda name, dev: None)
        self.patch("slack", lambda c, text, job=None: None)
        self.patch("pull_results", lambda *a, **k: None)
        d = disp.D.__new__(disp.D)
        d.jobs = {j["id"]: j for j in jobs}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        d.review = lambda c: None
        self.d = d
        return d

    def restore(self):
        for k, v in self.orig.items():
            setattr(disp, k, v)
        self.orig.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)


def make_cfg():
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = {"nuc2": {"local": True, "ram_gate_pct": 92, "max_jobs": None},
                    "nuc3": {"local": True, "ram_gate_pct": 92, "max_jobs": None}}
    c["primary"] = "nuc2"
    c["balance_devices"] = ["nuc2", "nuc3"]
    c["difficulty_map"] = {"hard": ["nuc2", "nuc3"], "easy": ["nuc2", "nuc3"]}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    return c


def running_job(jid, device="nuc2", **kw):
    j = {"id": jid, "title": "Job " + jid, "difficulty": "hard", "review": False, "notify": False,
         "state": "running", "attempt": 1, "counted_attempts": 1, "retries": 0, "review_loops": 0,
         "stage": "coding", "queued_at": time.time() - 100, "game": jid, "device": device,
         "key": jid + "__a1", "started": time.time() - 30, "history": [], "attempts": []}
    j.update(kw)
    return j


class TestSignature(unittest.TestCase):
    def test_dead_dispatch_truth_table(self):
        self.assertTrue(disp.is_dead_dispatch("failed", 1, ""))
        self.assertTrue(disp.is_dead_dispatch("FAILED", "1", "   \n"))
        self.assertTrue(disp.is_dead_dispatch("failed", 1, None))
        # not the gateway-down signature
        self.assertFalse(disp.is_dead_dispatch("failed", 0, ""))
        self.assertFalse(disp.is_dead_dispatch("failed", 2, ""))
        self.assertFalse(disp.is_dead_dispatch("failed", 1, "some work happened"))
        self.assertFalse(disp.is_dead_dispatch("failed", None, ""))
        self.assertFalse(disp.is_dead_dispatch("running", 1, ""))
        self.assertFalse(disp.is_dead_dispatch("done", 1, ""))


class TestFailFast(unittest.TestCase):
    def make(self, jobs):
        env = DispEnv()
        self.addCleanup(env.restore)
        d = env.install(make_cfg(), jobs)
        d.reports["nuc2"] = {"at": time.time() + 5, "ram": 30, "worker_alive": True,
                             "jobs": {jobs[0]["key"]: {"state": "failed", "exit": 1}}, "pending": []}
        return env, d

    def test_first_dead_attempt_marks_needs_fix_no_retry(self):
        j = running_job("j-dead")
        env, d = self.make([j])
        d.collect(make_cfg())
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["retries"], 0, "a dead dispatch is never requeued")
        self.assertEqual(j["counted_attempts"], 1, "no second attempt is counted")
        self.assertEqual([a["state"] for a in j["attempts"]], ["needs-fix"])
        events = [h["event"] for h in j["history"]]
        self.assertEqual(events, ["needs-fix"], "no requeue and no failed event on the fail-fast path")
        self.assertIn("gateway down signature", j["reason"])
        self.assertIn("not retried", j["reason"])
        self.assertEqual(j["needs_fix"]["exit"], 1)
        self.assertEqual(j["needs_fix"]["device"], "nuc2")
        notices = [n["text"] for n in j.get("notices", [])]
        self.assertTrue(any("NEEDS-FIX" in t and "not retrying" in t for t in notices), notices)
        st = json.loads((env.tmp / "shared" / "j-dead" / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(st["state"], "needs-fix")
        self.assertIn("gateway down signature", st["reason"])
        self.assertEqual(st["needs_fix"]["exit"], 1)

    def test_second_collect_does_not_burn_another_attempt(self):
        j = running_job("j-dead2")
        env, d = self.make([j])
        d.collect(make_cfg())
        d.collect(make_cfg())
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["retries"], 0)
        self.assertEqual(j["counted_attempts"], 1)
        self.assertEqual(len(j["attempts"]), 1)
        self.assertEqual(j["state"], "needs-fix")

    def test_needs_fix_is_not_queued_for_relaunch(self):
        j = running_job("j-dead3")
        env, d = self.make([j])
        d.collect(make_cfg())
        self.assertEqual([x["id"] for x in d.jobs.values() if x["state"] == "queued"], [])

    def test_exit2_no_output_still_requeues(self):
        j = running_job("j-other")
        env, d = self.make([j])
        d.reports["nuc2"]["jobs"][j["key"]] = {"state": "failed", "exit": 2}
        d.collect(make_cfg())
        self.assertEqual(j["state"], "queued")
        self.assertEqual(j["retries"], 1)
        self.assertEqual([h["event"] for h in j["history"]], ["requeue"])
        self.assertNotIn("needs_fix", j)

    def test_exit1_with_output_still_requeues(self):
        j = running_job("j-out")
        env, d = self.make([j])
        d.reports["nuc2"]["jobs"][j["key"]] = {"state": "failed", "exit": 1}
        (env.tmp / "shared" / "j-out").mkdir(parents=True, exist_ok=True)
        (env.tmp / "shared" / "j-out" / "output.txt").write_text("worked then broke\n", encoding="utf-8")
        d.collect(make_cfg())
        self.assertEqual(j["state"], "queued")
        self.assertEqual(j["retries"], 1)


class TestOrchestratorNeedsFix(unittest.TestCase):
    def test_needs_fix_is_bad_state(self):
        self.assertIn("needs-fix", orch.BAD)
        self.assertEqual(orch.BAD_PHRASES["needs-fix"], "needs a fix")

    def test_plan_blocks_on_first_needs_fix_and_report_reason_is_plain(self):
        tmp = Path(tempfile.mkdtemp(prefix="ff_orch_"))
        self.addCleanup(shutil.rmtree, tmp, True)
        root = tmp / "root"
        plans = root / "orchestrator" / "plans"
        plans.mkdir(parents=True)
        (root / "orchestrator" / "events.jsonl").write_text("", encoding="utf-8")
        queue = tmp / "queue"
        queue.mkdir()
        results = tmp / "results"
        (results / "20261226-000000-p1").mkdir(parents=True)
        (results / "20261226-000000-p1" / "status.json").write_text(json.dumps(
            {"state": "needs-fix", "device": "nuc2", "reason": "dead dispatch: exit 1, no output"}),
            encoding="utf-8")
        plan = {"work_id": "W-test-ff", "state": "running", "goal": "test fail fast",
                "label": "fail fast test", "finished": 0, "briefs": [
                    {"stem": "p1", "phase": 1, "piece": "do a thing", "done_means": "it is done",
                     "kind": "coding", "queued": True}]}
        (plans / "W-test-ff.json").write_text(json.dumps(plan), encoding="utf-8")
        logs = []
        orch.advance(root, queue, results, logs.append)
        saved = json.loads((plans / "W-test-ff.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "blocked")
        self.assertIn("p1 is needs-fix", saved["note"])
        reason, ident = orch.block_reason(saved)
        self.assertEqual(reason, "piece 1 needs a fix")
        self.assertEqual(ident, "why" + hashlib.sha256(b"pieces 1").hexdigest()[:12],
                         "identity is keyed by the failing piece number")
        reports = orch._all_reports(saved)
        blocked = [r for r in reports if r.get("state") == "blocked"]
        self.assertEqual(len(blocked), 1)
        self.assertIn("Reason: piece 1 needs a fix", blocked[0]["label"])
        events = [json.loads(x) for x in (root / "orchestrator" / "events.jsonl").read_text(
            encoding="utf-8").splitlines() if x.strip()]
        self.assertTrue(any(e["state"] == "blocked" and "p1 is needs-fix" in e.get("note", "") for e in events))


if __name__ == "__main__":
    unittest.main(verbosity=2)
