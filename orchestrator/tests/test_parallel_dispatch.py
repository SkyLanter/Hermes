"""Tests for the orchestrator parallel-dispatch change (PR #6).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_*.py" -v

review_gate and review_runner are replaced by small stubs so the tests run on a
repo copy that does not carry the reviewer slot modules.
"""
import importlib.util
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / "orchestrator.py"


def _install_stubs():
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


def tearDownModule():
    """Remove the stub modules injected for this test module so later modules see the real ones."""
    for name in ("review_gate", "review_runner"):
        mod = sys.modules.get(name)
        if mod is not None and getattr(mod, "__file__", None) is None:
            sys.modules.pop(name, None)


def _load():
    _install_stubs()
    # orchestrator.py imports its sibling module planner_speed, so its own folder must be importable.
    if str(SRC.parent) not in sys.path:
        sys.path.insert(0, str(SRC.parent))
    spec = importlib.util.spec_from_file_location("orchestrator_under_test", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


orch = _load()


class ValidateNeedsTests(unittest.TestCase):
    def plan(self, subs):
        return {"reason": "test", "subagents": subs}

    def test_needs_are_kept_and_sorted(self):
        out = orch.validate(self.plan([
            {"piece": "a", "done_means": "x", "kind": "coding", "phase": 1},
            {"piece": "b", "done_means": "x", "kind": "coding", "phase": 1},
            {"piece": "c", "done_means": "x", "kind": "coding", "phase": 2, "needs": [2, 1, 2]},
        ]))
        self.assertEqual(out["subagents"][2]["needs"], [1, 2])
        self.assertIsNone(out["subagents"][0]["needs"])  # omitted stays absent: old phase gate applies

    def test_explicit_empty_needs_is_no_wait(self):
        out = orch.validate(self.plan([
            {"piece": "a", "done_means": "x", "kind": "coding", "phase": 1},
            {"piece": "b", "done_means": "x", "kind": "coding", "phase": 2, "needs": []},
        ]))
        self.assertEqual(out["subagents"][1]["needs"], [])

    def test_omitted_needs_on_phase2_is_kept_as_none(self):
        out = orch.validate(self.plan([
            {"piece": "a", "done_means": "x", "kind": "coding", "phase": 1},
            {"piece": "b", "done_means": "x", "kind": "coding", "phase": 2},
        ]))
        self.assertIsNone(out["subagents"][1]["needs"])
        self.assertFalse(orch.piece_ready({"briefs": [
            {**out["subagents"][0], "stem": "a"}, {**out["subagents"][1], "stem": "b"}]},
            {**out["subagents"][1], "stem": "b"}, {"a": False, "b": False}))

    def test_needs_may_only_name_earlier_pieces(self):
        bad = [
            [0], [2], [-1], [3], ["1"], [True], "1", [1.0],
        ]
        for needs in bad:
            with self.subTest(needs=needs):
                with self.assertRaises(ValueError):
                    orch.validate(self.plan([
                        {"piece": "a", "done_means": "x", "kind": "coding", "phase": 1},
                        {"piece": "b", "done_means": "x", "kind": "coding", "phase": 1, "needs": needs},
                    ]))

    def test_odd_needs_value_rejected(self):
        with self.assertRaises(ValueError):
            orch.validate(self.plan([
                {"piece": "a", "done_means": "x", "kind": "coding", "phase": 1},
                {"piece": "b", "done_means": "x", "kind": "coding", "phase": 2, "needs": {"1": 1}},
            ]))

    def test_needs_cannot_name_same_or_later_phase(self):
        with self.assertRaises(ValueError):  # same phase
            orch.validate(self.plan([
                {"piece": "a", "done_means": "x", "kind": "coding", "phase": 1},
                {"piece": "b", "done_means": "x", "kind": "coding", "phase": 1, "needs": [1]},
            ]))
        with self.assertRaises(ValueError):  # earlier index but later phase would form a cycle
            orch.validate(self.plan([
                {"piece": "a", "done_means": "x", "kind": "coding", "phase": 1},
                {"piece": "b", "done_means": "x", "kind": "coding", "phase": 3},
                {"piece": "c", "done_means": "x", "kind": "coding", "phase": 2, "needs": [2]},
            ]))

    def test_null_needs_rejected(self):
        with self.assertRaises(ValueError):
            orch.validate(self.plan([
                {"piece": "a", "done_means": "x", "kind": "coding", "phase": 1},
                {"piece": "b", "done_means": "x", "kind": "coding", "phase": 2, "needs": None},
            ]))

    def test_earlier_phase_piece_may_have_higher_index(self):
        out = orch.validate(self.plan([
            {"piece": "a", "done_means": "x", "kind": "coding", "phase": 2, "needs": [2]},
            {"piece": "b", "done_means": "x", "kind": "coding", "phase": 1},
        ]))
        self.assertEqual(out["subagents"][0]["needs"], [2])
        plan = {"briefs": [{**s, "stem": f"s{i}"} for i, s in enumerate(out["subagents"], 1)]}
        self.assertEqual(orch.dep_stems(plan, plan["briefs"][0]), ["s2"])
        self.assertFalse(orch.piece_ready(plan, plan["briefs"][0], {"s1": False, "s2": False}))
        self.assertTrue(orch.piece_ready(plan, plan["briefs"][0], {"s1": False, "s2": True}))

    def test_needs_to_invalid_phase_piece_raises_value_error(self):
        for bad_phase in (None, "1", 0, True):
            with self.subTest(bad_phase=bad_phase):
                with self.assertRaises(ValueError) as cm:
                    orch.validate({"subagents": [
                        {"piece": "a", "done_means": "x", "kind": "coding", "phase": 2, "needs": [2]},
                        {"piece": "b", "done_means": "x", "kind": "coding", "phase": bad_phase},
                    ]})
                self.assertIn("phase", str(cm.exception))

    def test_breadth_cap_is_28_pieces(self):
        self.assertEqual(orch.MAX_SUBAGENTS, 28)
        subs = [{"piece": f"p{i}", "done_means": "x", "kind": "coding", "phase": 1} for i in range(28)]
        self.assertEqual(len(orch.validate(self.plan(subs))["subagents"]), 28)
        subs.append({"piece": "p28", "done_means": "x", "kind": "coding", "phase": 1})
        with self.assertRaises(ValueError):
            orch.validate(self.plan(subs))

    def test_prompt_documents_needs_and_parallel_phases(self):
        self.assertIn('"needs": []', orch.PROMPT)
        self.assertIn("Ready pieces start as soon as THEIR inputs exist", orch.PROMPT)
        self.assertNotIn("phase 1 runs first", orch.PROMPT)


class ReadyGateTests(unittest.TestCase):
    def setUp(self):
        self.plan = {"briefs": [
            {"stem": "a", "phase": 1, "needs": []},
            {"stem": "b", "phase": 1, "needs": []},
            {"stem": "c", "phase": 2, "needs": [1]},
            {"stem": "d", "phase": 2},
            {"stem": "e", "phase": 3, "needs": []},
        ]}

    def test_needs_waits_only_for_named_pieces(self):
        b = self.plan["briefs"][2]
        self.assertEqual(orch.dep_stems(self.plan, b), ["a"])
        passed = {"a": True, "b": False, "c": False, "d": False, "e": False}
        self.assertTrue(orch.piece_ready(self.plan, b, passed))
        self.plan["briefs"][2]["needs"] = [1, 2]
        self.assertFalse(orch.piece_ready(self.plan, b, passed))

    def test_no_needs_waits_for_every_earlier_phase(self):
        d = self.plan["briefs"][3]  # phase 2, no needs -> every phase 1 piece
        self.assertEqual(orch.dep_stems(self.plan, d), ["a", "b"])
        self.assertFalse(orch.piece_ready(self.plan, d, {"a": True}))
        self.assertTrue(orch.piece_ready(self.plan, d, {"a": True, "b": True}))
        late = {"stem": "f", "phase": 3}  # no needs -> every piece of earlier phases, including phase 2
        self.plan["briefs"].append(late)
        self.assertEqual(orch.dep_stems(self.plan, late), ["a", "b", "c", "d"])

    def test_empty_needs_is_ready_at_once(self):
        e = self.plan["briefs"][4]
        self.assertEqual(orch.dep_stems(self.plan, e), [])
        self.assertTrue(orch.piece_ready(self.plan, e, {}))


def _write_result(folder: Path, text="Verdict: PASS\n"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "result.md").write_text(text, encoding="utf-8")
    (folder / "status.json").write_text(json.dumps({"state": "done", "device": "nuc3"}), encoding="utf-8")


class AdvanceParallelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "orchestrator" / "plans").mkdir(parents=True)
        (self.root / "orchestrator" / "inbox").mkdir()
        (self.root / "orchestrator" / "reviews").mkdir()
        (self.root / "orchestrator" / "reviewer.json").write_text("{}", encoding="utf-8")
        self.queue = self.root / "queue"
        self.results = self.root / "results"
        self.queue.mkdir()
        self.results.mkdir()
        self.logs = []

        def log(msg):
            self.logs.append(msg)

        self.log = log
        # check_result_content reads result.md; keep the real check off in this unit test.
        self._orig_check = orch.check_result_content
        orch.check_result_content = lambda folder, device="", cache=None: (True, "")

    def tearDown(self):
        orch.check_result_content = self._orig_check
        self.tmp.cleanup()

    def save(self, plan):
        p = self.root / "orchestrator" / "plans" / f"{plan['work_id']}.json"
        p.write_text(json.dumps(plan), encoding="utf-8")

    def queued(self):
        return sorted(p.name for p in self.queue.glob("*.md"))

    def test_all_ready_phase1_pieces_queue_in_one_tick(self):
        plan = {"work_id": "w1", "goal": "g", "state": "running", "briefs": [
            {"stem": "stema", "phase": 1, "needs": [], "queued": False, "kind": "coding", "piece": "a", "done_means": "x"},
            {"stem": "stemb", "phase": 1, "needs": [], "queued": False, "kind": "coding", "piece": "b", "done_means": "x"},
            {"stem": "stemc", "phase": 1, "needs": [], "queued": False, "kind": "coding", "piece": "c", "done_means": "x"},
        ]}
        self.save(plan)
        orch.advance(self.root, self.queue, self.results, self.log)
        self.assertEqual(self.queued(), ["stema.md", "stemb.md", "stemc.md"])

    def test_needs_piece_queues_as_soon_as_its_input_passes(self):
        plan = {"work_id": "w2", "goal": "g", "state": "running", "briefs": [
            {"stem": "stema", "phase": 1, "needs": [], "queued": True, "kind": "coding", "piece": "a", "done_means": "x"},
            {"stem": "stemb", "phase": 1, "needs": [], "queued": True, "kind": "coding", "piece": "b", "done_means": "x"},
            {"stem": "stemc", "phase": 2, "needs": [1], "queued": False, "kind": "coding", "piece": "c", "done_means": "x"},
            {"stem": "stemd", "phase": 2, "needs": [2], "queued": False, "kind": "coding", "piece": "d", "done_means": "x"},
            {"stem": "steme", "phase": 2, "queued": False, "kind": "coding", "piece": "e", "done_means": "x"},
        ]}
        self.save(plan)
        _write_result(self.results / "20261226-job-stema")
        (self.results / "20261226-job-stemb").mkdir()  # still running: not passed, no failure
        (self.results / "20261226-job-stemb" / "status.json").write_text(
            json.dumps({"state": "running", "device": "nuc2"}), encoding="utf-8")
        orch.advance(self.root, self.queue, self.results, self.log)
        self.assertEqual(self.queued(), ["stemc.md"])
        brief = (self.queue / "stemc.md").read_text(encoding="utf-8")
        self.assertIn("Earlier results:", brief)

    def test_empty_needs_phase2_piece_queues_at_once_behind_running_phase1(self):
        plan = {"work_id": "w6", "goal": "g", "state": "running", "briefs": [
            {"stem": "stema", "phase": 1, "needs": [], "queued": True, "kind": "coding", "piece": "a", "done_means": "x"},
            {"stem": "stemb", "phase": 2, "needs": [], "queued": False, "kind": "coding", "piece": "b", "done_means": "x"},
        ]}
        self.save(plan)
        (self.results / "20261226-job-stema").mkdir()
        (self.results / "20261226-job-stema" / "status.json").write_text(
            json.dumps({"state": "running", "device": "nuc2"}), encoding="utf-8")
        orch.advance(self.root, self.queue, self.results, self.log)
        self.assertEqual(self.queued(), ["stemb.md"], "needs: [] must not wait for a still-running phase 1 piece")

    def test_inline_results_carry_only_the_pieces_own_dependencies(self):
        plan = {"work_id": "w7", "goal": "g", "state": "running", "briefs": [
            {"stem": "stema", "phase": 1, "needs": [], "queued": True, "kind": "coding", "piece": "a", "done_means": "x"},
            {"stem": "stemb", "phase": 1, "needs": [], "queued": True, "kind": "coding", "piece": "b", "done_means": "x"},
            {"stem": "stemc", "phase": 2, "needs": [1], "queued": False, "kind": "coding", "piece": "c", "done_means": "x"},
        ]}
        self.save(plan)
        _write_result(self.results / "20261226-job-stema", "Verdict: PASS\nMARKER_FROM_A\n")
        _write_result(self.results / "20261226-job-stemb", "Verdict: PASS\nMARKER_FROM_B\n")
        orch.advance(self.root, self.queue, self.results, self.log)
        brief = (self.queue / "stemc.md").read_text(encoding="utf-8")
        self.assertIn("MARKER_FROM_A", brief)
        self.assertNotIn("MARKER_FROM_B", brief)

    def test_unpassed_piece_is_not_requeued_and_running_is_marked(self):
        plan = {"work_id": "w3", "goal": "g", "state": "running", "briefs": [
            {"stem": "stema", "phase": 1, "needs": [], "queued": False, "kind": "coding", "piece": "a", "done_means": "x"},
            {"stem": "stemb", "phase": 1, "needs": [], "queued": False, "kind": "coding", "piece": "b", "done_means": "x"},
        ]}
        self.save(plan)
        _write_result(self.results / "20261226-job-stema")
        (self.results / "20261226-job-stemb").mkdir()
        (self.results / "20261226-job-stemb" / "status.json").write_text(json.dumps({"state": "running", "device": "nuc2"}), encoding="utf-8")
        orch.advance(self.root, self.queue, self.results, self.log)
        self.assertEqual(self.queued(), [])
        saved = json.loads((self.root / "orchestrator" / "plans" / "w3.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["briefs"][1]["queued"])
        # A second tick must not requeue it, and a queued=True brief with no result folder stays unqueued.
        saved["briefs"][0]["queued"] = True
        self.save(saved)
        orch.advance(self.root, self.queue, self.results, self.log)
        self.assertEqual(self.queued(), [])
        self.assertEqual(self.logs.count("QUEUED stemb"), 0)


class ValidatedPlanFlowTests(unittest.TestCase):
    """validate() -> save_plan() -> advance(): needs must survive and the fallback must gate phase 2."""
    setUp = AdvanceParallelTests.setUp
    tearDown = AdvanceParallelTests.tearDown
    save = AdvanceParallelTests.save
    queued = AdvanceParallelTests.queued

    def test_validated_phase2_without_needs_waits_for_phase1(self):
        validated = orch.validate({"reason": "r", "subagents": [
            {"piece": "one", "done_means": "x", "kind": "coding", "phase": 1},
            {"piece": "two", "done_means": "x", "kind": "coding", "phase": 1},
            {"piece": "check", "done_means": "x", "kind": "coding", "phase": 2},
            {"piece": "late", "done_means": "x", "kind": "coding", "phase": 2, "needs": [1]},
        ]})
        plan = {"work_id": "w4", "goal": "g", "state": "running",
                "briefs": [{**s, "stem": f"stem{i}", "queued": False}
                           for i, s in enumerate(validated["subagents"], 1)]}
        self.save(plan)
        # only the phase 1 pieces and the needs=[]-style piece? 'late' needs [1] and phase 1 is not passed yet
        orch.advance(self.root, self.queue, self.results, self.log)
        self.assertEqual(self.queued(), ["stem1.md", "stem2.md"])
        # brief 3 (phase 2, no needs) must NOT be queued; brief 4 waits for piece 1
        # now piece 1 passes while piece 2 is still running
        _write_result(self.results / "20261226-job-stem1")
        (self.results / "20261226-job-stem2").mkdir()
        (self.results / "20261226-job-stem2" / "status.json").write_text(
            json.dumps({"state": "running", "device": "nuc3"}), encoding="utf-8")
        orch.advance(self.root, self.queue, self.results, self.log)
        self.assertEqual(self.queued(), ["stem1.md", "stem2.md", "stem4.md"])
        # piece 2 passes too: the phase 2 piece without needs is queued now
        _write_result(self.results / "20261226-job-stem2")
        orch.advance(self.root, self.queue, self.results, self.log)
        self.assertIn("stem3.md", self.queued())


class ProcessInboxHookTests(unittest.TestCase):
    def test_on_plan_runs_after_plan_is_saved(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for d in ("inbox", "processed", "plans"):
                (root / "orchestrator" / d).mkdir(parents=True)
            (root / "orchestrator" / "inbox" / "w9.json").write_text(json.dumps({
                "id": "w9", "to": "orchestrator", "goal": "do a thing"}), encoding="utf-8")
            orig = orch.ask_manager
            orch.ask_manager = lambda *a, **k: {"reason": "one", "already_done": False, "subagents": [
                {"piece": "p", "done_means": "x", "kind": "coding", "phase": 1, "needs": []}]}
            seen = []
            try:
                orch.process_inbox(root, ["x"], 5, lambda m: None,
                                   on_plan=lambda: seen.append(len(list((root / "orchestrator" / "plans").glob("*.json")))))
            finally:
                orch.ask_manager = orig
            self.assertEqual(seen, [1])

    def test_main_dispatches_before_planning(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for d in ("inbox", "processed", "plans"):
                (root / "orchestrator" / d).mkdir(parents=True)
            events = []
            orig = (orch.advance, orch.process_inbox, orch.write_summary, orch.send_reports,
                    orch.acquire_lock, orch.proactive_on, sys.argv)
            class L:
                def close(self):
                    events.append("unlock")
            orch.advance = lambda *a, **k: events.append("advance")
            def fake_inbox(*a, **k):
                events.append("inbox")
                cb = k.get("on_plan")
                if cb:
                    cb()
            orch.process_inbox = fake_inbox
            orch.write_summary = lambda *a, **k: None
            orch.send_reports = lambda *a, **k: None
            orch.acquire_lock = lambda p: L()
            orch.proactive_on = lambda r: False
            sys.argv = ["orchestrator.py", "--root", str(root)]
            try:
                rc = orch.main()
            finally:
                (orch.advance, orch.process_inbox, orch.write_summary, orch.send_reports,
                 orch.acquire_lock, orch.proactive_on, sys.argv) = orig
            self.assertEqual(rc, 0)
            self.assertEqual(events, ["advance", "inbox", "advance", "unlock"])


if __name__ == "__main__":
    unittest.main()
