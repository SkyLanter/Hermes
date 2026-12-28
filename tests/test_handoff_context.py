#!/usr/bin/env python3
"""Handoff context budget checks (PR 68 blocking item 2).

The worker rules and the previous failure always go first into the handoff context and are
never cut; only the user's context is trimmed to the room left under 8000 characters.

Run: python -m unittest tests.test_handoff_context -v
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

import full_pipeline_cli as cli  # noqa: E402

FAILURE_PREFIX = cli.FAILURE_PREFIX

RULES = ("Do not merge", "Do not write any Boss OK line", "Do not edit SOUL.md")
BRANCH = "pipeline/job-long"
FAILURE = "worker failed: Verdict: FAIL, the branch was not pushed"
LONG = "U" * 12000


class Done:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout.encode("utf-8")
        self.stderr = b""
        self.returncode = returncode


class Capture:
    """Fake command runner that records the handoff.py argv and replies with a work id."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, capture_output=True, timeout=None):
        self.calls.append([str(a) for a in argv])
        return Done(json.dumps({"ok": True, "id": "W-1"}))

    def context(self):
        argv = self.calls[-1]
        return next(a.split("=", 1)[1] for a in argv if a.startswith("--context="))


class HandoffContextTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.runner = Capture()
        self.adapters = cli.LiveAdapters("SkyLanter/Hermes", self.tmp, self.tmp / "orch",
                                         self.tmp / "state.json", runner=self.runner,
                                         which=lambda n: "C:/fake/" + n, kick=False)
        self.adapters.set_context({"id": "job-long"})

    def test_long_context_keeps_rules_branch_and_previous_failure(self):
        plan = self.adapters.plan({"goal": "fix the bug", "context": LONG,
                                   "previous_failure": FAILURE, "parts": []})
        self.adapters.dispatch(dict(plan, dispatch_key="job-long-a2"))
        context = self.runner.context()
        self.assertLessEqual(len(context), 8000)
        for needle in (*RULES, BRANCH, FAILURE):
            self.assertIn(needle, context)
        self.assertTrue(context.startswith(plan["context_rules"]))
        self.assertLess(context.index(BRANCH), context.index(FAILURE))
        self.assertLess(context.index(FAILURE), context.index("UUUU"))
        user_part = context.split("\n", 2)[-1]
        self.assertTrue(user_part.startswith("UUUU"))
        self.assertLess(len(user_part), len(LONG))

    def test_plan_context_is_under_the_limit_and_ordered(self):
        plan = self.adapters.plan({"goal": "fix the bug", "context": LONG,
                                   "previous_failure": FAILURE, "parts": []})
        context = plan["context"]
        self.assertLessEqual(len(context), 8000)
        for needle in (*RULES, BRANCH, FAILURE):
            self.assertIn(needle, context)
        self.assertTrue(context.startswith(plan["context_rules"]))
        self.assertEqual(plan["context_failure"], FAILURE)

    def test_short_context_is_not_cut(self):
        plan = self.adapters.plan({"goal": "g", "context": "short user note",
                                   "previous_failure": FAILURE, "parts": []})
        context = plan["context"]
        self.assertIn("short user note", context)
        self.assertLess(context.index(FAILURE), context.index("short user note"))

    def test_rules_and_failure_survive_even_when_they_fill_the_limit(self):
        big_failure = "F" * 7000
        plan = self.adapters.plan({"goal": "g", "context": LONG,
                                   "previous_failure": big_failure, "parts": []})
        context = plan["context"]
        for needle in (*RULES, BRANCH):
            self.assertIn(needle, context)
        self.assertIn(big_failure, context)
        self.assertLessEqual(len(context), 8000)
        user_part = context.split("\n", 2)[-1]
        self.assertLess(len(user_part), len(LONG))
        self.assertTrue(user_part.startswith("UUUU"))
        self.adapters.dispatch(dict(plan, dispatch_key="job-long-a3"))
        sent = self.runner.context()
        self.assertIn(big_failure, sent)
        for needle in (*RULES, BRANCH):
            self.assertIn(needle, sent)

    def test_fix_handoff_keeps_rules_with_long_findings(self):
        self.adapters.rec = {"id": "job-long", "pending_fix": {"round": 1}}
        findings = "finding detail " * 900
        self.adapters.fix("sonnet-5.6", findings, "a" * 40)
        context = self.runner.context()
        for needle in (*RULES, BRANCH):
            self.assertIn(needle, context)
        self.assertLessEqual(len(context), 8000)
        self.assertTrue((self.tmp / "state.json.fixes.json").exists())
        self.assertIn("Reviewer findings", context)


class CliRetryContextTests(unittest.TestCase):
    """The failure text from a real worker retry reaches the next handoff whole, after the rules."""

    def test_retry_handoff_keeps_rules_first_and_failure_whole(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name)
        handoff = t / "handoff.json"
        handoff.write_text(json.dumps({"id": "job1", "goal": "add the widget", "context": LONG}),
                           encoding="utf-8")
        orch = t / "orch"
        plans = orch / "orchestrator" / "plans"
        calls = []
        jobs = {}

        def runner(argv, input=None, capture_output=True, timeout=None, cwd=None):
            argv = [str(a) for a in argv]
            calls.append(argv)
            if len(argv) > 1 and argv[1].endswith("handoff.py"):
                key = next(a.split("=", 1)[1] for a in argv if a.startswith("--idem-key="))
                if key not in jobs:
                    wid = f"W-{len(jobs) + 1}"
                    jobs[key] = wid
                    plans.mkdir(parents=True, exist_ok=True)
                    body = {"state": "failed", "note": "worker boom"} if key.endswith("-a1") else {"state": "done", "note": "ok"}
                    (plans / f"{wid}.json").write_text(json.dumps(body), encoding="utf-8")
                return Done(json.dumps({"ok": True, "id": jobs[key]}))
            if argv[0] == "gh" and argv[2] == "list":
                return Done("[]")
            return Done("")

        now = [1000.0]
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            cli.main(["--handoff", str(handoff), "--state", str(t / "state.json"),
                      "--repo-path", str(t), "--orch-root", str(orch), "--poll-seconds", "60",
                      "--max-steps", "10"],
                     runner=runner, which=lambda n: "C:/fake/" + n, exists=lambda p: True,
                     sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
        retry = [c for c in calls if "--idem-key=job1-a2" in c]
        self.assertEqual(len(retry), 1)
        context = next(a.split("=", 1)[1] for a in retry[0] if a.startswith("--context="))
        self.assertLessEqual(len(context), 8000)
        self.assertTrue(context.startswith("Repository SkyLanter/Hermes."))
        self.assertIn("Do not merge", context)
        self.assertIn("Do not write any Boss OK line", context)
        self.assertIn("Do not edit SOUL.md", context)
        self.assertIn("pipeline/job1", context)
        self.assertIn("worker failed: worker boom", context)
        self.assertLess(context.index("worker failed"), context.index("UUUU"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
