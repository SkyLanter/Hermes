#!/usr/bin/env python3
"""Fail-fast needs-fix tests: dead dispatch, failed review and failed check paths.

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
  F. dispatcher self-review fail (score below pass, too few loops): one step to needs-fix, no fix loop,
     no requeue, no parked drop, no brief rewrite
  G. dispatcher self-review check fail (no self-score found): needs-fix at once, never left open in
     needs-review
  H. external review fail (apply_review): needs-fix at once, no review loop, no drop
  I. passing self-review still moves to ready-for-qa
  J. orchestrator: a needs-fix piece is never auto-relaunched (no retry)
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
    orch_dir = str(STAGED / "orchestrator")
    if orch_dir not in sys.path:
        sys.path.insert(0, orch_dir)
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
        d.dead_pending = {}
        d.selfreview_wait = {}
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
    c["devices"] = {"nuc2": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None},
                    "nuc3": {"ssh": "simworker", "ram_gate_pct": 92, "max_jobs": None}}
    c["primary"] = "nuc2"
    c["balance_devices"] = ["nuc2", "nuc3"]
    c["difficulty_map"] = {"hard": ["nuc2", "nuc3"], "easy": ["nuc2", "nuc3"]}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    c["dead_confirm_s"] = 0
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

    def test_dead_dispatch_waits_for_grace_before_needs_fix(self):
        j = running_job("j-grace")
        env, d = self.make([j])
        cfg = make_cfg()
        cfg["dead_confirm_s"] = 30
        d.collect(cfg)
        self.assertEqual(j["state"], "running", "first sight of the dead signature waits for the pull grace")
        self.assertEqual(j["retries"], 0, "no requeue during the grace either")
        d.dead_pending[j["id"]] = time.time() - 60
        d.collect(cfg)
        self.assertEqual(j["state"], "needs-fix")

    def test_dead_dispatch_grace_recovers_when_output_appears(self):
        j = running_job("j-late")
        env, d = self.make([j])
        cfg = make_cfg()
        cfg["dead_confirm_s"] = 30
        d.collect(cfg)
        self.assertEqual(j["state"], "running")
        out = env.tmp / "shared" / "j-late" / "output.txt"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("work happened\n", encoding="utf-8")
        d.collect(cfg)
        self.assertEqual(j["state"], "queued", "output showed up inside the grace, so it is a normal failure requeue")
        self.assertNotIn("needs_fix", j)
        self.assertNotIn(j["id"], d.dead_pending, "the grace timer is cleared when the job recovers")
        # a later dead sighting on the same id gets a fresh grace window
        j["state"] = "running"
        d.reports["nuc2"]["jobs"][j["key"]] = {"state": "failed", "exit": 1}
        if out.exists():
            out.unlink()
        d.collect(cfg)
        self.assertEqual(j["state"], "running", "fresh dead sighting waits for its own grace")

    def test_dead_dispatch_does_not_add_an_avoid_mark(self):
        j = running_job("j-avoid")
        env, d = self.make([j])
        cfg = make_cfg()
        cfg["dead_confirm_s"] = 0
        d.dead_pending[j["id"]] = time.time() - 60
        d.collect(cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertFalse(hasattr(d, "mark_avoid"), "no avoid mark path: routing uses the live RAM reading only")
        self.assertFalse(hasattr(d, "avoided"))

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

    def test_needs_fix_after_one_attempt_never_reaches_a_second_dispatch(self):
        j = running_job("j-once")
        env, d = self.make([j])
        d.collect(make_cfg())
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["attempt"], 1, "the dead attempt stays attempt 1")
        self.assertEqual(j["counted_attempts"], 1, "a dead dispatch counts one attempt, not two")
        self.assertEqual(len(j["attempts"]), 1)
        self.assertEqual(j["retries"], 0)
        launched = []

        def boom(*a, **k):
            launched.append(a)
            raise AssertionError("a needs-fix job must never be dispatched again")

        d.launch = boom
        d.launch_batch = boom
        cfg2 = make_cfg()
        cfg2["batch_launch"] = True
        self.assertEqual(d.dispatch_ready(cfg2), 0)
        self.assertEqual(launched, [], "dispatch_ready() does not redispatch a needs-fix job")
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["attempt"], 1)
        self.assertEqual(j["counted_attempts"], 1)
        self.assertEqual(len(j["attempts"]), 1)
        self.assertEqual([h["event"] for h in j["history"]], ["needs-fix"])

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


class TestDeadDispatchNeverRedispatched(unittest.TestCase):
    """The dead-dispatch fail-fast is one attempt, never two, and the needs-fix piece is never dispatched again."""

    def make(self, jobs, reports_extra=None):
        env = DispEnv()
        self.addCleanup(env.restore)
        pushes = []
        env.patch("push_brief", lambda name, dev, key, src: (pushes.append((name, key)), True)[1])
        d = env.install(make_cfg(), jobs)
        now = time.time()
        d.reports["nuc2"] = {"at": now + 5, "ram": 30, "worker_alive": True, "hostname": "nuc2",
                             "jobs": {jobs[0]["key"]: {"state": "failed", "exit": 1}}, "pending": []}
        d.reports["nuc3"] = {"at": now + 5, "ram": 30, "worker_alive": True, "hostname": "nuc3",
                             "jobs": {}, "pending": []}
        if reports_extra:
            d.reports.update(reports_extra)
        return env, d, pushes

    def test_one_dead_attempt_needs_fix_and_dispatch_loop_sends_nothing(self):
        j = running_job("j-dead-once")
        env, d, pushes = self.make([j])
        cfg = make_cfg()
        cfg["dead_confirm_s"] = 0
        d.collect(cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["attempt"], 1)
        self.assertEqual(j["counted_attempts"], 1, "one dead attempt counted, not two")
        self.assertEqual(j["retries"], 0)
        self.assertEqual(j["key"], "j-dead-once__a1")
        self.assertEqual(len(j["attempts"]), 1)
        self.assertEqual(j["attempts"][0]["state"], "needs-fix")
        # The dispatch loop must not send the needs-fix piece to either worker.
        launched = d.dispatch_ready(cfg)
        self.assertEqual(launched, 0)
        self.assertEqual(pushes, [])
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["attempt"], 1)
        self.assertEqual(j["counted_attempts"], 1)
        self.assertEqual(j["key"], "j-dead-once__a1")
        self.assertEqual(len(j["attempts"]), 1)

    def test_grace_then_needs_fix_never_starts_a_second_attempt(self):
        j = running_job("j-dead-grace-once")
        env, d, pushes = self.make([j])
        cfg = make_cfg()
        cfg["dead_confirm_s"] = 30
        d.collect(cfg)
        self.assertEqual(j["state"], "running", "inside the grace the job just waits and is not relaunched")
        self.assertEqual(j["attempt"], 1)
        self.assertEqual(j["retries"], 0)
        d.dead_pending[j["id"]] = time.time() - 60
        d.collect(cfg)
        d.collect(cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["attempt"], 1)
        self.assertEqual(j["counted_attempts"], 1)
        self.assertEqual(j["retries"], 0)
        self.assertEqual([a["key"] for a in j["attempts"]], ["j-dead-grace-once__a1"])
        self.assertNotIn("j-dead-grace-once__a2", str(j))
        self.assertEqual(pushes, [])

    def test_next_queued_piece_dispatches_while_dead_piece_stays_needs_fix(self):
        dead = running_job("j-dead-head")
        other = running_job("j-next", state="queued", device=None, key=None, started=None)
        other.pop("key")
        other.pop("started")
        other.update({"attempt": 0, "counted_attempts": 0, "stage": "coding", "queued_at": time.time()})
        env, d, pushes = self.make([dead])
        d.jobs[other["id"]] = other
        cfg = make_cfg()
        cfg["dead_confirm_s"] = 0
        d.collect(cfg)
        self.assertEqual(dead["state"], "needs-fix")
        launches = d.dispatch_ready(cfg)
        self.assertEqual(launches, 1, "only the queued piece is dispatched")
        self.assertEqual(pushes, [("nuc2", "j-next__a1")])
        self.assertEqual(dead["state"], "needs-fix")
        self.assertEqual(dead["attempt"], 1)
        self.assertEqual(dead["counted_attempts"], 1)
        self.assertEqual(len(dead["attempts"]), 1)
        self.assertEqual(other["state"], "running")
        self.assertEqual(other["counted_attempts"], 1)
        self.assertEqual(other["attempt"], 1)


class TestReviewFailFast(unittest.TestCase):
    """A failed review or failed check lands the job row in needs-fix in one step."""

    def make(self, result_md="Self-score: 6.5/10\nCompleted 2 loops\n", state="needs-review"):
        env = DispEnv()
        self.addCleanup(env.restore)
        cfg = make_cfg()
        cfg["review"] = dict(cfg["review"], enabled=True, pass_score=9, min_loops=5, max_loops=2,
                             selfreview_wait_s=0)
        j = running_job("j-rev", state=state, review=True)
        d = env.install(cfg, [j])
        folder = env.tmp / "shared" / "j-rev"
        folder.mkdir(parents=True, exist_ok=True)
        if result_md is not None:
            (folder / "result.md").write_text(result_md, encoding="utf-8")
        (folder / "brief.md").write_text("brief body\n", encoding="utf-8")
        return env, d, cfg, j, folder

    def test_failed_self_review_score_lands_in_needs_fix_one_step(self):
        env, d, cfg, j, folder = self.make()
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["needs_fix"]["kind"], "review")
        self.assertEqual(j["needs_fix"]["reviewer"], "hermes-self")
        self.assertEqual(j["needs_fix"]["score"], 6.5)
        self.assertEqual(j["needs_fix"]["loops"], 2)
        self.assertIn("self-score 6.5/10 below 9/10", j["reason"])
        self.assertIn("only 2 loops (<5)", j["reason"])
        self.assertIn("not retried", j["reason"])
        self.assertEqual(j["retries"], 0)
        self.assertEqual(int(j.get("review_loops", 0)), 0, "no fix loop is started")
        self.assertFalse(j.get("review_loop_pending"), "never requeued for a fix loop")
        self.assertEqual(folder.joinpath("brief.md").read_text(encoding="utf-8"), "brief body\n",
                         "the brief is not rewritten with fix notes")
        events = [h["event"] for h in j["history"]]
        self.assertEqual(events, ["review", "needs-fix"])
        self.assertEqual([a["state"] for a in j["attempts"]], ["needs-fix"])
        self.assertFalse((env.tmp / "dropped").joinpath("j-rev.json").exists(), "not dropped or parked")
        notices = [n["text"] for n in j.get("notices", [])]
        self.assertTrue(any("NEEDS-FIX" in t and "review failed" in t and "not retrying" in t for t in notices), notices)
        st = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(st["state"], "needs-fix")
        self.assertEqual(st["needs_fix"]["kind"], "review")
        self.assertIn("Verdict: FAIL", (folder / "review.md").read_text(encoding="utf-8"))
        # One step: a second tick on the same jobs finds nothing in needs-review to retry.
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(int(j.get("review_loops", 0)), 0)
        self.assertEqual(len([h for h in j["history"] if h["event"] == "needs-fix"]), 1)
        self.assertEqual([x["id"] for x in d.jobs.values() if x["state"] == "queued"], [])

    def test_failed_self_review_loops_only_lands_in_needs_fix(self):
        env, d, cfg, j, folder = self.make("Self-score: 9.5/10\nCompleted 2 loops\n")
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["needs_fix"]["kind"], "review")
        self.assertIn("only 2 loops (<5)", j["reason"])
        self.assertNotIn("below 9/10", j["reason"])

    def test_missing_self_score_marks_needs_fix_check_not_left_open(self):
        env, d, cfg, j, folder = self.make("all good, no score here\n")
        self.assertEqual(j["state"], "needs-review")
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["needs_fix"]["kind"], "check")
        self.assertIn("check failed", j["reason"])
        self.assertIn("no self-score found", j["reason"])
        self.assertIn("not retried", j["reason"])
        self.assertEqual(j["retries"], 0)
        self.assertEqual(int(j.get("review_loops", 0)), 0)
        self.assertNotIn("review_note", j)
        events = [h["event"] for h in j["history"]]
        self.assertEqual(events, ["needs-fix"])
        st = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(st["state"], "needs-fix")
        self.assertEqual(st["needs_fix"]["kind"], "check")

    def test_missing_result_marks_needs_fix_check(self):
        env, d, cfg, j, folder = self.make(None)
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["needs_fix"]["kind"], "check")

    def test_missing_self_score_waits_for_grace_then_marks_needs_fix(self):
        env, d, cfg, j, folder = self.make("all good, no score here\n")
        cfg["review"] = dict(cfg["review"], enabled=True, selfreview_wait_s=120)
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-review", "a lagging result.md copy gets a grace, not an instant fail")
        self.assertIn("waiting for Hermes self-score", j.get("review_note", ""))
        d.selfreview_wait[j["id"]] = time.time() - 300
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["needs_fix"]["kind"], "check")

    def test_passing_self_review_still_ready_for_qa(self):
        env, d, cfg, j, folder = self.make("Self-score: 9.5/10\nCompleted 5 loops\n")
        cfg["review"] = dict(cfg["review"], max_loops=5)  # a 5/2 window is inconsistent and fails closed
        disp.D.review(d, cfg)
        self.assertEqual(j["state"], "ready-for-qa")
        self.assertNotIn("needs_fix", j)
        self.assertIn("Verdict: PASS", (folder / "review.md").read_text(encoding="utf-8"))

    def test_failed_external_review_lands_in_needs_fix_no_loop(self):
        env, d, cfg, j, folder = self.make(state="needs-review")
        cfg["review"] = dict(cfg["review"], max_loops=2)
        d.apply_review(cfg, cfg["review"], j, folder, "box-reviewer", "SCORE: 6\nneeds work\n")
        self.assertEqual(j["state"], "needs-fix")
        self.assertEqual(j["needs_fix"]["kind"], "review")
        self.assertEqual(j["needs_fix"]["reviewer"], "box-reviewer")
        self.assertEqual(int(j.get("review_loops", 0)), 0)
        self.assertFalse(j.get("review_loop_pending"))
        self.assertIn("not retried", j["reason"])
        self.assertEqual([h["event"] for h in j["history"]], ["review", "needs-fix"])
        st = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(st["state"], "needs-fix")


class TestOrchestratorNeedsFix(unittest.TestCase):
    def test_needs_fix_is_bad_state(self):
        self.assertIn("needs-fix", orch.BAD)
        self.assertEqual(orch.BAD_PHRASES["needs-fix"], "needs a fix")

    def test_needs_fix_piece_is_not_relaunched(self):
        self.assertNotIn("needs-fix", orch.hyper_proactive.BAD_STATES,
                         "a needs-fix piece is marked for a fix, never auto-relaunched")
        plan = {"briefs": [{"stem": "p1", "queued": True}]}
        stuck = orch.hyper_proactive.plan_relaunches(plan, {"p1": "needs-fix"})
        self.assertEqual(stuck, {})
        self.assertEqual(plan["briefs"][0]["stem"], "p1")
        self.assertNotIn("relaunches", plan["briefs"][0])
        self.assertNotIn("relaunch_of", plan["briefs"][0])
    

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