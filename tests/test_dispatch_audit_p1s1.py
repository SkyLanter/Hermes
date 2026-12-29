#!/usr/bin/env python3
"""Audit tests for the orchestrator dispatch loop and handoff dedupe.

Covers:
- a brief marked queued whose queue file vanished with no job folder is recovered;
- a freshly queued brief inside the grace window is not re-queued early;
- a queued brief that already has a job folder is never re-queued;
- a manager planning failure placeholder is replanned when the handoff is dropped again;
- handoff parts whitespace is normalized before the fingerprint is computed.
"""
import contextlib
import importlib.util
import io
import json
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORCH_DIR = HERE.parent / "orchestrator"
STUBS = HERE / "planner_stubs"
for _p in (str(ORCH_DIR), str(STUBS)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Load orchestrator with the test-only review stubs, then restore sys.modules and sys.path so
# this module never shadows the real review modules for sibling test modules in the same run.
_saved = {n: sys.modules.get(n) for n in ("review_gate", "review_runner")}
sys.modules["review_gate"] = _load("review_gate", STUBS / "review_gate.py")
sys.modules["review_runner"] = _load("review_runner", STUBS / "review_runner.py")
try:
    O = _load("orch_audit_p1s1", ORCH_DIR / "orchestrator.py")
finally:
    for _n, _old in _saved.items():
        if _old is None:
            sys.modules.pop(_n, None)
        else:
            sys.modules[_n] = _old
while str(STUBS) in sys.path:
    sys.path.remove(str(STUBS))
H = _load("handoff_audit_p1s1", ORCH_DIR / "handoff.py")


def noop(_msg):
    pass


class Harness:
    def __init__(self, tmp: Path):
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

    def brief(self, stem, **extra):
        b = {"piece": "piece " + stem, "done_means": "proof", "kind": "coding",
             "phase": 1, "stem": stem, "queued": False}
        b.update(extra)
        return b

    def write_plan(self, briefs, wid="W-AUDIT-1"):
        plan = {"work_id": wid, "goal": "audit goal", "state": "running",
                "count": len(briefs), "briefs": briefs, "decided_at": O.now_s()}
        (self.od / "plans" / (wid + ".json")).write_text(json.dumps(plan), encoding="utf-8")
        return plan

    def read_plan(self, wid="W-AUDIT-1"):
        return json.loads((self.od / "plans" / (wid + ".json")).read_text(encoding="utf-8"))

    def advance(self):
        O.advance(self.root, self.queue, self.results, self.logs.append)


class LostQueuedBriefTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-queue-"))
        self.h = Harness(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_lost_queued_brief_is_requeued(self):
        stem = "o-aaaa11111111-p1s1"
        self.h.write_plan([self.h.brief(stem, queued=True)])  # no queued_at, queue empty, no folder
        self.h.advance()
        self.assertTrue((self.h.queue / (stem + ".md")).exists(),
                        "a queued brief missing from the queue with no job folder must be re-queued")
        plan = self.h.read_plan()
        self.assertTrue(plan["briefs"][0]["queued"])
        self.assertTrue(any("QUEUE RECOVER" in line for line in self.h.logs), self.h.logs)

    def test_fresh_queued_brief_is_not_requeued_immediately(self):
        stem = "o-aaaa11111112-p1s1"
        self.h.write_plan([self.h.brief(stem, queued=True, queued_at=time.time())])
        self.h.advance()
        self.assertFalse((self.h.queue / (stem + ".md")).exists(),
                         "a just-queued brief must get its grace window before recovery")

    def test_queued_brief_with_job_folder_is_not_requeued(self):
        stem = "o-aaaa11111113-p1s1"
        self.h.write_plan([self.h.brief(stem, queued=True)])
        d = self.h.results / ("20261227-000000-" + stem)
        d.mkdir()
        (d / "status.json").write_text(json.dumps({"state": "running", "device": "nuc2"}), encoding="utf-8")
        self.h.advance()
        self.assertFalse((self.h.queue / (stem + ".md")).exists(),
                         "a piece that already has a job folder is never queued twice")
        self.assertTrue(self.h.read_plan()["briefs"][0]["queued"])


class ManagerPlaceholderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-plan-"))
        self.h = Harness(self.tmp)
        self.wid = "W-20261227-120000-abcdef"
        self.inbox = self.h.od / "inbox" / (self.wid + ".json")
        self.inbox.write_text(json.dumps({
            "id": self.wid, "to": "orchestrator", "goal": "do the thing",
            "fingerprint": "fp1", "idem_key": ""}), encoding="utf-8")
        self._orig = O.ask_manager

    def tearDown(self):
        O.ask_manager = self._orig
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_manager_failure_placeholder_is_replanned_on_redrop(self):
        def boom(*_a, **_k):
            raise RuntimeError("manager down")
        O.ask_manager = boom
        O.process_inbox(self.h.root, ["mgr"], 5, noop)
        plan = self.h.read_plan(self.wid)
        self.assertEqual(plan["state"], "blocked")
        self.assertEqual(plan["briefs"], [])

        calls = {"n": 0}

        def good(*_a, **_k):
            calls["n"] += 1
            return {"already_done": False, "reason": "two pieces", "subagents": [
                {"piece": "work one", "done_means": "x", "kind": "coding", "phase": 1,
                 "needs": None, "owns": ["a.txt"], "check": False},
                {"piece": "check it", "done_means": "x", "kind": "review", "phase": 2,
                 "needs": [1], "owns": ["qa/check/"], "check": True}]}
        O.ask_manager = good
        self.inbox.write_text(json.dumps({
            "id": self.wid, "to": "orchestrator", "goal": "do the thing",
            "fingerprint": "fp1", "idem_key": ""}), encoding="utf-8")
        O.process_inbox(self.h.root, ["mgr"], 5, noop)
        self.assertEqual(calls["n"], 1, "re-dropped handoff was never replanned")
        plan = self.h.read_plan(self.wid)
        self.assertEqual(plan["state"], "running")
        self.assertEqual(len(plan["briefs"]), 2)


class HandoffPartsFingerprintTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="audit-handoff-"))
        self._argv = sys.argv

    def tearDown(self):
        sys.argv = self._argv
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _run(self, parts):
        sys.argv = ["handoff.py", "--root", str(self.tmp), "--goal", "same goal",
                    "--parts", parts, "--no-kick"]
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = H.main()
        return rc, json.loads(buf.getvalue().strip().splitlines()[-1])

    def test_parts_whitespace_is_normalized_in_fingerprint(self):
        rc1, out1 = self._run("alpha  beta|gamma")
        self.assertEqual(rc1, 0)
        self.assertFalse(out1.get("duplicate"))
        rc2, out2 = self._run("alpha beta | gamma")
        self.assertEqual(rc2, 0)
        self.assertTrue(out2.get("duplicate"),
                        "same parts with different spacing must be detected as a duplicate")
        self.assertEqual(len(list((self.tmp / "orchestrator" / "inbox").glob("*.json"))), 1)


if __name__ == "__main__":
    unittest.main()
