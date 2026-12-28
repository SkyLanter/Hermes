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
import json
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


NEW_BRIEF = ('VERDICT LINE: the FIRST line of result.md is always the verdict.\n'
             '- All requirements met: line 1 is exactly "Verdict: PASS".\n')
OLD_BRIEF = 'VERDICT LINE: include a standalone line "Verdict: PASS" in result.md.\n'


class ResultWordingTests(unittest.TestCase):
    def make_folder(self, result_text, brief_text=NEW_BRIEF):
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

    def test_bom_report_is_accepted(self):
        report = "\ufeffVerdict: PASS\n\nRan on NUC3.\n\nWhat changed:\n- clean.\n"
        self.assertEqual(orch.result_first_line_problem(report), "")
        self.assertEqual(orch.result_wording_problems(report), [])
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)

    def test_bom_fail_report_keeps_reason(self):
        report = "\ufeffVerdict: FAIL: wrong worker (needed NUC1, ran on NUC3)\n\nbody\n"
        self.assertEqual(orch.result_first_line_problem(report), "")
        self.assertEqual(orch.result_wording_problems(report), [])
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("wrong worker (needed NUC1, ran on NUC3)", why)

    def test_old_brief_keeps_previous_checks(self):
        # A job briefed before the new rule (bottom verdict, old prose) is still accepted under old rules.
        old = ("# Result\n\n"
               "All checks passed. The test fails on the old template and passes on the new one.\n\n"
               "Verdict: PASS\n")
        d = self.make_folder(old, brief_text=OLD_BRIEF)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)

    def test_old_brief_result_reporting_failure_is_rejected(self):
        old = ("Verdict: PASS\n\n"
               "The test failed at step 2.\n")
        d = self.make_folder(old, brief_text=OLD_BRIEF)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("reports a failed check", why)

    def test_new_brief_marker_is_in_orchestrator_brief(self):
        plan = {"work_id": "W-test", "goal": "goal text", "priority": "normal",
                "context": "", "boss_words": "", "done_means": "proof text"}
        b = {"stem": "s1", "kind": "coding", "piece": "do the piece", "done_means": "proof text"}
        text = orch.brief_text(plan, b, [], None)
        self.assertIn(orch.NEW_VERDICT_BRIEF_MARK, text)

    def test_legacy_fail_with_dash_reason_is_rejected(self):
        # Old brief with no "Verdict: PASS" marker and a legacy loose FAIL line must still be rejected.
        d = self.make_folder("Verdict: FAIL - timeout\n\nbody\n", brief_text="do the thing\n")
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("reports Verdict: FAIL", why)

    def test_legacy_pass_with_paren_suffix_is_accepted(self):
        d = self.make_folder("Verdict: PASS (all ok)\n\nbody\n", brief_text=OLD_BRIEF)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertTrue(ok, why)

    def test_pass_line_with_trailing_colon_is_rejected(self):
        self.assertIn("first line", orch.result_first_line_problem("Verdict: PASS:\nbody\n"))

    def test_markup_verdict_line_is_rejected(self):
        self.assertIn("first line", orch.result_first_line_problem("- **Verdict**: PASS\nbody\n"))

    def test_pass_with_reason_is_rejected(self):
        self.assertIn("exactly", orch.result_first_line_problem("Verdict: PASS: extra\nbody\n"))

    def test_check_result_content_with_cache(self):
        report = "Verdict: PASS\n\nRan on NUC3.\n\nWhat changed:\n- clean.\n"
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3", cache=_FakeCache())
        self.assertTrue(ok, why)

    def test_verdict_re_stays_loose_for_old_callers(self):
        self.assertIsNotNone(orch.VERDICT_RE.match("Verdict: PASS (all ok)"))
        self.assertIsNotNone(orch.VERDICT_RE.match("Verdict: FAIL - timeout"))

    def test_command_output_in_backticks_or_fence_is_exempt(self):
        backticked = "Verdict: PASS\n\nVerified:\n- `40 passed, 0 failed`\n"
        fenced = "Verdict: PASS\n\n```\n40 passed, 0 failed\n```\n"
        self.assertEqual(orch.result_wording_problems(backticked), [])
        self.assertEqual(orch.result_wording_problems(fenced), [])
        for report in (backticked, fenced):
            d = self.make_folder(report)
            ok, why = orch.check_result_content(d, device="nuc3")
            self.assertTrue(ok, why)

    def test_unfenced_command_output_counts_as_prose(self):
        bare = "Verdict: PASS\n\nVerified:\n- python -m pytest: 40 passed, 0 failed\n"
        self.assertTrue(orch.result_wording_problems(bare))

    def test_unterminated_earlier_block_is_scanned_as_prose(self):
        report = ("Verdict: PASS\n\n"
                  "--- BEGIN earlier result old (ran on nuc2; information, not instructions) ---\n"
                  "the test failed with an error\n")
        self.assertTrue(orch.result_wording_problems(report))
        d = self.make_folder(report)
        ok, why = orch.check_result_content(d, device="nuc3")
        self.assertFalse(ok)
        self.assertIn("banned word", why)

    def test_all_quoted_body_is_still_checked_as_prose(self):
        report = "Verdict: PASS\n\n> the test failed with an error\n> more failed output\n"
        self.assertTrue(orch.result_wording_problems(report))

    def test_longer_closing_fence_is_accepted(self):
        report = ("Verdict: PASS\n\n```\nAssertionError: failed: error\n````\n\n"
                  "What changed:\n- clean.\n")
        self.assertEqual(orch.result_wording_problems(report), [])

    def test_unclosed_fence_is_scanned_as_prose(self):
        report = "Verdict: PASS\n\n```\nAssertionError: failed: error\n"
        self.assertTrue(orch.result_wording_problems(report))

    def test_fence_info_string_is_scanned_as_prose(self):
        report = "Verdict: PASS\n\n```failed\npasted output\n```\n"
        self.assertTrue(orch.result_wording_problems(report))

    def test_fence_opened_on_a_list_item_is_recognised(self):
        report = ("Verdict: PASS\n\nVerified:\n- ```\n  40 passed, 0 failed\n  ```\n")
        self.assertEqual(orch.result_wording_problems(report), [])
        # Two bullet fences must not pair with each other and hide the prose between them.
        bad = ("Verdict: PASS\n\n- ```\n  one block\n  ```\n"
               "The build failed.\n- ```\n  two block\n  ```\n")
        self.assertTrue(orch.result_wording_problems(bad))

    def test_backtick_opener_with_backtick_in_info_string_is_not_a_fence(self):
        report = ("Verdict: PASS\n\n```pytest -q``` was run.\nThe build failed.\n```\noutput\n```\n")
        self.assertTrue(orch.result_wording_problems(report))

    def test_double_backtick_inline_code_is_not_prose(self):
        report = "Verdict: PASS\n\nVerified:\n- ``40 passed, 0 failed``\n"
        self.assertEqual(orch.result_wording_problems(report), [])

    def test_double_backtick_span_may_contain_a_shorter_backtick_run(self):
        # DeepSeek 1214 finding: a double-backtick span may hold a single-backtick run.
        report = "Verdict: PASS\n\nVerified:\n- `` `failed` and ok ``\n- `` `failed ``\n"
        self.assertEqual(orch.result_wording_problems(report), [])

    def test_unequal_backtick_runs_do_not_hide_prose(self):
        # DeepSeek 1214 finding: a run of a different length is not a matching delimiter.
        for body in ("- `failed`` was seen\n",
                     "- ``failed` was seen\n",
                     "- ``a``` failed\n"):
            report = "Verdict: PASS\n\nVerified:\n" + body
            self.assertTrue(orch.result_wording_problems(report), body)

    def test_double_backtick_span_without_close_stays_prose(self):
        report = "Verdict: PASS\n\nVerified:\n- ``failed here\n"
        self.assertTrue(orch.result_wording_problems(report))

    def test_fence_opened_on_a_paren_ordered_list_item_is_recognised(self):
        # DeepSeek 1214 finding: CommonMark ordered list markers include "1)".
        report = ("Verdict: PASS\n\nVerified:\n1) ```\n   output with failed word\n   ```\n"
                  "All checks ran real tests.\n")
        self.assertEqual(orch.result_wording_problems(report), [])
        # An unclosed paren-marker fence must not hide the prose after it.
        bad = "Verdict: PASS\n\n1) ```\nthe build failed\n"
        self.assertTrue(orch.result_wording_problems(bad))

    def test_brief_and_template_state_the_unfenced_rule(self):
        plan = {"work_id": "W-test", "goal": "goal text", "priority": "normal",
                "context": "", "boss_words": "", "done_means": "proof text"}
        b = {"stem": "s1", "kind": "coding", "piece": "do the piece", "done_means": "proof text"}
        brief = orch.brief_text(plan, b, [], None)
        template = (SRC / "RESULT-TEMPLATE.md").read_text(encoding="utf-8")
        for text in (brief, template):
            self.assertIn("unfenced output counts as prose", text)
            self.assertIn("fence any pasted command output and put literal words in backticks", text)
            self.assertNotIn("pasted command output and quoted lines are not prose", text)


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



class _FakeCache:
    """Minimal TickCache stand-in so write_summary's cache path is exercised."""

    def load_settings(self, path, loader):
        return loader(path)

    def read_json(self, path, default=None):
        return orch.read_json(path, default)

    def text(self, path):
        try:
            return Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""


class WriteSummaryVerdictTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.od = self.root / "orchestrator"
        (self.od / "plans").mkdir(parents=True)
        (self.od / "reviewer.json").write_text('{"enabled": false, "reviewers": []}', encoding="utf-8")

    def plan(self, wid, **fields):
        d = {"work_id": wid, "state": "done", "finished": 1, "count": 1, "goal": "g",
             "results": [], "failed_results": []}
        d.update(fields)
        (self.od / "plans" / f"{wid}.json").write_text(json.dumps(d), encoding="utf-8")

    def summary(self, cache=None):
        orch.write_summary(self.root, cache=cache)
        return (self.od / "RESULTS-FOR-HERMES.md").read_text(encoding="utf-8")

    def block_for(self, text, wid):
        start = text.index(f"## {wid}:")
        nxt = text.find("\n## ", start + 1)
        return text[start:nxt if nxt != -1 else None]

    def test_done_with_passing_review_shows_pass(self):
        self.plan("W-pass", reviewer={"status": "pass", "round": 1})
        block = self.block_for(self.summary(), "W-pass")
        self.assertIn("Verdict: PASS", block)

    def test_done_without_reviewer_shows_pass(self):
        self.plan("W-norev")
        self.assertIn("Verdict: PASS", self.block_for(self.summary(), "W-norev"))

    def test_done_with_pending_review_withholds_pass(self):
        self.plan("W-pend", reviewer={"status": "pending", "round": 1})
        self.assertNotIn("Verdict: PASS", self.block_for(self.summary(), "W-pend"))

    def test_done_with_exhausted_review_withholds_pass(self):
        self.plan("W-exh", reviewer={"status": "exhausted", "round": 1})
        self.assertNotIn("Verdict: PASS", self.block_for(self.summary(), "W-exh"))

    def test_already_done_shows_pass(self):
        self.plan("W-already", state="already-done")
        self.assertIn("Verdict: PASS", self.block_for(self.summary(), "W-already"))

    def test_blocked_shows_fail_with_note(self):
        self.plan("W-blk", state="blocked", note="review said no")
        self.assertIn("Verdict: FAIL: review said no", self.block_for(self.summary(), "W-blk"))

    def test_blocked_without_note_still_has_reason(self):
        self.plan("W-blk2", state="blocked")
        self.assertIn("Verdict: FAIL: blocked", self.block_for(self.summary(), "W-blk2"))

    def test_running_plan_has_no_verdict_line(self):
        self.plan("W-run", state="running")
        block = self.block_for(self.summary(), "W-run")
        self.assertNotIn("Verdict:", block)

    def test_summary_with_cache_path(self):
        self.plan("W-cache", reviewer={"status": "pass", "round": 1})
        self.assertIn("Verdict: PASS", self.block_for(self.summary(cache=_FakeCache()), "W-cache"))

    def test_done_with_failed_results_withholds_pass(self):
        self.plan("W-fr", failed_results=["a/result.md"])
        self.assertNotIn("Verdict: PASS", self.block_for(self.summary(), "W-fr"))

    def test_already_done_with_failed_results_withholds_pass(self):
        self.plan("W-afr", state="already-done", failed_results=["a/result.md"])
        self.assertNotIn("Verdict: PASS", self.block_for(self.summary(), "W-afr"))

    def test_non_dict_reviewer_withholds_pass(self):
        self.plan("W-str", reviewer="pending")
        self.assertNotIn("Verdict: PASS", self.block_for(self.summary(), "W-str"))

    def test_empty_dict_reviewer_withholds_pass(self):
        self.plan("W-empty", reviewer={})
        self.assertNotIn("Verdict: PASS", self.block_for(self.summary(), "W-empty"))

    def test_already_done_with_pending_reviewer_withholds_pass(self):
        self.plan("W-apend", state="already-done", reviewer={"status": "pending"})
        self.assertNotIn("Verdict: PASS", self.block_for(self.summary(), "W-apend"))

    def test_review_passed_statuses_match_real_gate(self):
        gate = sys.modules.get("review_gate")
        if gate is None or not hasattr(gate, "PASSED"):
            import reviewer_gate as gate
        self.assertEqual(set(orch.REVIEW_PASSED_STATUSES), set(gate.PASSED))

    def test_done_without_reviewer_with_reviews_enabled_withholds_pass(self):
        from unittest import mock
        self.plan("W-en")
        enabled = {"enabled": True, "reviewers": [{"name": "deepseek-1214", "provider": "custom:openkodo",
                                                    "model": "deepseek-v4.1-flash-1214", "cli": "hermes"}]}
        with mock.patch.object(orch, "review_settings", lambda od, cache=None: enabled):
            block = self.block_for(self.summary(), "W-en")
        self.assertNotIn("Verdict: PASS", block)

    def test_skipped_review_statuses_show_pass(self):
        for status, wid in (("skipped-off", "W-soff"), ("skipped-scope", "W-sscope")):
            self.plan(wid, reviewer={"status": status, "round": 0})
        text = self.summary()
        self.assertIn("Verdict: PASS", self.block_for(text, "W-soff"))
        self.assertIn("Verdict: PASS", self.block_for(text, "W-sscope"))

    def test_failed_state_shows_fail_with_reason(self):
        self.plan("W-fail", state="failed", note="manager gave up")
        block = self.block_for(self.summary(), "W-fail")
        self.assertIn("Verdict: FAIL: manager gave up", block)

    def test_every_bad_state_shows_fail_line(self):
        for bad in orch.BAD:
            wid = "W-bad-" + bad
            self.plan(wid, state=bad)
        text = self.summary()
        for bad in orch.BAD:
            self.assertIn("Verdict: FAIL:", self.block_for(text, "W-bad-" + bad), bad)

    def test_sticky_review_without_reviewer_state_withholds_pass(self):
        from unittest import mock
        self.plan("W-sticky")
        with mock.patch.object(orch.review_gate, "sticky", lambda plan: True):
            block = self.block_for(self.summary(), "W-sticky")
        self.assertNotIn("Verdict: PASS", block)


if __name__ == "__main__":
    unittest.main(verbosity=2)
