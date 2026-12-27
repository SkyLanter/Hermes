#!/usr/bin/env python3
"""End-to-end checks for the integrated three-piece fix.

Run: python -m unittest tests.test_integration_e2e -v

Covers, on the merged tree:
1. wake note sections survive a wake write;
2. a wake scan acts on a state-only change;
3. a glitch-failed piece is auto-requeued and completes;
4. a genuine content failure is not requeued;
5. a passing report starts with Verdict: PASS and uses no banned words in prose.
"""
import json
import os
import sys
import tempfile
import time
import types
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
PLUGIN_DIR = ROOT / "plugins" / "hermes-wake"
sys.path.insert(0, str(PLUGIN_DIR))
sys.path.insert(0, str(ORCH_DIR))  # orchestrator's hyper_proactive must win over plugins/hermes-wake's same-named module

import importlib.util as _ilu


def _load_stub(_name):
    _spec = _ilu.spec_from_file_location(_name, ROOT / "tests" / "planner_stubs" / (_name + ".py"))
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


if "review_gate" not in sys.modules:
    try:
        __import__("review_gate")
    except ImportError:
        sys.modules["review_gate"] = _load_stub("review_gate")

import review_runner  # noqa: E402
if not hasattr(review_runner, "busy"):
    review_runner.busy = lambda path: False
if not hasattr(review_runner, "unsupported"):
    review_runner.unsupported = lambda cfg: None

import orchestrator as O  # noqa: E402
import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402

PACIFIC = timezone(timedelta(hours=-8))
PASS_RESULT = "Verdict: PASS\nall checks ran real tests\n"
FAIL_RESULT = "Verdict: FAIL: the widget does not work\n"


class Sink:
    def __init__(self):
        self.calls = []

    def __call__(self, prompt, meta):
        self.calls.append((prompt, meta))
        return True


class WakeEndToEnd(unittest.TestCase):
    def test_note_sections_survive_and_scan_acts(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        (d / "inbox").mkdir()
        (d / "inbox" / "old.json").write_text("{}", encoding="utf-8")
        note_path = d / "HERMES-WAKE-NOTE.md"
        note = ("---\nschema: hermes-wake/1\nupdated: 2026-12-26 09:00:00 PT\nupdated_by: hermes\n"
                "session_id: null\n---\n\n"
                "## Priority Todos\n- [ ] t-001 [P1] keep sections\n\n"
                "## Task Details\n### t-001 keep sections\n- goal: never wipe\n\n"
                "## Background Info\n- bg-001 2026-12-26 fyi watcher healthy\n\n"
                "## Last Session Notes\n### 2026-12-26 08:40 PT (session s-1)\n- did: read contract\n")
        note_path.write_text(note, encoding="utf-8")
        results = d / "RESULTS-FOR-HERMES.md"
        results.write_text("## W-9 job\n- state: running\n", encoding="utf-8")
        jobs = d / "jobs"
        jobs.mkdir()
        cfg = {"interval_seconds": 300, "nudge_poll_seconds": 3600, "quiet_start_hour": 22,
               "quiet_end_hour": 7, "note_tz_offset": -8, "wake_note": str(note_path),
               "results": str(results), "inbox_dir": str(d / "inbox"), "results_dir": str(jobs),
               "jobs_dir": str(jobs), "watcher_state": "", "to_hermes": "", "goals": "",
               "device_status": "", "router_heartbeat": "", "cron_jobs": "", "jobs_md": "",
               "fleet_md": "", "limits_claude": "", "limits_opencode": "", "collector_bin": "",
               "collector_config": "", "collector_timeout_s": 5}
        snap = {"prs": {"count": 1, "items": ["#12d"]}, "devices": {"devices": {"nuc": "on"}},
                "wake_note": {"present": True}}
        now = [datetime(2026, 12, 26, 20, 0, 0, tzinfo=PACIFIC).timestamp()]
        sink = Sink()
        eng = E.WakeEngine(sink, cfg=cfg, clock=lambda: now[0], note_module=WN,
                           snapshot_provider=lambda c: dict(snap),
                           state_path=str(d / "state" / "wake-state.json"))
        eng.poll()  # prime
        (d / "inbox" / "handoff-9.json").write_text('{"goal": "x"}', encoding="utf-8")
        out = eng.poll()
        self.assertTrue(out["fired"])
        after = note_path.read_text(encoding="utf-8")
        for line in ("- [ ] t-001 [P1] keep sections", "### t-001 keep sections",
                     "- bg-001 2026-12-26 fyi watcher healthy"):
            self.assertIn(line, after)
        # state-only change inside RESULTS-FOR-HERMES.md fires and calls the sink
        calls_before = eng.sink_calls
        results.write_text("## W-9 job\n- state: blocked\n", encoding="utf-8")
        st = os.stat(results)
        os.utime(results, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
        now[0] += 1
        out = eng.poll()
        self.assertTrue(out["fired"], "state-only scan change did not act")
        self.assertEqual(eng.sink_calls, calls_before + 1)
        self.assertEqual(len(sink.calls), eng.sink_calls)


class RequeueEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.root = root / "root"
        self.od = self.root / "orchestrator"
        (self.od / "plans").mkdir(parents=True)
        (self.od / "inbox").mkdir()
        (self.od / "processed").mkdir()
        self.queue = self.root / "queue"
        self.results = self.root / "results"
        self.queue.mkdir()
        self.results.mkdir()
        self.now = 1000.0
        self._orig_now = O._now
        O._now = lambda: self.now
        # completed work moves the plan to done (the shared planner stub reports "running" for
        # the reviewer-tick tests); restore the original after each test
        self._orig_tick = O.review_gate.tick
        O.review_gate.tick = lambda *a, **k: "done"
        self.logs = []

    def tearDown(self):
        O._now = self._orig_now
        O.review_gate.tick = self._orig_tick

    def log(self, msg):
        self.logs.append(msg)

    def brief(self, stem):
        return {"piece": "piece " + stem, "done_means": "proof in result.md", "kind": "coding",
                "phase": 1, "stem": stem, "queued": False}

    def write_plan(self, stems):
        plan = {"work_id": "W-E2E-1", "goal": "e2e goal", "state": "running", "count": len(stems),
                "briefs": [self.brief(s) for s in stems], "decided_at": O.now_s()}
        O.save_plan(self.root, plan)

    def read_plan(self):
        return O.read_json(self.od / "plans" / "W-E2E-1.json")

    def add_result(self, stem, state, result=None):
        d = self.results / ("20261226-000000-" + stem)
        d.mkdir(parents=True, exist_ok=True)
        (d / "status.json").write_text(json.dumps({"state": state, "device": "nuc3"}), encoding="utf-8")
        if result is not None:
            (d / "result.md").write_text(result, encoding="utf-8")
        (d / "brief.md").write_text("Verdict: PASS required\n", encoding="utf-8")

    def advance(self):
        O.advance(self.root, self.queue, self.results, self.log)

    def test_glitch_failed_piece_is_requeued_and_completes(self):
        stems = ["o-eeeeeeeeeeee-p1s1", "o-eeeeeeeeeeee-p1s2"]
        self.write_plan(stems)
        self.add_result(stems[0], "done", PASS_RESULT)
        self.add_result(stems[1], "failed", None)
        self.advance()
        plan = self.read_plan()
        self.assertEqual(plan["briefs"][1]["stem"], stems[1] + "r1")
        self.assertEqual(plan["briefs"][1]["retry_count"], 1)
        self.assertEqual(plan["retry_attempts"][0]["next_in_s"], 60)
        self.assertFalse((self.queue / (stems[1] + "r1.md")).exists())
        self.now += 61
        self.advance()
        qf = self.queue / (stems[1] + "r1.md")
        self.assertTrue(qf.exists())
        self.assertIn("RETRY:", qf.read_text(encoding="utf-8"))
        self.add_result(stems[1] + "r1", "done", PASS_RESULT)
        self.advance()
        plan = self.read_plan()
        self.assertEqual(plan["state"], "done")
        self.assertEqual(plan["finished"], 2)
        O.write_summary(self.root)
        summary = (self.od / "RESULTS-FOR-HERMES.md").read_text(encoding="utf-8")
        self.assertIn("Verdict: PASS", summary)
        self.assertIn("Retries: piece 2 retry 1/3", summary)

    def test_genuine_failure_is_not_requeued(self):
        stems = ["o-ffffffffffff-p1s1", "o-ffffffffffff-p1s2"]
        self.write_plan(stems)
        self.add_result(stems[0], "done", PASS_RESULT)
        self.add_result(stems[1], "done", FAIL_RESULT)
        for _ in range(3):
            self.advance()
            self.now += 200
        plan = self.read_plan()
        self.assertEqual(plan["state"], "blocked")
        self.assertEqual([b["stem"] for b in plan["briefs"]], stems)
        self.assertFalse(plan.get("retry_attempts"))
        self.assertFalse(list(self.queue.glob("*.md")))

    def test_passing_report_first_line_and_plain_prose(self):
        report = O.render_result_template(
            verdict="PASS", hostname="NUC3",
            what_changed="Merged the wake note, requeue and plain wording fixes on one branch; note sections survive and a glitch piece is requeued.",
            verified="python -m unittest tests.test_integration_e2e -v: 6 checks passed.", open_items="none")
        self.assertEqual(report.splitlines()[0], "Verdict: PASS")
        self.assertEqual(O.result_wording_problems(report), [])
        d = Path(self.tmp.name) / "report"
        d.mkdir()
        (d / "result.md").write_text(report, encoding="utf-8")
        (d / "brief.md").write_text("Verdict: PASS required\n", encoding="utf-8")
        ok, why = O.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)
        plan = {"work_id": "W-test", "goal": "goal", "priority": "normal", "context": "",
                "boss_words": "", "done_means": "proof"}
        b = {"stem": "s1", "kind": "coding", "piece": "do it", "done_means": "proof"}
        text = O.brief_text(plan, b, [], None)
        self.assertIn('line 1 is exactly "Verdict: PASS"', text)


if __name__ == "__main__":
    unittest.main()
