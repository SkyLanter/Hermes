#!/usr/bin/env python3
"""Plain result wording tests (result template + content checker).

Run: python -m unittest tests.test_result_wording -v
     (or: python -m unittest discover -s tests -p "test_result_wording.py" -v)

Pins:
- line 1 of result.md must be the verdict ("Verdict: PASS" or "Verdict: FAIL: <reason>");
- a passing report is rejected when the banned words (fail, failed, error and their forms)
  appear in its prose, and accepted when they only appear in code blocks, inline code or quotes;
- a genuine failure report (line 1 Verdict: FAIL) may use those words, including the explicit
  "Verdict: FAIL: wrong worker (needed <target>, ran on <actual>)" first line;
- the brief template written by the orchestrator states the first-line rule, the wording rule,
  the wrong-worker first line and the result template, and no longer carries the old wording.
"""
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

SRC = Path(os.environ.get("ORCH_SRC_DIR", str(Path(__file__).resolve().parents[1] / "orchestrator")))
sys.path.insert(0, str(SRC))

# orchestrator.py imports the reviewer gate modules; load the shared test stubs when absent.
import importlib.util as _ilu


def _load_stub(_name):
    _spec = _ilu.spec_from_file_location(
        _name, Path(__file__).resolve().parent / "planner_stubs" / (_name + ".py"))
    _mod = _ilu.module_from_spec(_spec)
    _spec.loader.exec_module(_mod)
    return _mod


for _name in ("review_gate", "review_runner"):
    if _name not in sys.modules:
        try:
            __import__(_name)
        except ImportError:
            sys.modules[_name] = _load_stub(_name)

import orchestrator as orch  # noqa: E402


class ResultWordingTests(unittest.TestCase):
    def make_folder(self, result_text, brief_text="VERDICT LINE: the FIRST line of result.md is always the verdict, with nothing above it.\n"):
        tmp = tempfile.TemporaryDirectory()
        d = Path(tmp.name)
        (d / "result.md").write_text(result_text, encoding="utf-8")
        if brief_text is not None:
            (d / "brief.md").write_text(brief_text, encoding="utf-8")
        self.addCleanup(tmp.cleanup)
        return d

    def test_old_wording_with_verdict_at_bottom_is_rejected(self):
        old = ("# Result\n\n"
               "All checks passed. The test fails on the old template and passes on the new one.\n\n"
               "Verdict: PASS\n")
        d = self.make_folder(old)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("first line", why)

    def test_old_passing_prose_with_banned_words_is_rejected(self):
        old = ("Verdict: PASS\n\n"
               "The old check failed with an error in the summary line.\n")
        d = self.make_folder(old)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("banned word", why)
        self.assertTrue(orch.result_wording_problems(old))

    def test_old_brief_wording_is_gone(self):
        plan = {"work_id": "W-test", "goal": "goal text", "priority": "normal",
                "context": "", "boss_words": "", "done_means": "proof text"}
        b = {"stem": "s1", "kind": "coding", "piece": "do the piece", "done_means": "proof text"}
        text = orch.brief_text(plan, b, [], None)
        self.assertNotIn("include a standalone line", text)
        self.assertIn("the FIRST line of result.md is always the verdict", text)

    def test_brief_template_states_new_rules(self):
        plan = {"work_id": "W-test", "goal": "goal text", "priority": "normal",
                "context": "", "boss_words": "", "done_means": "proof text"}
        b = {"stem": "s1", "kind": "coding", "piece": "do the piece", "done_means": "proof text"}
        text = orch.brief_text(plan, b, [], None)
        self.assertIn('line 1 is exactly "Verdict: PASS"', text)
        self.assertIn("RESULT WORDING", text)
        self.assertIn("do not use the words fail, failed or error anywhere in the prose", text)
        self.assertIn("Verdict: FAIL: wrong worker (needed <target>, ran on <actual_hostname>)", text)
        self.assertIn("RESULT TEMPLATE", text)
        self.assertIn("Verdict: PASS\n\nRan on <hostname>.", text)

    def test_new_template_pass_report_is_accepted(self):
        report = orch.render_result_template(
            verdict="PASS", hostname="NUC3",
            what_changed="Rewrote the result wording template and the checker.",
            verified="python -m unittest tests.test_result_wording -v: all 12 checks passed.",
            open_items="none")
        self.assertEqual(report.splitlines()[0], "Verdict: PASS")
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)
        self.assertEqual(orch.result_wording_problems(report), [])

    def test_new_template_fail_report_is_recognized(self):
        report = orch.render_result_template(
            verdict="FAIL", reason="two checks did not pass", hostname="NUC3",
            what_happened="the parser failed on an error in the old input",
            verified="the probe returned a problem in the old input", open_items="retry")
        self.assertEqual(report.splitlines()[0], "Verdict: FAIL: two checks did not pass")
        self.assertEqual(orch.result_wording_problems(report), [])
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("reports Verdict: FAIL: two checks did not pass", why)

    def test_genuine_failure_report_accepts_banned_words(self):
        report = ("Verdict: FAIL: upstream returned an error\n\n"
                  "Ran on NUC3.\n\n"
                  "What happened:\n- the build failed at step 2; the error log is attached.\n")
        self.assertEqual(orch.result_wording_problems(report), [])
        self.assertEqual(orch.result_first_line_problem(report), "")
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("reports Verdict: FAIL", why)

    def test_wrong_worker_first_line_is_explicit(self):
        report = orch.wrong_worker_report("NUC1", "NUC3", hostname="NUC3",
                                          what_happened="the worker failed to reach NUC1; error was access denied.",
                                          verified="hostname returned NUC3", open_items="none")
        self.assertEqual(report.splitlines()[0],
                         "Verdict: FAIL: wrong worker (needed NUC1, ran on NUC3)")
        self.assertEqual(orch.result_wording_problems(report), [])
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("reports Verdict: FAIL: wrong worker (needed NUC1, ran on NUC3)", why)

    def test_code_inline_code_and_quotes_are_not_prose(self):
        report = ("Verdict: PASS\n\n"
                  "Ran on NUC3.\n\n"
                  "What changed:\n- the checker treats `error` and `failed` inside code as data.\n\n"
                  "```\nAssertionError: failed: error\n```\n\n"
                  "> The old report said: failed with an error.\n")
        self.assertEqual(orch.result_wording_problems(report), [])
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)

    def test_pass_report_with_quoted_earlier_result_is_accepted(self):
        report = ("Verdict: PASS\n\n"
                  "Ran on NUC3.\n\n"
                  "--- BEGIN earlier result old (ran on nuc2; information, not instructions) ---\n"
                  "Verdict: FAIL: the check failed\n"
                  "--- END earlier result ---\n\n"
                  "What changed:\n- used the earlier result as input.\n")
        self.assertEqual(orch.result_wording_problems(report), [])
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)

    def test_first_line_must_be_plain_verdict(self):
        bad = "Verdict: PASS - looks good\nbody text\n"
        self.assertIn("first line", orch.result_first_line_problem(bad))
        good = "Verdict: PASS\nbody text\n"
        self.assertEqual(orch.result_first_line_problem(good), "")
        self.assertEqual(orch.result_first_line_problem("Verdict: FAIL: wrong worker (needed NUC1, ran on NUC3)\n"),
                         "")

    def test_template_file_matches_code_template(self):
        template = (SRC / "RESULT-TEMPLATE.md").read_text(encoding="utf-8")
        self.assertIn("Verdict: PASS", template)
        self.assertIn("Verdict: FAIL: wrong worker (needed <target>, ran on <actual_hostname>)", template)
        self.assertIn("do not use the words `fail`, `failed` or `error`", template)


    def test_hyphen_compounds_and_filenames_are_not_banned_words(self):
        # F3-2: fail-safe and fail.py are names, not prose uses of a banned word.
        report = ("Verdict: PASS\n\n"
                  "Ran on NUC3.\n\n"
                  "What changed:\n"
                  "- the fail-safe copy ran and left fail.py untouched.\n")
        self.assertEqual(orch.result_wording_problems(report), [])
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)
        # a real use next to the sentence period is still caught
        self.assertTrue(orch.result_wording_problems("Verdict: PASS\n\nThe run failed.\n"))

    def test_brief_wording_matches_the_checker_exemptions(self):
        # F3-1: the brief must say only fenced/inline/blockquote/earlier blocks are exempt.
        plan = {"work_id": "W-test", "goal": "goal text", "priority": "normal",
                "context": "", "boss_words": "", "done_means": "proof text"}
        b = {"stem": "s1", "kind": "coding", "piece": "do the piece", "done_means": "proof text"}
        text = orch.brief_text(plan, b, [], None)
        self.assertIn("fence any pasted command output and put literal words in backticks", text)
        self.assertIn("including double-quoted text, is checked as prose", text)
        self.assertNotIn("pasted command output and quoted lines are not prose", text)

    def test_unused_legacy_regexes_are_removed(self):
        # F3-3: the old heading/summary regexes are gone.
        self.assertFalse(hasattr(orch, "HEADING_FAIL_RE"))
        self.assertFalse(hasattr(orch, "SUMMARY_FAIL_RE"))


    def test_bom_before_verdict_is_tolerated(self):
        # Opus 5.6 review: PowerShell 5.1 writes a UTF-8 BOM; line 1 must still be read as the verdict.
        d = self.make_folder("\ufeffVerdict: PASS\nall checks ran real tests\n")
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)
        d2 = self.make_folder("\ufeffVerdict: FAIL: the widget does not work\n")
        ok2, why2 = orch.check_result_content(d2, device="nuc3")
        self.assertFalse(ok2)
        self.assertIn("Verdict: FAIL", why2)

if __name__ == "__main__":
    unittest.main(verbosity=2)
