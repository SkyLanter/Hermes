"""Regression tests for check_result_content failure-intent parsing.

Run: python -m unittest discover -s tests -p "test_content_check.py" -v

Covers the false positives from zero-count failure wording in result.md files
(for example "FAILED 0", "failures=0", "0 failed") and heading forms of the
verdict line, plus a full report-to-Obsidian style result that must pass.
"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "orchestrator"
ORCH = Path(os.environ.get("ORCHESTRATOR_PY", str(SRC / "orchestrator.py")))


def load_orchestrator():
    if "orch_content_check_mod" in sys.modules:
        return sys.modules["orch_content_check_mod"]
    gate, runner = types.ModuleType("review_gate"), types.ModuleType("review_runner")
    gate.sticky = lambda plan: False
    gate.reason = lambda plan: ""
    gate.filter_reports = lambda plan, reports, cfg, name: reports
    gate.load_settings = lambda path: None
    old = {k: sys.modules.get(k) for k in ("review_gate", "review_runner")}
    old_path = list(sys.path)
    sys.modules["review_gate"], sys.modules["review_runner"] = gate, runner
    sys.path.insert(0, str(SRC))
    try:
        spec = importlib.util.spec_from_file_location("orch_content_check_mod", ORCH)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.path[:] = old_path
        for k, v in old.items():
            if v is None:
                sys.modules.pop(k, None)
            else:
                sys.modules[k] = v
    sys.modules["orch_content_check_mod"] = mod
    return mod


O = load_orchestrator()

BRIEF = '# job\nVERDICT LINE: include a standalone line "Verdict: PASS" in result.md\n'


def run_check(result_text, brief=BRIEF, device=""):
    with tempfile.TemporaryDirectory(prefix="content-check-") as td:
        d = Path(td)
        (d / "brief.md").write_text(brief, encoding="utf-8")
        (d / "result.md").write_text(result_text, encoding="utf-8")
        return O.check_result_content(d, device=device)


class _CheckCase(unittest.TestCase):
    def assertPasses(self, text):
        ok, why = run_check(text)
        self.assertTrue(ok, "expected pass, got: %s" % why)
        self.assertEqual(why, "ok")

    def assertFails(self, text, needle=None):
        ok, why = run_check(text)
        self.assertFalse(ok, "expected failure, got pass")
        if needle:
            self.assertIn(needle, why)


class ZeroCountsPass(_CheckCase):
    def test_failed_zero_inline_totals(self):
        self.assertPasses("Verdict: PASS\n\nTOTAL 39 PASSED 39 FAILED 0 ERRORS 0\n")

    def test_failed_zero_variants(self):
        self.assertPasses(
            "Verdict: PASS\n\n"
            "Ran 11 tests, OK, failures=0, errors=0\n"
            "Results: 0 failed, 0 errors\n"
            "FAILED: 0\n"
            "FAILED 0\n"
            "FAILED (failures=0, errors=0)\n"
            "no failures, zero failures\n"
        )

    def test_zero_before_failure_word(self):
        self.assertPasses("Verdict: PASS\n\n0 failures, 0 failed checks, 0 failing tests\n")

    def test_result_heading_with_failed_zero(self):
        self.assertPasses("Verdict: PASS\n\n## Result: FAILED 0, ERRORS 0\n\nAll good.\n")

    def test_plain_result_heading(self):
        self.assertPasses("Verdict: PASS\n\n## Result\n\nDone, every check passed.\n")

    def test_verdict_heading_formats(self):
        self.assertPasses("## Verdict: PASS\n\nAll tests passed.\n")
        self.assertPasses("**Verdict:** PASS\n\nAll tests passed.\n")
        self.assertPasses("**Verdict: PASS**\n\nAll tests passed.\n")

    def test_zero_counts_on_verdict_line(self):
        self.assertPasses("Verdict: PASS (FAILED 0, failures=0)\n")

    def test_failed_zero_separators_and_fractions(self):
        self.assertPasses(
            "Verdict: PASS\n\n"
            "FAILED - 0\n"
            "FAILED: 0\n"
            "FAILED=0\n"
            "0/4 failed\n"
            "0/4 checks failed\n"
            "0 of 4 tests failed\n"
        )

    def test_loop_table_failure_history_skipped(self):
        self.assertPasses(
            "Verdict: PASS\n\n## Loop table\n\n"
            "| 1 | run | 3 failed | fixed the tests | 6.0 |\n"
        )

    def test_earlier_failure_word_in_verification_section_skipped(self):
        self.assertPasses(
            "Verdict: PASS\n\n## Verification\n\nFAILED 0 on final run; earlier run 2 failed.\n"
        )


class RealFailuresStillCaught(_CheckCase):
    def test_real_failed_uppercase_line(self):
        self.assertFails(
            "Verdict: PASS\n\nFAILED tests/test_x.py::test_y - AssertionError\n",
            "reports a failed check",
        )

    def test_nonzero_failed_after_word(self):
        self.assertFails("Verdict: PASS\n\nFAILED 1\n")
        self.assertFails("Verdict: PASS\n\nFAILED 3 checks\n")

    def test_real_unittest_summary(self):
        self.assertFails("Verdict: PASS\n\nFAILED (failures=2, errors=1)\n")

    def test_counted_failures(self):
        self.assertFails("Verdict: PASS\n\ntest failed\n")
        self.assertFails("Verdict: PASS\n\nFAILED 2 tests\n")
        self.assertFails("Verdict: PASS\n\nFAILED: 2 failures\n")

    def test_heading_real_failure(self):
        self.assertFails("Verdict: PASS\n\n## Test failed\n\nNothing else.\n", "heading reports failure")

    def test_fail_fast_heading_is_not_a_failure(self):
        # The retry cause: a passing report whose heading names the fail-fast feature.
        self.assertPasses(
            "Verdict: PASS\n\n"
            "# result: o-4e8cd5d5f49a-p1s2, fail-fast needs-fix on dead dispatches\n\n"
            "Body line.\n"
        )
        self.assertPasses("Verdict: PASS\n\n## fail-safe fallback\n\nBody.\n")
        self.assertPasses("Verdict: PASS\n\ntest fail-fast passed; log in fail.py\n")

    def test_fail_fast_heading_does_not_hide_real_failure(self):
        self.assertFails("Verdict: PASS\n\n## fail-fast path failed\n\nBody.\n", "heading reports failure")
        self.assertFails("Verdict: PASS\n\ntest failed\n", "failed check")

    def test_failure_forms_outside_failure_words_pass(self):
        # Old word set (fail|failed) only: -ing/-ure/-s forms are not failure reports.
        self.assertPasses("Verdict: PASS\n\n## Failure handling\n\nBody.\n")
        self.assertPasses("Verdict: PASS\n\nStatus: retry on failure added\n")
        self.assertPasses("Verdict: PASS\n\nCheck failing is covered by a retry test.\n")
        self.assertPasses("Verdict: PASS\n\nQA: failure paths tested; all failures=0.\n")
        self.assertPasses("Verdict: PASS\n\ntest fails handled; log in fail.py and fail_fast.py\n")

    def test_old_word_set_rejects_still_reject(self):
        self.assertFails("Verdict: PASS\n\n## Test fail\n", "heading reports failure")
        self.assertFails("Verdict: PASS\n\nCheck failed on disk.\n", "failed check")
        self.assertFails("Verdict: PASS\n\nStatus: fail\n", "reports a failed check")
        self.assertFails("Verdict: PASS\n\nFAILED 2 tests\n")
        self.assertFails("Verdict: PASS\n\n## fail-fast path failed\n", "heading reports failure")
        self.assertPasses("Verdict: PASS\n\n## fail-fast path\n\nBody.\n")
        self.assertPasses("Verdict: PASS\n\nStatus: check fail.py and fail_fast.py\n")

    def test_verdict_fail_line(self):
        self.assertFails("Verdict: FAIL: broke the build\n", "Verdict: FAIL")

    def test_heading_verdict_fail(self):
        self.assertFails("## Verdict: FAIL: broke the build\n", "Verdict: FAIL")

    def test_summary_check_failed(self):
        self.assertFails("Verdict: PASS\n\nCheck failed on disk.\n", "failed check")

    def test_history_prose_still_passes(self):
        self.assertPasses(
            "Verdict: PASS\n\n"
            "- test-orig.txt (original code: 13 tests, failures=5, errors=8)\n"
            "Failed first attempt: access denied; retried elevated and passed.\n"
            "Step 5 says FAIL with a confirmed P0; none found.\n"
        )

    def test_zero_count_does_not_hide_real_failure(self):
        self.assertFails("Verdict: PASS\n\nFAILED 0 earlier; now FAILED tests/a.py::t\n")

    def test_missing_required_verdict_still_fails(self):
        ok, why = run_check("All good, 0 failures.\n")
        self.assertFalse(ok)
        self.assertIn("missing required 'Verdict: PASS'", why)


REPORT_TO_VAULT_RESULT = """Verdict: PASS

Ran on NUC3 (hostname NUC3). Status time 2026-12-26 14:20 PT.

## Result first

Added the orchestrator report-to-Obsidian sender. Blocked and finished job reports now append one
plain line to the vault note HERMES-ORCH-REPORT.md. Nothing is posted to chat: notify.json is not
read for these notices, no od/reports JSON payload is written, and tell_hermes.py is never called.

## What changed

- orchestrator.py: report_line, append_report_note, report_note_path, queue_report now appends to
  the note with dedupe in report-lines-seen.json.
- wake plugin scans the report note and surfaces new blocked and finished lines.
- The earlier run of this job was blocked by the content checker reading "FAILED 0" as a failure;
  that wording is fixed and 0 failed checks remain.

## Verify commands and real output

1. python -m unittest discover -s tests -p "test_orchestrator_report_vault.py" -v -> Ran 5 tests, OK
2. python -m unittest discover -s tests -p "test_content_check.py" -v -> Ran 22 tests, OK
3. Full suite -> Ran 68 tests, OK, failures=0, errors=0
4. TOTAL 68 PASSED 68 FAILED 0 ERRORS 0

## Numbers ledger

| Number | Source | Stated in |
|---|---|---|
| 5 tests, 0 failed | run 1 | Result first |
| 22 tests, 0 failed | run 2 | Result first |
| 68 tests, 0 failed | run 3 | Result first |

Loop table:
| Loop | What ran | Real result | Fix made | Score |
|---|---|---|---|---|
| 1 | first implementation; PT timezone test failed at first | 3 failed | fixed the wording | 7.0 |
| 2 | rerun | 0 failed | none | 9.0 |

Open problems:
None. No live file was changed. No merge was made.

Self-score: 9.5/10
Completed 5 loops
"""


class ReportToObsidianResultPasses(_CheckCase):
    def test_report_to_obsidian_result_text_passes(self):
        self.assertPasses(REPORT_TO_VAULT_RESULT)

    def test_report_to_obsidian_result_with_heading_verdict_passes(self):
        self.assertPasses("# Result: report to Obsidian\n\n" + REPORT_TO_VAULT_RESULT)

    def test_plain_loop_table_label_skips_history_failure_word(self):
        self.assertPasses(
            "Verdict: PASS\n\nRan 5 tests, OK.\n\nLoop table:\n"
            "| 1 | First implementation + new tests; PT timezone test failed (aware UTC printed 22:30) | 6.0 |\n"
            "| 2 | Fixed PT conversion; full suite failed because test stub leaked | 7.5 |\n\n"
            "Open problems:\nNone.\n"
        )

    def test_plain_label_outside_exempt_section_still_catches_failure(self):
        self.assertFails(
            "Verdict: PASS\n\nLoop table:\n| 1 | test failed at first | 6.0 |\n\n"
            "Check failed:\nThe suite is broken.\n",
            "reports a failed check",
        )


class QuotedFailureExamplesAndReverseZeroCounts(_CheckCase):
    """A passing report may quote literal failure examples in backticks; plain real failures still block."""

    def test_failed_zero_exact_and_zero_failed_exact_pass(self):
        self.assertPasses("Verdict: PASS\n\nFAILED 0\n")
        self.assertPasses("Verdict: PASS\n\n0 failed\n")

    def test_failed_zero_reverse_paren_counts_pass(self):
        self.assertPasses(
            "Verdict: PASS\n\nFAILED (0 failures)\nFAILED (0 failed, 0 skipped)\n"
        )

    def test_backticked_failure_examples_in_prose_pass(self):
        self.assertPasses(
            "Verdict: PASS\n\n"
            "- the gate passes `FAILED 0` and `0 failed`, and still blocks `FAILED tests/x.py::t` and `FAILED 1`.\n"
        )

    def test_plain_real_failure_still_blocks_even_after_zero_count_line(self):
        self.assertFails(
            "Verdict: PASS\n\nFAILED 0\nFAILED tests/x.py::t\n",
            "reports a failed check",
        )

    def test_backticked_label_result_blocks(self):
        # A real backticked test result after a label is not a quoted example.
        self.assertFails(
            "Verdict: PASS\n\nTests: `FAILED 3`\n",
            "reports a failed check",
        )

    def test_standalone_backticked_failure_blocks(self):
        self.assertFails(
            "Verdict: PASS\n\n`FAILED tests/x.py::t`\n",
            "reports a failed check",
        )

    def test_backticked_result_in_sentence_blocks(self):
        self.assertFails(
            "Verdict: PASS\n\nThe test output was `FAILED 3`.\n",
            "reports a failed check",
        )

    def test_backticked_heading_failure_blocks(self):
        self.assertFails(
            "Verdict: PASS\n\n## `FAILED 3`\n\nBody.\n",
            "heading reports failure",
        )

    def test_backticked_zero_count_result_still_passes(self):
        self.assertPasses("Verdict: PASS\n\nTests: `FAILED 0`\n")

    def test_quoted_examples_in_explanatory_prose_pass(self):
        self.assertPasses(
            "Verdict: PASS\n\n"
            "The gate exempts quoted examples such as `FAILED 3` and `FAILED tests/x.py::t`.\n"
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
