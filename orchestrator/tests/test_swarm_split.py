"""Tests for the swarm-splitting rules (manager prompt + splitter gate).

Run from the repo root:
    python -B -m unittest discover -s orchestrator/tests -p "test_*.py" -v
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


def _load():
    _install_stubs()
    if str(SRC.parent) not in sys.path:
        sys.path.insert(0, str(SRC.parent))
    spec = importlib.util.spec_from_file_location("orchestrator_split_under_test", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


orch = _load()


def work(piece, owns):
    return {"piece": piece, "done_means": "proof", "kind": "coding", "phase": 1, "owns": owns}


def check(needs=(1,), owns=("qa/check/",)):
    return {"piece": "independently check the work with real tests", "done_means": "Verdict line",
            "kind": "review", "phase": 2, "needs": list(needs), "check": True, "owns": list(owns)}


def plan(subs, **extra):
    return {"reason": "split by deliverable", "subagents": subs, **extra}


class SplitGateTests(unittest.TestCase):
    def run_ok(self, p):
        return orch.split_check(orch.validate(p))

    def test_valid_multi_piece_plan_with_check_passes(self):
        out = self.run_ok(plan([
            work("build parser module", ["src/parser/"]),
            work("build cli page", ["src/cli.py"]),
            check(needs=(1, 2)),
        ]))
        self.assertEqual([s["check"] for s in out["subagents"]], [False, False, True])
        self.assertEqual(out["subagents"][2]["owns"], ["qa/check/"])

    def test_owns_must_be_a_list_of_paths(self):
        for bad in ("src/a.py", None, [1], [""], [None]):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    orch.validate(plan([
                        {**work("a", []), "owns": bad},
                        work("b", ["src/b.py"]),
                        check(),
                    ]))

    def test_exact_overlap_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", ["src/a.py"]), work("b", ["src/a.py"]), check()]))
        self.assertIn("ownership overlap", str(cm.exception))

    def test_parent_folder_overlap_rejected(self):
        with self.assertRaises(ValueError):
            self.run_ok(plan([work("a", ["src/"]), work("b", ["src/a.py"]), check()]))

    def test_glob_overlap_rejected(self):
        with self.assertRaises(ValueError):
            self.run_ok(plan([work("a", ["src/*.py"]), work("b", ["src/a.py"]), check()]))

    def test_paths_normalized_before_overlap(self):
        with self.assertRaises(ValueError):
            self.run_ok(plan([work("a", ["src\\a.py"]), work("b", ["./SRC/a.py"]), check()]))

    def test_sibling_folders_do_not_overlap(self):
        out = self.run_ok(plan([work("a", ["src/parser/"]), work("b", ["src/router/"]), check(needs=(1, 2))]))
        self.assertEqual(len(out["subagents"]), 3)

    def test_owns_path_variants_normalize_to_same_file(self):
        for v in ("./src/a.py", "src/./a.py", "src//a.py", "SRC\\a.py"):
            with self.subTest(v=v):
                with self.assertRaises(ValueError) as cm:
                    self.run_ok(plan([work("a", ["src/a.py"]), work("b", [v]), check()]))
                self.assertIn("ownership overlap", str(cm.exception))

    def test_owns_root_absolute_and_parent_paths_rejected(self):
        for bad in (".", "./", "/src/a.py", "C:/src/a.py", "src/../a.py", ".."):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.run_ok(plan([work("a", [bad]), work("b", ["src/b.py"]), check()]))

    def test_empty_owns_on_a_piece_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", []), work("b", ["src/b.py"]), check()]))
        self.assertIn("owns", str(cm.exception))

    def test_bracket_name_is_literal_not_a_glob(self):
        # [id] / [ab] are real literal path characters, so these are different files, not an overlap.
        self.assertFalse(orch.owns_overlap("src/[ab].py", "src/a.py"))
        self.assertFalse(orch.owns_overlap("app/[id]/page.tsx", "app/about/page.tsx"))
        out = self.run_ok(plan([work("a", ["src/[ab].py"]), work("b", ["src/a.py"]), check(needs=(1, 2))]))
        self.assertEqual(len(out["subagents"]), 3)

    def test_glob_overlap_with_folder_or_other_glob_rejected(self):
        for pa, pb in (("src/**/*.py", "src/parser/"),
                       ("src/*/a.py", "src/parser/"),
                       ("src/a*.py", "src/*b.py")):
            with self.subTest(pa=pa, pb=pb):
                with self.assertRaises(ValueError) as cm:
                    self.run_ok(plan([work("a", [pa]), work("b", [pb]), check()]))
                self.assertIn("ownership overlap", str(cm.exception))

    def test_unrelated_glob_and_sibling_folders_do_not_overlap(self):
        out = self.run_ok(plan([
            work("a", ["src/parser/*.py"]),
            work("b", ["tests/test_*.py"]),
            check(needs=(1, 2), owns=("qa/check/",)),
        ]))
        self.assertEqual(len(out["subagents"]), 3)
        self.assertFalse(orch.owns_overlap("src/a*.py", "tests/README.md"))

    def test_phase1_review_pieces_are_work_unless_flagged_check(self):
        p = plan([
            {"piece": "review module a", "done_means": "notes", "kind": "review", "phase": 1,
             "owns": ["docs/review-a.md"]},
            {"piece": "review module b", "done_means": "notes", "kind": "review", "phase": 1,
             "owns": ["docs/review-b.md"]},
            check(needs=(1, 2)),
        ])
        out = self.run_ok(p)
        self.assertEqual([s["check"] for s in out["subagents"]], [False, False, True])

    def test_review_kind_with_explicit_check_false_is_a_work_piece(self):
        p = plan([
            {"piece": "peer review the notes file", "done_means": "notes", "kind": "review",
             "phase": 1, "owns": ["docs/review.md"], "check": False},
            work("write the notes file", ["docs/notes.md"]),
            check(needs=(1, 2)),
        ])
        out = self.run_ok(p)
        self.assertFalse(out["subagents"][0]["check"])
        self.assertTrue(out["subagents"][2]["check"])

    def test_brief_text_without_owns_is_neutral(self):
        p = {"work_id": "W-2", "goal": "g", "briefs": []}
        b = {"stem": "s2", "kind": "coding", "piece": "old saved plan", "done_means": "d",
             "phase": 1, "check": False}
        txt = orch.brief_text(p, b, [])
        self.assertIn("FILES YOU OWN: not recorded; write only the files your piece requires", txt)
        self.assertNotIn("no work files", txt)

    def test_owns_overlap_treats_dot_as_job_root(self):
        self.assertTrue(orch.owns_overlap(".", "src/a.py"))
        self.assertTrue(orch.owns_overlap("src/a.py", "./"))
        self.assertFalse(orch.owns_overlap("src/a.py", "src/b.py"))

    def test_missing_check_piece_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", ["src/a.py"]), work("b", ["src/b.py"])]))
        self.assertIn("independent check piece", str(cm.exception))

    def test_check_piece_in_phase1_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([
                work("a", ["src/a.py"]),
                {**check(needs=()), "phase": 1},
            ]))
        self.assertIn("after the work", str(cm.exception))

    def test_check_piece_may_follow_work_in_phase1_via_needs(self):
        # needs may only name an earlier phase, so a valid check is always after phase 1 work
        with self.assertRaises(ValueError):
            orch.validate(plan([work("a", ["src/a.py"]), check(needs=[1]) | {"phase": 1}]))

    def test_check_piece_with_empty_needs_rejected(self):
        # needs: [] means no wait at all, so a check piece must never use it
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", ["src/a.py"]), check(needs=(), owns=("qa/check/",)) | {"needs": []}]))
        self.assertIn("after the work", str(cm.exception))

    def test_check_piece_must_name_a_work_piece(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([
                work("a", ["src/a.py"]),
                {**check(needs=(1,)), "kind": "review", "phase": 2},
                {"piece": "second checker", "done_means": "x", "kind": "review", "phase": 3,
                 "needs": [2], "check": True, "owns": ["qa/check2/"]},
            ]))
        self.assertIn("at least one work piece", str(cm.exception))

    def test_collapsed_single_work_piece_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("do the whole job in one giant piece", ["src/"]), check()]))
        self.assertIn("collapsed plan", str(cm.exception))

    def test_atomic_single_work_piece_with_check_passes(self):
        out = self.run_ok(plan([work("fix one typo in README", ["README.md"]), check()], atomic=True))
        self.assertTrue(out["atomic"])
        self.assertEqual(len(out["subagents"]), 2)

    def test_atomic_needs_a_reason(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("fix one typo", ["README.md"]), check()], atomic=True, reason=""))
        self.assertIn("reason", str(cm.exception))

    def test_atomic_requires_boolean_true(self):
        for bad in ("true", 1, None):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.run_ok(plan([work("fix one typo", ["README.md"]), check()], atomic=bad))

    def test_check_must_cover_every_work_piece(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", ["src/a.py"]), work("b", ["src/b.py"]),
                              work("c", ["src/c.py"]), check(needs=(1,))]))
        self.assertIn("cover every work piece", str(cm.exception))

    def test_work_after_the_only_check_is_rejected(self):
        p = plan([work("a", ["src/a.py"]),
                  check(needs=(1,)),
                  {**work("late", ["src/late.py"]), "phase": 3, "needs": [1]}])
        with self.assertRaises(ValueError) as cm:
            self.run_ok(p)
        self.assertIn("cover every work piece", str(cm.exception))

    def test_atomic_limited_to_one_concrete_file(self):
        for owns in (["src/"], ["src"], ["src", "docs"], ["src/", "docs/", "tests/"], ["src/*.py"], ["src/*/a.py"], ["src/{a,b}.py"], ["src/**"]):
            with self.subTest(owns=owns):
                with self.assertRaises(ValueError) as cm:
                    self.run_ok(plan([work("giant atomic", owns), check()], atomic=True))
                self.assertIn("atomic", str(cm.exception))
        out = self.run_ok(plan([work("fix one typo", ["README.md"]), check()], atomic=True))
        self.assertTrue(out["atomic"])

    def test_brace_glob_overlap_rejected(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", ["src/{a,b}.py"]), work("b", ["src/a.py"]), check(needs=(1, 2))]))
        self.assertIn("ownership overlap", str(cm.exception))
        self.assertTrue(orch.owns_overlap("src/{a,b}.py", "src/b.py"))

    def test_glob_does_not_match_unrelated_filename(self):
        self.assertFalse(orch.owns_overlap("src/a*.py", "src/readme.md"))
        self.assertFalse(orch.owns_overlap("src/a*.py", "src/b*.py"))
        self.assertTrue(orch.owns_overlap("src/a*.py", "src/a1.py"))

    def test_nested_brace_glob_overlap_rejected(self):
        # Nested braces expand fully: src/{a,{b,c}}.py owns src/b.py and src/c.py.
        self.assertEqual(sorted(orch._expand_braces("src/{a,{b,c}}.py")),
                         ["src/a.py", "src/b.py", "src/c.py"])
        self.assertTrue(orch.owns_overlap("src/{a,{b,c}}.py", "src/b.py"))
        self.assertTrue(orch.owns_overlap("src/{a,{b,c}}.py", "src/c.py"))
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", ["src/{a,{b,c}}.py"]), work("b", ["src/b.py"]), check(needs=(1, 2))]))
        self.assertIn("ownership overlap", str(cm.exception))

    def test_glob_matching_an_ancestor_folder_overlaps_concrete_file(self):
        # src/* matches the folder src/parser, which holds src/parser/a.py.
        self.assertTrue(orch.owns_overlap("src/*", "src/parser/a.py"))
        self.assertTrue(orch.owns_overlap("src/a*", "src/ab/c.py"))
        self.assertFalse(orch.owns_overlap("src/*.py", "src/parser/a.py"))
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", ["src/*"]), work("b", ["src/parser/a.py"]), check(needs=(1, 2))]))
        self.assertIn("ownership overlap", str(cm.exception))

    def test_dependent_phase2_may_edit_a_phase1_file(self):
        p = plan([work("a", ["src/a.py"]), work("b", ["src/b.py"]),
                  {"piece": "merge both", "done_means": "x", "kind": "coding", "phase": 2,
                   "needs": [1, 2], "owns": ["src/a.py", "src/merge.txt"]},
                  {"piece": "check", "done_means": "x", "kind": "review", "phase": 3,
                   "needs": [1, 2, 3], "check": True, "owns": ["qa/check/"]}])
        out = self.run_ok(p)
        self.assertEqual(len(out["subagents"]), 4)
        # Two parallel phase-1 pieces still may not share a file.
        with self.assertRaises(ValueError):
            self.run_ok(plan([work("a", ["src/a.py"]), work("b", ["src/a.py"]), check(needs=(1, 2))]))

    def test_kind_review_counts_as_check_without_flag(self):
        c = {k: v for k, v in check(needs=(1, 2)).items() if k != "check"}
        out = self.run_ok(plan([work("a", ["src/a.py"]), work("b", ["src/b.py"]), c]))
        self.assertTrue(out["subagents"][2]["check"])

    def test_check_piece_cannot_own_a_work_file(self):
        with self.assertRaises(ValueError) as cm:
            self.run_ok(plan([work("a", ["src/a.py"]), check(owns=["src/a.py"])]))
        self.assertIn("ownership overlap", str(cm.exception))

    def test_already_done_plan_passes_split_gate(self):
        out = orch.split_check(orch.validate({"already_done": True, "reason": "done", "subagents": []}))
        self.assertTrue(out["already_done"])

    def test_prompt_states_swarm_split_rules(self):
        prompt = orch.PROMPT.format(max=orch.MAX_SUBAGENTS, kinds=", ".join(orch.KINDS),
                                    instruction="x", recent="", error="")
        for needle in ("SWARM SPLIT", "Never collapse a job into one giant piece",
                       "INDEPENDENT CHECK PIECE", "FILE OWNERSHIP", '"owns"', '"check": true',
                       '"atomic": true'):
            self.assertIn(needle, prompt)
        self.assertNotIn("No minimum, no quota", prompt)
        self.assertNotIn("One small task = 1", prompt)

    def test_brief_text_lists_owned_files(self):
        p = {"work_id": "W-1", "goal": "split it", "briefs": []}
        b = {"stem": "s1", "kind": "coding", "piece": "build parser", "done_means": "tests pass",
             "owns": ["src/parser/", "qa/check/"], "phase": 1, "check": False, "needs": None}
        txt = orch.brief_text(p, b, [])
        self.assertIn("FILES YOU OWN: src/parser/, qa/check/", txt)
        b2 = {**b, "owns": []}
        self.assertIn("FILES YOU OWN: not recorded; write only the files your piece requires", orch.brief_text(p, b2, []))


class ManagerRetryTests(unittest.TestCase):
    def _run_manager(self, answers):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "orchestrator").mkdir()
        counter = root / "count.txt"
        answers_file = root / "answers.json"
        answers_file.write_text(json.dumps(answers), encoding="utf-8")
        script = root / "fake_manager.py"
        script.write_text(
            "import sys, json, pathlib\n"
            "answers = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
            "c = pathlib.Path(sys.argv[2])\n"
            "n = int(c.read_text() or 0) if c.exists() else 0\n"
            "c.write_text(str(n + 1))\n"
            "print(json.dumps(answers[min(n, len(answers) - 1)]))\n", encoding="utf-8")
        cmd = [sys.executable, str(script), str(answers_file), str(counter)]
        return root, cmd, counter

    def test_manager_retries_after_splitter_rejection(self):
        no_check = plan([work("a", ["src/a.py"]), work("b", ["src/b.py"])])
        good = plan([work("a", ["src/a.py"]), work("b", ["src/b.py"]), check([1, 2])])
        root, cmd, counter = self._run_manager([no_check, good])
        out = orch.ask_manager(root, {"goal": "g"}, "", cmd, 30)
        self.assertEqual(int(counter.read_text()), 2)
        self.assertEqual(len(out["subagents"]), 3)
        self.assertIn("Your previous answer was rejected", (root / "orchestrator" / "manager-prompt.txt").read_text(encoding="utf-8"))

    def test_manager_fails_after_three_overlapping_plans(self):
        bad = plan([work("a", ["src/a.py"]), work("b", ["src/a.py"]), check()])
        root, cmd, counter = self._run_manager([bad])
        with self.assertRaises(RuntimeError) as cm:
            orch.ask_manager(root, {"goal": "g"}, "", cmd, 30)
        self.assertIn("ownership overlap", str(cm.exception))
        self.assertEqual(int(counter.read_text()), 3)


if __name__ == "__main__":
    unittest.main()
