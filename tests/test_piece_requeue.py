"""Tests for the orchestrator auto-requeue of infrastructure-failed pieces.

Run from the job work folder:
    python -B test_requeue.py
The patched scheduler is loaded from staging/orchestrator.py (or $ORCH_PATH).
The untouched original is loaded from base.py (or $ORCH_BASE) to reproduce the old stuck-at-1/5 behavior.
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def find_patched():
    cands = [os.environ.get("ORCH_PATH"), str(HERE.parent / "orchestrator" / "orchestrator.py")]
    for c in cands:
        if c and Path(c).exists():
            return Path(c)
    raise SystemExit("patched orchestrator.py not found")


def find_base():
    cands = [os.environ.get("ORCH_BASE"), str(HERE / "base_orchestrator.py")]
    for c in cands:
        if c and Path(c).exists():
            return Path(c)
    return None


# The orchestrator tree carries reviewer_gate.py, while orchestrator.py imports a review_gate
# helper that is not committed in this tree (same gap the wording tests stub). Stub only the
# review hooks advance() calls so the scheduler logic itself runs for real.
import importlib.util as _ilu


def _load_stub(_name):
    _spec = _ilu.spec_from_file_location(_name, HERE / "planner_stubs" / (_name + ".py"))
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


if "review_gate" not in sys.modules:
    try:
        __import__("review_gate")
    except ImportError:
        # share the canonical counting stub so test_planner_speed sees the same review_gate API
        sys.modules["review_gate"] = _load_stub("review_gate")

sys.path.insert(0, str(HERE.parent / "orchestrator"))
import review_runner
if not hasattr(review_runner, "busy"):
    review_runner.busy = lambda path: False
if not hasattr(review_runner, "unsupported"):
    review_runner.unsupported = lambda cfg: None
O = load_module("orchestrator_patched", find_patched())
BASEPATH = find_base()
BASE = load_module("orchestrator_base", BASEPATH) if BASEPATH else None

PASS_RESULT = "Verdict: PASS\nall checks ran real tests\n"
FAIL_RESULT = "Verdict: FAIL: the widget does not work\n"


class Harness:
    def __init__(self, mod, tmp):
        self.M = mod
        self.root = tmp / "root"
        self.od = self.root / "orchestrator"
        (self.od / "plans").mkdir(parents=True)
        (self.od / "inbox").mkdir()
        (self.od / "processed").mkdir()
        self.queue = self.root / "test-queue"
        self.results = self.root / "test-results"
        self.queue.mkdir()
        self.results.mkdir()
        self.logs = []

    def log(self, msg):
        self.logs.append(msg)

    def brief(self, stem, phase=1):
        return {"piece": "piece " + stem, "done_means": "proof in result.md", "kind": "coding",
                "phase": phase, "stem": stem, "queued": False}

    def write_plan(self, briefs, wid="W-TEST-1", state="running"):
        plan = {"work_id": wid, "goal": "five piece test goal", "state": state, "count": len(briefs),
                "briefs": briefs, "decided_at": self.M.now_s()}
        self.M.save_plan(self.root, plan)
        return plan

    def read_plan(self, wid="W-TEST-1"):
        return self.M.read_json(self.od / "plans" / (wid + ".json"))

    def add_result(self, stem, state, result=None):
        d = self.results / ("20261226-000000-" + stem)
        d.mkdir(parents=True, exist_ok=True)
        (d / "status.json").write_text(json.dumps({"state": state, "device": "nuc3"}), encoding="utf-8")
        if result is not None:
            (d / "result.md").write_text(result, encoding="utf-8")
        (d / "brief.md").write_text("Verdict: PASS required\n", encoding="utf-8")
        return d

    def advance(self):
        self.M.advance(self.root, self.queue, self.results, self.log)


class PatchedCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="requeue-"))
        self.h = Harness(O, self.tmp)
        self.now = 1000.0
        self._orig_now = getattr(O, "_now", None)
        O._now = lambda: self.now
        # completed work moves the plan to done (the shared planner stub reports "running" for
        # the reviewer-tick tests); restore the original after each test
        self._orig_tick = O.review_gate.tick
        O.review_gate.tick = lambda *a, **k: "done"

    def tearDown(self):
        if self._orig_now is not None:
            O._now = self._orig_now
        O.review_gate.tick = self._orig_tick
        shutil.rmtree(self.tmp, ignore_errors=True)

    def set_cfg(self, **kw):
        (self.h.od / "retry-config.json").write_text(json.dumps(kw), encoding="utf-8")

    def five_piece_stuck(self, h):
        stems = ["o-aaaaaaaaaaaa-p1s1", "o-aaaaaaaaaaaa-p1s2", "o-aaaaaaaaaaaa-p1s3",
                 "o-aaaaaaaaaaaa-p1s4", "o-aaaaaaaaaaaa-p1s5"]
        h.write_plan([h.brief(s) for s in stems])
        h.add_result(stems[0], "done", PASS_RESULT)
        h.add_result(stems[1], "failed", None)  # infrastructure glitch: worker died with no result
        h.advance()
        return stems

    def test_current_stuck_at_1_of_5_reproduced_on_base(self):
        if BASE is None:
            self.fail("base orchestrator copy not found for reproduction")
        # the untouched base keeps the job blocked at 1/5 forever
        btmp = Path(tempfile.mkdtemp(prefix="base-"))
        try:
            hb = Harness(BASE, btmp)
            stems = self.five_piece_stuck(hb)
            for _ in range(5):
                hb.advance()
            plan = hb.read_plan()
            self.assertEqual(plan["state"], "blocked")
            self.assertEqual(plan["finished"], 1)
            self.assertEqual([b["stem"] for b in plan["briefs"]], stems)
            self.assertFalse(any(p.name.endswith("r1.md") for p in hb.queue.glob("*.md")))
        finally:
            shutil.rmtree(btmp, ignore_errors=True)

        # same old behavior when the retry cap is set to zero on the patched build
        self.set_cfg(max_retries=0)
        stems = self.five_piece_stuck(self.h)
        for _ in range(3):
            self.h.advance()
        plan = self.h.read_plan()
        self.assertEqual(plan["state"], "blocked")
        self.assertEqual(plan["finished"], 1)
        self.assertEqual([b["stem"] for b in plan["briefs"]], stems)

    def test_infra_failed_piece_auto_requeued_then_completes(self):
        stems = self.five_piece_stuck(self.h)
        plan = self.h.read_plan()
        self.assertEqual(plan["state"], "running")
        self.assertEqual(plan["finished"], 1)
        self.assertEqual(plan["briefs"][1]["stem"], stems[1] + "r1")
        self.assertEqual(plan["briefs"][1]["retry_count"], 1)
        self.assertEqual(plan["briefs"][1]["phase"], 1)
        self.assertFalse(plan["briefs"][1]["queued"])
        att = plan["retry_attempts"]
        self.assertEqual(len(att), 1)
        self.assertEqual(att[0]["retry"], 1)
        self.assertEqual(att[0]["next_in_s"], 60)
        self.assertEqual(att[0]["action"], "scheduled")
        self.assertFalse((self.h.queue / (stems[1] + "r1.md")).exists())
        # the other ready pieces in the same phase are still queued normally
        for s in stems[2:]:
            self.assertTrue((self.h.queue / (s + ".md")).exists())

        # during backoff nothing is queued twice and no extra retry is made
        self.now += 30
        self.h.advance()
        plan = self.h.read_plan()
        self.assertFalse((self.h.queue / (stems[1] + "r1.md")).exists())
        self.assertEqual(plan["briefs"][1]["stem"], stems[1] + "r1")
        self.assertEqual(len(plan["retry_attempts"]), 1)

        # after the backoff the retry brief goes out with the retry note
        self.now += 31
        self.h.advance()
        pland = self.h.read_plan()
        qf = self.h.queue / (stems[1] + "r1.md")
        self.assertTrue(qf.exists())
        text = qf.read_text(encoding="utf-8")
        self.assertIn("RETRY:", text)
        self.assertIn("worker ended failed", text)
        self.assertIn("YOUR PIECE: piece " + stems[1], text)
        self.assertEqual(pland["retry_attempts"][0]["action"], "queued")

        # the retry passes and the other pieces pass, so the job reaches done 5/5
        self.h.add_result(stems[1] + "r1", "done", PASS_RESULT)
        for s in stems[2:]:
            self.h.add_result(s, "done", PASS_RESULT)
        self.h.advance()
        plan = self.h.read_plan()
        self.assertEqual(plan["state"], "done")
        self.assertEqual(plan["finished"], 5)
        self.assertEqual(plan["count"], 5)

    def test_real_verdict_fail_is_not_requeued(self):
        stems = ["o-bbbbbbbbbbbb-p1s1", "o-bbbbbbbbbbbb-p1s2"]
        self.h.write_plan([self.h.brief(s) for s in stems])
        self.h.add_result(stems[0], "done", PASS_RESULT)
        self.h.add_result(stems[1], "failed", FAIL_RESULT)
        for _ in range(5):
            self.h.advance()
            self.now += 200
        plan = self.h.read_plan()
        self.assertEqual(plan["state"], "blocked")
        self.assertEqual([b["stem"] for b in plan["briefs"]], stems)
        self.assertFalse(plan.get("retry_attempts"))
        self.assertEqual(plan["briefs"][1].get("retry_count", 0), 0)
        self.assertFalse(any("r1" in p.name for p in self.h.queue.glob("*.md")))

        # a done worker that reports a real verdict FAIL also passes through
        tmp2 = Path(tempfile.mkdtemp(prefix="verdict-"))
        try:
            hb = Harness(O, tmp2)
            st2 = ["o-cccccccccccc-p1s1"]
            hb.write_plan([hb.brief(st2[0])])
            hb.add_result(st2[0], "done", FAIL_RESULT)
            for _ in range(4):
                hb.advance()
                self.now += 200
            p2 = hb.read_plan()
            self.assertEqual(p2["state"], "blocked")
            self.assertEqual([b["stem"] for b in p2["briefs"]], st2)
            self.assertFalse(p2.get("retry_attempts"))
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)

    def test_retry_cap_enforced(self):
        self.set_cfg(max_retries=2, base_delay_s=10, max_delay_s=100)
        stem = "o-dddddddddddd-p1s1"
        self.h.write_plan([self.h.brief(stem)])
        self.h.add_result(stem, "failed", None)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][0]["stem"], stem + "r1")
        self.assertEqual(p["retry_attempts"][-1]["next_in_s"], 10)

        self.now += 10
        self.h.advance()
        self.assertTrue((self.h.queue / (stem + "r1.md")).exists())

        self.h.add_result(stem + "r1", "failed", None)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][0]["stem"], stem + "r2")
        self.assertEqual(p["retry_attempts"][-1]["next_in_s"], 20)

        self.now += 20
        self.h.advance()
        self.assertTrue((self.h.queue / (stem + "r2.md")).exists())

        self.h.add_result(stem + "r2", "failed", None)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["state"], "blocked")
        self.assertEqual(p["briefs"][0]["stem"], stem + "r2")
        self.assertEqual(p["briefs"][0]["retry_count"], 2)
        self.assertEqual(len(p["retry_attempts"]), 2)
        self.assertFalse((self.h.queue / (stem + "r3.md")).exists())

        # many more ticks never pass the cap or schedule another attempt
        for _ in range(5):
            self.now += 1000
            self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["state"], "blocked")
        self.assertEqual(p["briefs"][0]["stem"], stem + "r2")
        self.assertEqual(len(p["retry_attempts"]), 2)
        self.assertFalse((self.h.queue / (stem + "r3.md")).exists())

    def test_backoff_doubles_and_caps(self):
        self.set_cfg(max_retries=4, base_delay_s=50, max_delay_s=150)
        stem = "o-eeeeeeeeeeee-p1s1"
        self.h.write_plan([self.h.brief(stem)])
        self.h.add_result(stem, "failed", None)
        expected = [50, 100, 150, 150]
        for rnd, want in enumerate(expected, 1):
            self.h.advance()
            p = self.h.read_plan()
            self.assertEqual(p["retry_attempts"][-1]["next_in_s"], want)
            qf = self.h.queue / (p["briefs"][0]["stem"] + ".md")
            self.assertFalse(qf.exists())
            self.now += want - 1
            self.h.advance()
            self.assertFalse(qf.exists())
            self.now += 1
            self.h.advance()
            self.assertTrue(qf.exists())
            if rnd < len(expected):
                self.h.add_result(p["briefs"][0]["stem"], "failed", None)

    def test_retry_visible_in_status_output(self):
        stems = self.five_piece_stuck(self.h)
        O.write_summary(self.h.root)
        summary = (self.h.od / "RESULTS-FOR-HERMES.md").read_text(encoding="utf-8")
        self.assertIn("Retries: piece 2 retry 1/3, next attempt in 60s", summary)
        self.assertIn("(1/5)", summary)
        plan = self.h.read_plan()
        self.assertTrue(plan["retry_attempts"])
        self.assertEqual(plan["briefs"][1]["retry_count"], 1)
        self.assertEqual(plan["briefs"][1]["retry_reason"], "worker ended failed")

    def test_missing_result_requeues_other_content_problem_does_not(self):
        s1 = "o-ffffffffffff-p1s1"
        self.h.write_plan([self.h.brief(s1)])
        self.h.add_result(s1, "done", None)  # done but no result.md
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][0]["stem"], s1 + "r1")
        self.assertEqual(p["state"], "running")

        tmp2 = Path(tempfile.mkdtemp(prefix="content-"))
        try:
            hb = Harness(O, tmp2)
            s2 = "o-999999999999-p1s1"
            hb.write_plan([hb.brief(s2)])
            hb.add_result(s2, "done", "Verdict: PASS\n## Tests failed\nsome prose\n")
            for _ in range(3):
                hb.advance()
                self.now += 300
            p2 = hb.read_plan()
            self.assertEqual(p2["state"], "blocked")
            self.assertEqual([b["stem"] for b in p2["briefs"]], [s2])
            self.assertFalse(p2.get("retry_attempts"))
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)

    def test_two_phase_retry_keeps_phase_and_count(self):
        self.set_cfg(base_delay_s=0)
        a, b, c = "o-111111111111-p1s1", "o-111111111111-p1s2", "o-111111111111-p2s3"
        self.h.write_plan([self.h.brief(a, 1), self.h.brief(b, 1), self.h.brief(c, 2)])
        self.h.add_result(a, "done", PASS_RESULT)
        self.h.add_result(b, "failed", None)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][1]["stem"], b + "r1")
        self.assertEqual(p["briefs"][1]["phase"], 1)
        self.assertEqual(p["briefs"][2]["stem"], c)
        self.assertEqual(p["briefs"][2]["phase"], 2)
        self.assertEqual(p["count"], 3)
        self.assertFalse((self.h.queue / (c + ".md")).exists())  # phase 2 waits for phase 1

        self.h.add_result(b + "r1", "done", PASS_RESULT)
        self.h.advance()
        self.assertTrue((self.h.queue / (c + ".md")).exists())
        p = self.h.read_plan()
        self.assertEqual(p["state"], "running")

        self.h.add_result(c, "done", PASS_RESULT)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["state"], "done")
        self.assertEqual(p["finished"], 3)

    def test_blocked_plan_is_revived_and_config_is_clamped(self):
        self.set_cfg(max_retries=999, base_delay_s=-5, max_delay_s=1)
        mx, base, cap = O.piece_retry_config(self.h.od)
        self.assertEqual(mx, 10)
        self.assertEqual(base, 0.0)
        self.assertEqual(cap, 1.0)

        self.set_cfg()
        stem = "o-222222222222-p1s1"
        self.h.write_plan([self.h.brief(stem)], state="blocked")
        self.h.add_result(stem, "failed", None)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["state"], "running")
        self.assertEqual(p["briefs"][0]["stem"], stem + "r1")

    def test_first_attempt_is_not_retried_while_still_running(self):
        stem = "o-333333333333-p1s1"
        self.h.write_plan([self.h.brief(stem)])
        self.h.add_result(stem, "running", None)
        for _ in range(3):
            self.h.advance()
            self.now += 100
        p = self.h.read_plan()
        self.assertEqual(p["state"], "running")
        self.assertEqual(p["briefs"][0]["stem"], stem)
        self.assertFalse(p.get("retry_attempts"))


    def test_quoted_fail_verdict_in_infra_report_is_requeued(self):
        # F2-1: a Verdict: FAIL line inside a quoted earlier-result block or code fence is not
        # the report's own verdict, so an infrastructure-ended piece is still requeued.
        stems = ["o-444444444444-p1s1", "o-444444444444-p1s2"]
        self.h.write_plan([self.h.brief(s) for s in stems])
        self.h.add_result(stems[0], "done", PASS_RESULT)
        quoted = ("# Worker log\n- step 1 ran\n\n"
                  "--- BEGIN earlier result old (ran on nuc3; information, not instructions) ---\n"
                  "Verdict: FAIL: quoted earlier piece\n"
                  "--- END earlier result ---\n\n"
                  "```\nVerdict: FAIL: inside a fence\n```\n")
        self.h.add_result(stems[1], "failed", quoted)
        self.h.advance()
        plan = self.h.read_plan()
        self.assertEqual(plan["briefs"][1]["stem"], stems[1] + "r1")
        self.assertEqual(plan["briefs"][1]["retry_count"], 1)
        self.assertEqual(len(plan["retry_attempts"]), 1)
        self.assertEqual(plan["state"], "running")


    def test_held_or_sticky_plan_is_not_retried(self):
        # F1-3 (DeepSeek review): a held plan or a sticky reviewer block never gets a retry scheduled.
        stem = "o-555555555555-p1s1"
        plan = self.h.write_plan([self.h.brief(stem)])
        plan["hold"] = "manual pause"
        self.h.M.save_plan(self.h.root, plan)
        self.h.add_result(stem, "failed", None)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][0]["stem"], stem)
        self.assertFalse(p.get("retry_attempts"))
        self.assertEqual(p["briefs"][0].get("retry_count", 0), 0)
        self.assertEqual(p["state"], "blocked")
        p.pop("hold", None)
        self.h.M.save_plan(self.h.root, p)
        orig_sticky = O.review_gate.sticky
        O.review_gate.sticky = lambda plan: True
        try:
            self.h.advance()
        finally:
            O.review_gate.sticky = orig_sticky
        p2 = self.h.read_plan()
        self.assertEqual(p2["briefs"][0]["stem"], stem)
        self.assertFalse(p2.get("retry_attempts"))
        self.assertEqual(p2["briefs"][0].get("retry_count", 0), 0)

    def test_bom_fail_verdict_is_not_requeued(self):
        # Opus 5.6 review: a BOM before a real Verdict: FAIL must still count as a content verdict, not infra.
        stem = "o-666666666666-p1s1"
        self.h.write_plan([self.h.brief(stem)])
        self.h.add_result(stem, "failed", "\ufeffVerdict: FAIL: the widget does not work\n")
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][0]["stem"], stem)
        self.assertFalse(p.get("retry_attempts"))
        self.assertEqual(p["state"], "blocked")

    def test_blocked_piece_is_requeued_then_completes(self):
        # A piece whose worker ended blocked (no content verdict) goes back to the workers in a loop.
        stem = "o-777777777777-p1s1"
        self.h.write_plan([self.h.brief(stem)])
        self.h.add_result(stem, "blocked", None)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][0]["stem"], stem + "r1")
        self.assertEqual(p["briefs"][0]["retry_count"], 1)
        self.assertEqual(p["briefs"][0]["retry_reason"], "worker ended blocked")
        self.assertEqual(p["state"], "running")
        self.assertEqual(p["retry_attempts"][0]["action"], "scheduled")
        self.assertFalse((self.h.queue / (stem + "r1.md")).exists())

        self.now += 60
        self.h.advance()
        qf = self.h.queue / (stem + "r1.md")
        self.assertTrue(qf.exists())
        text = qf.read_text(encoding="utf-8")
        self.assertIn("RETRY:", text)
        self.assertIn("worker ended blocked", text)
        self.assertEqual(self.h.read_plan()["retry_attempts"][0]["action"], "queued")

        self.h.add_result(stem + "r1", "done", PASS_RESULT)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["state"], "done")
        self.assertEqual(p["finished"], 1)

    def test_blocked_piece_retry_cap_then_plan_blocked(self):
        self.set_cfg(max_retries=1, base_delay_s=0)
        stem = "o-888888888888-p1s1"
        self.h.write_plan([self.h.brief(stem)])
        self.h.add_result(stem, "blocked", None)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][0]["stem"], stem + "r1")
        self.h.add_result(stem + "r1", "blocked", None)
        self.now += 5
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["state"], "blocked")
        self.assertEqual(p["briefs"][0]["stem"], stem + "r1")
        self.assertEqual(p["briefs"][0]["retry_count"], 1)
        self.assertFalse((self.h.queue / (stem + "r2.md")).exists())

    def test_blocked_piece_with_real_fail_verdict_not_requeued(self):
        stem = "o-999999999999-p1s1"
        self.h.write_plan([self.h.brief(stem)])
        self.h.add_result(stem, "blocked", FAIL_RESULT)
        self.h.advance()
        p = self.h.read_plan()
        self.assertEqual(p["briefs"][0]["stem"], stem)
        self.assertFalse(p.get("retry_attempts"))
        self.assertEqual(p["state"], "blocked")

if __name__ == "__main__":
    unittest.main(verbosity=2)
