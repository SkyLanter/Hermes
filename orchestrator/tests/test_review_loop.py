"""Unit tests for orchestrator/review_loop.py (automatic PR review-fix loop).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_review_loop.py" -v

Both reviewers, the fixer and the merge step are mocked; no network or GitHub calls.
Covers: PASS first try, FAIL then PASS, second reviewer FAIL then PASS, and both PASS
merge, plus the fix-round cap, verdict parsing, the CLI parser and the report file.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
ORCH = HERE.parent
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import review_loop  # noqa: E402
from review_loop import (  # noqa: E402
    FAIL,
    PASS,
    FixOutcome,
    LoopResult,
    MergeOutcome,
    PredoneOutcome,
    ReviewLoop,
    ReviewOutcome,
    parse_verdict,
)

SHA1 = "1" * 40
SHA2 = "2" * 40
SHA3 = "3" * 40
SHA_MERGED = "9" * 40
DEEPSEEK = "deepseek-1214"
SONNET = "sonnet-5.6"


def gh_for_review(diff_text="diff\n"):
    """Fake gh: repo slug and PR base resolve, diff/compare calls return diff_text."""
    def fake_gh(repo_dir, gh_repo, args, timeout=90):
        if "nameWithOwner" in args:
            return "SkyLanter/Hermes\n"
        if "baseRefName" in args:
            return "main\n"
        return diff_text
    return fake_gh


def gh_merge_fake(base="main", state="OPEN", payload=""):
    """Fake gh for merge(): state and base queries answered, everything else returns payload."""
    def fake_gh(repo_dir, gh_repo, args, timeout=90):
        if "state" in args:
            return state + "\n"
        if "baseRefName" in args:
            return base + "\n"
        return payload
    return fake_gh


class Harness:
    """Scripted adapters that record every call in order."""

    def __init__(self, reviews, merge_result=SHA2, max_fix_rounds=3):
        # reviews: dict sha -> dict reviewer -> ReviewOutcome or str verdict
        self.reviews = reviews
        self.merge_result = merge_result
        self.max_fix_rounds = max_fix_rounds
        self.head = next(iter(reviews))
        self.events = []
        self.report_lines = []
        self.merges = []
        self.fixes = []
        self._next_sha = [SHA2, SHA3]
        self._sha_sources = [SHA2, SHA3]

    def resolve_head(self, pr):
        self.events.append(("resolve", pr))
        return self.head

    def run_predone(self, pr, sha, round_no):
        self.events.append(("predone", pr, sha, round_no))
        return review_loop.PredoneOutcome(True, "ready")

    def run_reviewer(self, reviewer, pr, sha, round_no):
        self.events.append(("review", reviewer, sha, round_no))
        spec = self.reviews.get(sha, {}).get(reviewer, PASS)
        if callable(spec):
            spec = spec(pr, sha, round_no)
        if spec == PASS:
            return "REVIEW: PASS"
        if spec == FAIL:
            return "REVIEW: FIX"
        return spec

    def apply_fix(self, reviewer, pr, sha, findings, fix_round):
        self.events.append(("fix", reviewer, sha, tuple(findings), fix_round))
        self.fixes.append({"reviewer": reviewer, "sha": sha, "findings": tuple(findings),
                           "round": fix_round})
        if self._sha_sources:
            self.head = self._sha_sources.pop(0)
        else:
            self.head = self.head[:-1] + ("a" if self.head[-1] != "a" else "b")
        return FixOutcome(sha=self.head, findings_fixed=len(findings))

    def merge(self, pr, sha):
        self.events.append(("merge", pr, sha))
        self.merges.append((pr, sha))
        return self.merge_result

    def write_report(self, line):
        self.report_lines.append(line)

    def loop(self, pr=12):
        return ReviewLoop(
            pr=pr,
            resolve_head=self.resolve_head,
            run_reviewer=self.run_reviewer,
            apply_fix=self.apply_fix,
            merge=self.merge,
            run_predone=self.run_predone,
            max_fix_rounds=self.max_fix_rounds,
            write_report=self.write_report,
        )


class PassFirstTry(unittest.TestCase):
    def test_pass_first_try_merges_with_two_rounds(self):
        h = Harness({
            SHA1: {DEEPSEEK: PASS, SONNET: PASS},
        }, merge_result=SHA_MERGED)
        res = h.loop(pr=12).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(res.rounds, 2)
        self.assertEqual(res.findings_fixed, 0)
        self.assertEqual(res.sha, SHA_MERGED)
        self.assertEqual(res.report_line,
                         "PR #12 merged: rounds=2 findings_fixed=0 sha=" + SHA_MERGED)
        reviews = [e for e in h.events if e[0] == "review"]
        self.assertEqual(reviews, [
            ("review", DEEPSEEK, SHA1, 1),
            ("review", SONNET, SHA1, 2),
        ])
        self.assertEqual(h.merges, [(12, SHA1)])
        self.assertEqual(h.fixes, [])
        self.assertEqual(h.report_lines, [res.report_line])


class HeadMoveBetweenReviewers(unittest.TestCase):
    def test_head_move_after_reviewer_one_pass_blocks(self):
        h = Harness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}}, merge_result=SHA_MERGED)
        inner = h.run_reviewer

        def moving_reviewer(reviewer, pr, sha, round_no):
            result = inner(reviewer, pr, sha, round_no)
            if reviewer == DEEPSEEK:
                h.head = SHA2  # head moves right after reviewer 1 passes
            return result

        h.run_reviewer = moving_reviewer
        res = h.loop(pr=12).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("head moved", res.report_line)
        self.assertEqual(h.merges, [])


class NoChangeFixBlocks(unittest.TestCase):
    def test_no_change_fix_blocks_instead_of_burning_rounds(self):
        h = Harness({SHA1: {DEEPSEEK: FAIL}}, max_fix_rounds=3)
        h.apply_fix = lambda reviewer, pr, sha, findings, fix_round: FixOutcome(sha=sha,
                                                                               findings_fixed=0)
        res = h.loop(pr=12).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("made no changes", res.report_line)
        self.assertEqual(h.merges, [])
        self.assertEqual(len([e for e in h.events if e[0] == "review"]), 1)


class FailThenPass(unittest.TestCase):
    def test_first_reviewer_fail_fix_then_pass(self):
        h = Harness({
            SHA1: {DEEPSEEK: ReviewOutcome(FAIL, ("bug one", "bug two"))},
            SHA2: {DEEPSEEK: "REVIEW: PASS", SONNET: "REVIEW: PASS"},
        }, merge_result=SHA2)
        res = h.loop(pr=13).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(res.rounds, 3)
        self.assertEqual(res.findings_fixed, 2)
        self.assertEqual(res.sha, SHA2)
        self.assertEqual(res.report_line,
                         "PR #13 merged: rounds=3 findings_fixed=2 sha=" + SHA2)
        self.assertEqual(len(h.fixes), 1)
        self.assertEqual(h.fixes[0]["reviewer"], DEEPSEEK)
        self.assertEqual(h.fixes[0]["sha"], SHA1)
        self.assertEqual(h.fixes[0]["findings"], ("bug one", "bug two"))
        reviews = [e for e in h.events if e[0] == "review"]
        self.assertEqual(reviews, [
            ("review", DEEPSEEK, SHA1, 1),
            ("review", DEEPSEEK, SHA2, 2),
            ("review", SONNET, SHA2, 3),
        ])
        self.assertEqual(h.merges, [(13, SHA2)])
        self.assertIn("fix round 1: deepseek-1214 fixed 2 findings on 111111111111, new head 222222222222",
                      res.history)


class SecondReviewerFailThenPass(unittest.TestCase):
    def test_sonnet_fail_fix_then_both_pass_on_new_sha(self):
        h = Harness({
            SHA1: {DEEPSEEK: PASS, SONNET: ReviewOutcome(FAIL, ("typo in message",))},
            SHA2: {DEEPSEEK: PASS, SONNET: PASS},
        }, merge_result=SHA2)
        res = h.loop(pr=14).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(res.rounds, 4)
        self.assertEqual(res.findings_fixed, 1)
        self.assertEqual(res.sha, SHA2)
        self.assertEqual(res.report_line,
                         "PR #14 merged: rounds=4 findings_fixed=1 sha=" + SHA2)
        reviews = [e for e in h.events if e[0] == "review"]
        self.assertEqual(reviews, [
            ("review", DEEPSEEK, SHA1, 1),
            ("review", SONNET, SHA1, 2),
            ("review", DEEPSEEK, SHA2, 3),
            ("review", SONNET, SHA2, 4),
        ])
        self.assertEqual(len(h.fixes), 1)
        self.assertEqual(h.fixes[0]["reviewer"], SONNET)
        self.assertEqual(h.fixes[0]["findings"], ("typo in message",))
        self.assertEqual(h.merges, [(14, SHA2)])
        # Both reviewers passed on the same final head SHA before merge.
        passed_sha = {e[2] for e in reviews[-2:]}
        self.assertEqual(passed_sha, {SHA2})


class BothPassMerge(unittest.TestCase):
    def test_merge_waits_for_both_pass_on_same_final_sha(self):
        h = Harness({
            SHA1: {DEEPSEEK: ReviewOutcome(FAIL, ("missing test",))},
            SHA2: {DEEPSEEK: PASS, SONNET: ReviewOutcome(FAIL, ("bad edge case",))},
            SHA3: {DEEPSEEK: PASS, SONNET: PASS},
        }, merge_result=SHA_MERGED)
        res = h.loop(pr=20).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(res.rounds, 5)
        self.assertEqual(res.findings_fixed, 2)
        self.assertEqual(res.sha, SHA_MERGED)
        self.assertEqual(res.report_line,
                         "PR #20 merged: rounds=5 findings_fixed=2 sha=" + SHA_MERGED)
        self.assertEqual(h.merges, [(20, SHA3)])
        # No merge is attempted before the final PASS on SHA3.
        merge_index = next(i for i, e in enumerate(h.events) if e[0] == "merge")
        before = h.events[:merge_index]
        self.assertEqual([e for e in before if e[0] == "review"][-2:], [
            ("review", DEEPSEEK, SHA3, 4),
            ("review", SONNET, SHA3, 5),
        ])
        self.assertEqual(len(h.fixes), 2)
        self.assertEqual(h.report_lines, [res.report_line])

    def test_merge_adapter_can_report_squash_commit_sha(self):
        h = Harness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}}, merge_result=MergeOutcome(True, SHA_MERGED))
        res = h.loop(pr=21).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(res.sha, SHA_MERGED)
        self.assertTrue(res.report_line.endswith("sha=" + SHA_MERGED))

    def test_merge_failure_blocks_honestly(self):
        h = Harness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}},
                    merge_result=MergeOutcome(False, None, "checks not green"))
        res = h.loop(pr=22).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("PR #22 blocked: merge failed", res.report_line)
        self.assertIn("checks not green", res.report_line)
        self.assertEqual(h.report_lines, [])

    def test_report_write_failure_still_returns_merged(self):
        h = Harness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}}, merge_result=SHA_MERGED)

        def boom(line):
            raise OSError("disk full")

        h.write_report = boom
        res = h.loop(pr=23).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(res.sha, SHA_MERGED)


class CapsAndErrors(unittest.TestCase):
    def test_max_fix_rounds_exhausted_never_merges(self):
        h = Harness({
            SHA1: {DEEPSEEK: ReviewOutcome(FAIL, ("still broken",))},
            SHA2: {DEEPSEEK: ReviewOutcome(FAIL, ("still broken",))},
        }, max_fix_rounds=1)
        res = h.loop(pr=30).run()
        self.assertEqual(res.status, "failed")
        self.assertEqual(len(h.fixes), 1)
        self.assertEqual(h.merges, [])
        self.assertIn("PR #30 blocked", res.report_line)
        self.assertIn("1 fix rounds", res.report_line)

    def test_missing_head_sha_blocks(self):
        h = Harness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}})
        h.head = ""
        res = h.loop(pr=31).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("could not resolve head SHA", res.report_line)
        self.assertEqual([e for e in h.events if e[0] == "review"], [])

    def test_reviewer_exception_blocks_without_raising(self):
        def boom(pr, sha, rnd):
            raise RuntimeError("model unavailable")

        h = Harness({SHA1: {DEEPSEEK: boom}})
        res = h.loop(pr=32).run()
        self.assertEqual(res.status, "failed")
        self.assertIn("reviewer deepseek-1214 failed", res.report_line)
        self.assertIn("model unavailable", res.report_line)

    def test_fixer_returning_no_sha_resolves_new_head(self):
        h = Harness({
            SHA1: {DEEPSEEK: ReviewOutcome(FAIL, ("one",))},
            SHA2: {DEEPSEEK: PASS, SONNET: PASS},
        }, merge_result=SHA2)
        original_fix = h.apply_fix

        def fix_without_sha(reviewer, pr, sha, findings, fix_round):
            original_fix(reviewer, pr, sha, findings, fix_round)
            return None  # force resolve_head fallback

        h.apply_fix = fix_without_sha
        res = h.loop(pr=33).run()
        self.assertEqual(res.status, "merged")
        self.assertEqual(res.sha, SHA2)
        self.assertEqual(res.rounds, 3)
        self.assertEqual(h.merges, [(33, SHA2)])
        self.assertIn(("review", DEEPSEEK, SHA2, 2), h.events)
        self.assertTrue(any(e[:3] == ("review", SONNET, SHA2) for e in h.events))
        self.assertGreaterEqual(
            [e for e in h.events if e[0] == "resolve"].count(("resolve", 33)), 2)

    def test_empty_reviewers_rejected(self):
        with self.assertRaises(ValueError):
            ReviewLoop(1, lambda p: SHA1, lambda *a: PASS, lambda *a: None, lambda *a: None,
                       run_predone=lambda *a: review_loop.PredoneOutcome(True, "ready"),
                       reviewers=())


class VerdictParsing(unittest.TestCase):
    def test_pass_on_last_line(self):
        out = parse_verdict("looks fine\nREVIEW: PASS\n")
        self.assertEqual(out.verdict, PASS)
        self.assertEqual(out.findings, ())

    def test_fix_keeps_numbered_findings(self):
        out = parse_verdict("1. crash on empty input\n2. missing test\nREVIEW: FIX")
        self.assertEqual(out.verdict, FAIL)
        self.assertEqual(out.findings, ("1. crash on empty input", "2. missing test"))

    def test_pass_word_inside_fix_is_never_pass(self):
        out = parse_verdict("1. it does not PASS the check\nREVIEW: FIX\n\n")
        self.assertEqual(out.verdict, FAIL)
        self.assertEqual(len(out.findings), 1)

    def test_missing_verdict_line_is_fail(self):
        out = parse_verdict("I think it is fine")
        self.assertEqual(out.verdict, FAIL)
        self.assertTrue(any("no REVIEW:" in f for f in out.findings))

    def test_numbered_findings_group_continuations_and_drop_intro(self):
        text = ("I reviewed the diff. Summary follows.\n"
                "\n"
                "1. First problem\n"
                "   line two of first problem\n"
                "   line three\n"
                "2. Second problem\n"
                "   more detail\n"
                "REVIEW: FIX\n")
        out = parse_verdict(text)
        self.assertEqual(out.verdict, FAIL)
        self.assertEqual(len(out.findings), 2)
        self.assertIn("First problem", out.findings[0])
        self.assertIn("line two of first problem", out.findings[0])
        self.assertIn("line three", out.findings[0])
        self.assertIn("Second problem", out.findings[1])
        self.assertIn("more detail", out.findings[1])
        self.assertNotIn("I reviewed the diff", " ".join(out.findings))

    def test_unnumbered_fix_findings_fallback_to_one_finding(self):
        out = parse_verdict("first line\nsecond line\nREVIEW: FIX")
        self.assertEqual(out.verdict, FAIL)
        self.assertEqual(len(out.findings), 1)
        self.assertIn("first line", out.findings[0])
        self.assertIn("second line", out.findings[0])

    def test_indented_numbered_subitems_do_not_count_as_findings(self):
        text = ("1. Main problem\n"
                "   1. sub point one\n"
                "   2. sub point two\n"
                "2. Next problem\n"
                "REVIEW: FIX")
        out = parse_verdict(text)
        self.assertEqual(out.verdict, FAIL)
        self.assertEqual(len(out.findings), 2)
        self.assertIn("sub point one", out.findings[0])
        self.assertIn("sub point two", out.findings[0])

    def test_empty_output_is_fail(self):
        out = parse_verdict("   \n")
        self.assertEqual(out.verdict, FAIL)
        self.assertTrue(out.findings)


class CliContract(unittest.TestCase):
    def test_parser_defaults(self):
        args = review_loop.build_parser().parse_args(["--pr", "12"])
        self.assertEqual(args.pr, 12)
        self.assertEqual(args.repo, ".")
        self.assertEqual(args.max_fix_rounds, 3)
        self.assertEqual(args.gh_repo, "")
        self.assertEqual(args.predone_cmd, "")
        self.assertIn("{prompt_file}", args.reviewer_cmd_1)
        self.assertIn("claude", args.reviewer_cmd_2)
        self.assertIn("--match-head-commit", args.merge_cmd)
        # reviewer 1 runs with tools disabled; reviewer 2 is pinned to the exact Opus 5.6 id
        self.assertIn('-t ""', args.reviewer_cmd_1)
        self.assertIn("-m deepseek-v4.1-flash-1214", args.reviewer_cmd_1)
        self.assertIn('--tools ""', args.reviewer_cmd_2)
        self.assertIn("--model claude-sonnet-5-6", args.reviewer_cmd_2)
        self.assertNotIn('--tools ""', args.reviewer_cmd_1.replace('-t ""', ""))
        self.assertNotIn('-t ""', args.fix_cmd)

    def test_main_runs_loop_prints_report_and_writes_file(self):
        class FakeLive:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            resolve_head = staticmethod(lambda pr: SHA1)
            run_reviewer = staticmethod(lambda *a: "REVIEW: PASS")
            run_predone = staticmethod(lambda *a: review_loop.PredoneOutcome(True, "ready"))
            apply_fix = staticmethod(lambda *a: FixOutcome(SHA1))
            merge = staticmethod(lambda pr, sha: MergeOutcome(True, SHA_MERGED))

        with tempfile.TemporaryDirectory() as tmp:
            report = str(Path(tmp) / "reports.jsonl")
            buf = io.StringIO()
            with mock.patch.object(review_loop, "LiveAdapters", FakeLive):
                with redirect_stdout(buf):
                    code = review_loop.main(["--pr", "12", "--repo", tmp,
                                             "--report-file", report])
            line = "PR #12 merged: rounds=2 findings_fixed=0 sha=" + SHA_MERGED
            self.assertEqual(code, 0)
            self.assertEqual(buf.getvalue().strip(), line)
            self.assertEqual(Path(report).read_text(encoding="utf-8"), line + "\n")

    def test_main_rejects_negative_rounds_and_bad_repo(self):
        with tempfile.TemporaryDirectory() as tmp:
            with redirect_stdout(io.StringIO()):
                self.assertEqual(review_loop.main(["--pr", "1", "--max-fix-rounds", "-1",
                                                   "--repo", tmp]), 1)
                self.assertEqual(review_loop.main(["--pr", "1", "--repo",
                                                   str(Path(tmp) / "missing")]), 1)

    def test_main_blocked_exit_code_two(self):
        class FakeLive:
            def __init__(self, **kwargs):
                pass

            resolve_head = staticmethod(lambda pr: None)
            run_reviewer = staticmethod(lambda *a: "REVIEW: PASS")
            run_predone = staticmethod(lambda *a: review_loop.PredoneOutcome(True, "ready"))
            apply_fix = staticmethod(lambda *a: None)
            merge = staticmethod(lambda *a: MergeOutcome(False, None, "no"))

        buf = io.StringIO()
        with mock.patch.object(review_loop, "LiveAdapters", FakeLive):
            with redirect_stdout(buf):
                code = review_loop.main(["--pr", "99", "--repo", "."])
        self.assertEqual(code, 2)
        self.assertIn("PR #99 blocked: could not resolve head SHA", buf.getvalue())

    def test_main_bad_arguments_exit_one(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(review_loop.main(["--pr", "not-a-number"]), 1)
            self.assertEqual(review_loop.main([]), 1)


class PredoneAdapterTests(unittest.TestCase):
    def test_as_predone_bool_str_mapping_none(self):
        out = review_loop._as_predone(True)
        self.assertTrue(out.ready)
        out = review_loop._as_predone(False)
        self.assertFalse(out.ready)
        self.assertIn("not ready", out.detail)
        for text in ("ready", "PASS", " ok ", "Done", "true"):
            out = review_loop._as_predone(text)
            self.assertTrue(out.ready, text)
        for text in ("not ready", "fix", ""):
            out = review_loop._as_predone(text)
            self.assertFalse(out.ready, text)
        out = review_loop._as_predone({"ready": True})
        self.assertTrue(out.ready)
        out = review_loop._as_predone({"ok": True, "detail": "report done"})
        self.assertTrue(out.ready)
        self.assertEqual(out.detail, "report done")
        out = review_loop._as_predone({"done": True})
        self.assertTrue(out.ready)
        out = review_loop._as_predone({"ready": False, "reason": "report missing"})
        self.assertFalse(out.ready)
        self.assertEqual(out.detail, "report missing")
        out = review_loop._as_predone({"detail": "no flag"})
        self.assertFalse(out.ready)
        self.assertEqual(out.detail, "no flag")
        out = review_loop._as_predone(None)
        self.assertFalse(out.ready)
        self.assertIn("no result", out.detail)
        out = review_loop._as_predone(PredoneOutcome(True, "x"))
        self.assertTrue(out.ready)
        out = review_loop._as_predone(object())
        self.assertFalse(out.ready)
        self.assertIn("unsupported", out.detail)

    def test_run_predone_default_without_command_fails_closed(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh") as gh:
            with mock.patch.object(review_loop, "_run") as run:
                out = adapters.run_predone(12, SHA1, 1)
        self.assertFalse(out.ready)
        self.assertIn("predone command is required", out.detail)
        gh.assert_not_called()
        run.assert_not_called()

    def test_default_predone_path_blocks_unready_report_before_reviewers(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        reviews = []
        merges = []

        def reviewer(*args):
            reviews.append(args)
            return "REVIEW: PASS"

        def merge(*args):
            merges.append(args)
            return MergeOutcome(True, SHA_MERGED)

        loop = ReviewLoop(
            pr=12,
            resolve_head=adapters.resolve_head,
            run_reviewer=reviewer,
            apply_fix=lambda *a: None,
            merge=merge,
            run_predone=adapters.run_predone,
        )
        res = loop.run()
        self.assertEqual(res.status, "failed")
        self.assertIn("predone step not ready", res.report_line)
        self.assertIn("predone command is required", res.report_line)
        self.assertEqual(reviews, [])
        self.assertEqual(merges, [])

    def test_run_predone_runs_command_with_prompt_file_and_cleans_up(self):
        captured = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            captured["argv"] = argv
            captured["stdin"] = stdin_text
            prompt_path = Path(argv[-1])
            captured["prompt"] = prompt_path.read_text(encoding="utf-8")
            captured["existed"] = prompt_path.exists()
            return SimpleNamespace(returncode=0, stdout="ready\n", stderr="")

        adapters = review_loop.LiveAdapters(
            ".", predone_cmd="predone_tool --pr {pr} --sha {sha} --round {round} {prompt_file}")
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh",
                               side_effect=gh_for_review("diff --git a/x b/x\n")):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                out = adapters.run_predone(12, SHA1, 2)
        self.assertTrue(out.ready)
        self.assertEqual(out.detail, "report ready")
        self.assertEqual(captured["argv"][:7],
                         ["predone_tool", "--pr", "12", "--sha", SHA1, "--round", "2"])
        self.assertIn("PREDONE STEP", captured["prompt"])
        self.assertIn("PR #12 head SHA " + SHA1, captured["prompt"])
        self.assertIn("diff --git a/x b/x", captured["prompt"])
        self.assertTrue(captured["existed"])
        self.assertIsNone(captured["stdin"])
        self.assertFalse(Path(captured["argv"][-1]).exists())

    def test_run_predone_without_prompt_placeholder_passes_prompt_on_stdin(self):
        captured = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            captured["argv"] = argv
            captured["stdin"] = stdin_text
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        adapters = review_loop.LiveAdapters(".", predone_cmd="predone_tool {sha}")
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                out = adapters.run_predone(12, SHA1, 1)
        self.assertTrue(out.ready)
        self.assertEqual(captured["argv"], ["predone_tool", SHA1])
        self.assertIn("PREDONE STEP", captured["stdin"])

    def test_run_predone_nonzero_exit_blocks(self):
        adapters = review_loop.LiveAdapters(".", predone_cmd="predone_tool {sha}")
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                    returncode=3, stdout="", stderr="report missing")):
                out = adapters.run_predone(12, SHA1, 1)
        self.assertFalse(out.ready)
        self.assertIn("exited 3", out.detail)
        self.assertIn("report missing", out.detail)

    def test_run_predone_head_move_during_blocks(self):
        adapters = review_loop.LiveAdapters(".", predone_cmd="predone_tool {sha}")
        state = {"n": 0}

        def resolve(pr):
            state["n"] += 1
            return SHA1 if state["n"] == 1 else SHA2

        adapters.resolve_head = resolve
        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                    returncode=0, stdout="", stderr="")):
                out = adapters.run_predone(12, SHA1, 1)
        self.assertFalse(out.ready)
        self.assertIn("head moved", out.detail)
        self.assertIn("during predone", out.detail)

    def test_run_predone_head_moved_before_blocks_without_running_command(self):
        adapters = review_loop.LiveAdapters(".", predone_cmd="predone_tool {sha}")
        adapters.resolve_head = lambda pr: SHA2
        with mock.patch.object(review_loop, "_run") as run:
            out = adapters.run_predone(12, SHA1, 1)
        self.assertFalse(out.ready)
        self.assertIn("head moved", out.detail)
        run.assert_not_called()

    def test_run_predone_unlinks_prompt_file_when_command_raises(self):
        adapters = review_loop.LiveAdapters(".", predone_cmd="predone_tool {prompt_file}")
        adapters.resolve_head = lambda pr: SHA1
        created = {}
        real_write = adapters._write_prompt

        def spy_write(text):
            path = real_write(text)
            created["path"] = path
            return path

        adapters._write_prompt = spy_write
        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run",
                                   side_effect=review_loop.LoopError("boom")):
                with self.assertRaises(review_loop.LoopError):
                    adapters.run_predone(12, SHA1, 1)
        self.assertIn("path", created)
        self.assertFalse(Path(created["path"]).exists())

    def test_review_loop_positional_max_fix_rounds_and_reviewers_still_work(self):
        h = Harness({SHA1: {DEEPSEEK: PASS, SONNET: PASS}})
        loop = ReviewLoop(12, h.resolve_head, h.run_reviewer, h.apply_fix, h.merge,
                          2, (DEEPSEEK, SONNET), run_predone=h.run_predone)
        self.assertEqual(loop.max_fix_rounds, 2)
        self.assertEqual(loop.reviewers, (DEEPSEEK, SONNET))


class LiveAdapterTests(unittest.TestCase):
    def test_fill_keeps_quoted_empty_and_spaces(self):
        argv = review_loop._fill(
            'claude -p --model opus --tools "" --prompt {prompt_file}',
            {"prompt_file": "C:/a b/p.md"})
        self.assertEqual(argv[-1], "C:/a b/p.md")
        self.assertIn("", argv)
        self.assertEqual(argv[0], "claude")

    def test_resolve_head_reads_gh_output(self):
        with mock.patch.object(review_loop, "_gh", return_value="abc123\n") as gh:
            adapters = review_loop.LiveAdapters(".")
            self.assertEqual(adapters.resolve_head(12), "abc123")
        self.assertEqual(gh.call_args[0][2][:2], ["pr", "view"])

    def test_run_reviewer_builds_prompt_and_parses_fix(self):
        captured = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
            if argv[:2] == ["git", "status"]:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            captured["argv"] = argv
            captured["stdin"] = stdin_text
            prompt_path = Path(argv[-1])
            captured["prompt"] = prompt_path.read_text(encoding="utf-8")
            captured["existed"] = prompt_path.exists()
            return SimpleNamespace(returncode=0,
                                   stdout="1. missing test\n2. crash\nREVIEW: FIX\n", stderr="")

        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review("diff --git a/x b/x\n")):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                out = adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertEqual(out.verdict, FAIL)
        self.assertEqual(out.findings, ("1. missing test", "2. crash"))
        self.assertIn("REVIEW: PASS or REVIEW: FIX", captured["prompt"])
        self.assertIn("diff --git a/x b/x", captured["prompt"])
        self.assertIn("PR #12 head SHA " + SHA1, captured["prompt"])
        self.assertTrue(captured["existed"])
        self.assertFalse(Path(captured["argv"][-1]).exists())
        self.assertIsNone(captured["stdin"])
        self.assertNotEqual(Path(captured["argv"][-1]).resolve().parent,
                            Path.cwd().resolve())

    def test_run_reviewer_nonzero_exit_blocks(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
            if argv[0] == "git":
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=3, stdout="", stderr="limiter")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("sonnet-5.6", 12, SHA1, 2)
        self.assertIn("exited 3", str(ctx.exception))

    def test_run_reviewer_tree_mutation_blocks(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        state = {"calls": 0}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                state["calls"] += 1
                head = SHA1 if state["calls"] == 1 else SHA2
                return SimpleNamespace(returncode=0, stdout=head + "\n", stderr="")
            if argv[:2] == ["git", "status"]:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="REVIEW: PASS\n", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("changed the checkout during review", str(ctx.exception))

    def test_run_reviewer_truncated_diff_blocks(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        big = "x" * (review_loop.DIFF_CAP + 1)
        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review(big)):
            with mock.patch.object(review_loop, "_run") as run:
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("review cap", str(ctx.exception))
        run.assert_not_called()

    def test_run_reviewer_without_verdict_line_blocks(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
            if argv[:2] == ["git", "status"]:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="looks fine to me\n", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("no REVIEW: PASS or REVIEW: FIX last line", str(ctx.exception))

    def test_run_reviewer_checkout_head_not_reviewed_sha_blocks(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA2 + "\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("not the reviewed SHA", str(ctx.exception))

    def test_run_reviewer_head_moved_while_fetching_diff_blocks(self):
        adapters = review_loop.LiveAdapters(".")
        state = {"n": 0}

        def resolve(pr):
            state["n"] += 1
            return SHA1 if state["n"] == 1 else SHA2

        adapters.resolve_head = resolve

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("while fetching the diff", str(ctx.exception))

    def test_prompt_fetches_diff_pinned_to_sha(self):
        calls = []
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1

        def spy_gh(repo_dir, gh_repo, args, timeout=90):
            calls.append(list(args))
            if "nameWithOwner" in args:
                return "SkyLanter/Hermes\n"
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            return "diff --git a/x b/x\n"

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
            if argv[:2] == ["git", "status"]:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            return SimpleNamespace(returncode=0, stdout="REVIEW: PASS\n", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=spy_gh):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                out = adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertEqual(out.verdict, PASS)
        compare = [c for c in calls if c and c[0] == "api"]
        self.assertEqual(len(compare), 1)
        self.assertIn("repos/SkyLanter/Hermes/compare/main...%s" % SHA1, compare[0])
        self.assertFalse(any(c[:2] == ["pr", "diff"] for c in calls))

    def test_merge_outcome_non_hex_is_rejected(self):
        out = review_loop._as_merge(MergeOutcome(True, "not-a-sha"), SHA1)
        self.assertFalse(out.merged)
        self.assertIsNone(out.sha)
        self.assertIn("40 hex", out.reason)
        out = review_loop._as_merge(MergeOutcome(True, SHA_MERGED), SHA1)
        self.assertTrue(out.merged)
        self.assertEqual(out.sha, SHA_MERGED)

    def test_apply_fix_restores_tracked_soul_md_and_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            remote = root / "remote.git"
            repo.mkdir()

            def git(cwd, *args):
                res = subprocess.run(["git", *args], cwd=str(cwd),
                                     capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)
                return res.stdout.strip()

            git(root, "init", "--bare", str(remote))
            git(repo, "init", "-b", "fixbranch")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
            (repo / "SOUL.md").write_text("original soul\n", encoding="utf-8")
            git(repo, "add", "SOUL.md")
            git(repo, "commit", "-m", "base")
            old_sha = git(repo, "rev-parse", "HEAD")
            git(repo, "remote", "add", "origin", str(remote))
            git(repo, "push", "-u", "origin", "fixbranch")
            fixer = root / "soul_fixer.py"
            fixer.write_text("open('SOUL.md', 'w').write('hacked\\n')\n", encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return old_sha + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("edit soul",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(repo, "status", "--porcelain"), "")
            self.assertTrue((repo / "SOUL.md").exists())
            self.assertEqual((repo / "SOUL.md").read_text(encoding="utf-8"), "original soul\n")
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)

    def test_gh_api_call_omits_repo_flag(self):
        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")) as run:
            review_loop._gh(".", "SkyLanter/Hermes", ["api", "repos/SkyLanter/Hermes/compare/main...x"])
            argv = run.call_args[0][0]
            self.assertEqual(argv[:2], ["gh", "api"])
            self.assertNotIn("--repo", argv)
            review_loop._gh(".", "SkyLanter/Hermes", ["pr", "view", "12"])
            argv = run.call_args[0][0]
            self.assertIn("--repo", argv)

    def test_gh_repo_view_passes_slug_positionally_not_as_repo_flag(self):
        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="SkyLanter/Hermes\n", stderr="")) as run:
            slug = review_loop._gh(".", "SkyLanter/Hermes",
                                   ["repo", "view", "SkyLanter/Hermes",
                                    "--json", "nameWithOwner", "-q", ".nameWithOwner"])
            argv = run.call_args[0][0]
            self.assertEqual(slug.strip(), "SkyLanter/Hermes")
            self.assertEqual(argv[:4], ["gh", "repo", "view", "SkyLanter/Hermes"])
            self.assertNotIn("--repo", argv)

    def test_run_reviewer_early_error_unlinks_prompt_file(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        created = {}
        real_write = adapters._write_prompt

        def spy_write(text):
            path = real_write(text)
            created["path"] = path
            return path

        adapters._write_prompt = spy_write

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA2 + "\n", stderr="")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("not the reviewed SHA", str(ctx.exception))
        self.assertIn("path", created)
        self.assertFalse(Path(created["path"]).exists())

    def test_custom_merge_cmd_with_gh_repo_appends_repo_flag(self):
        adapters = review_loop.LiveAdapters(
            ".", gh_repo="SkyLanter/Hermes", boss_ok_sha=SHA1,
            merge_cmd="gh pr merge {pr} --squash --match-head-commit {sha}")
        adapters.resolve_head = lambda pr: SHA1
        captured = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            captured["argv"] = argv
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            return "main\n" if "baseRefName" in args else payload

        with mock.patch.object(review_loop, "_run", side_effect=fake_run):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        argv = captured["argv"]
        self.assertIn("--repo", argv)
        self.assertEqual(argv[argv.index("--repo") + 1], "SkyLanter/Hermes")

    def test_wrapper_merge_cmd_with_sha_placeholder_is_accepted(self):
        adapters = review_loop.LiveAdapters(
            ".", boss_ok_sha=SHA1, merge_cmd="my_merge_tool {pr} {sha}")
        adapters.resolve_head = lambda pr: SHA1
        captured = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            captured["argv"] = argv
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            return "main\n" if "baseRefName" in args else payload

        with mock.patch.object(review_loop, "_run", side_effect=fake_run):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        self.assertEqual(captured["argv"], ["my_merge_tool", "12", SHA1])

    def test_preexisting_ignored_env_is_not_flagged_or_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            remote = root / "remote.git"
            repo.mkdir()

            def git(cwd, *args):
                res = subprocess.run(["git", *args], cwd=str(cwd),
                                     capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)
                return res.stdout.strip()

            git(root, "init", "--bare", str(remote))
            git(repo, "init", "-b", "fixbranch")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
            (repo / ".gitignore").write_text(".env\n", encoding="utf-8")
            (repo / "a.txt").write_text("one\n", encoding="utf-8")
            git(repo, "add", ".gitignore", "a.txt")
            git(repo, "commit", "-m", "base")
            old_sha = git(repo, "rev-parse", "HEAD")
            git(repo, "remote", "add", "origin", str(remote))
            git(repo, "push", "-u", "origin", "fixbranch")
            (repo / ".env").write_text("LOCAL=1\n", encoding="utf-8")
            fixer = root / "fixer.py"
            fixer.write_text("open('fixed.txt', 'w').write('ok\\n')\n", encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.apply_fix("deepseek-1214", 7, old_sha, ("add a file",), 1)
            self.assertNotEqual(out.sha, old_sha)
            self.assertTrue((repo / ".env").exists())
            self.assertEqual((repo / ".env").read_text(encoding="utf-8"), "LOCAL=1\n")
            self.assertEqual(git(repo, "show", out.sha + ":fixed.txt"), "ok")

    def test_custom_merge_cmd_equals_form_sha_pin_is_accepted(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1,
                                            merge_cmd="gh pr merge {pr} --match-head-commit={sha}")
        adapters.resolve_head = lambda pr: SHA1
        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            return "main\n" if "baseRefName" in args else payload

        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)

    def test_run_reviewer_moved_head_blocks(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA2
        with mock.patch.object(review_loop, "_run") as run:
            with self.assertRaises(review_loop.LoopError) as ctx:
                adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("head moved", str(ctx.exception))
        run.assert_not_called()

    def test_merge_reads_merged_commit_sha(self):
        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            return payload

        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        self.assertEqual(out.sha, SHA_MERGED)

    def test_merge_blocked_when_merged_head_differs(self):
        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA2})
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            return payload

        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("not the reviewed SHA", out.reason)

    def test_merge_blocked_when_head_moved(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA2
        with mock.patch.object(review_loop, "_run") as run:
            out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("head moved", out.reason)
        run.assert_not_called()

    def test_merge_blocked_when_base_is_master(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake(base="master")):
            with mock.patch.object(review_loop, "_run") as run:
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("master", out.reason)
        run.assert_not_called()

    def test_bare_true_merge_is_rejected(self):
        out = review_loop._as_merge(True, SHA1)
        self.assertFalse(out.merged)
        self.assertIsNone(out.sha)
        self.assertIn("no verified merged commit SHA", out.reason)

    def test_wrapper_merge_cmd_without_sha_pin_is_refused(self):
        for cmd in ("my_merge_tool {pr}", 'bash -c "gh pr merge {pr}"'):
            adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1, merge_cmd=cmd)
            adapters.resolve_head = lambda pr: SHA1
            with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake()):
                with mock.patch.object(review_loop, "_run") as run:
                    out = adapters.merge(12, SHA1)
            self.assertFalse(out.merged, cmd)
            self.assertIn("must pin the reviewed SHA", out.reason, cmd)
            run.assert_not_called()

    def test_full_path_gh_merge_cmd_is_recognized_and_pinned(self):
        adapters = review_loop.LiveAdapters(
            ".", boss_ok_sha=SHA1,
            merge_cmd="/usr/bin/gh pr merge {pr} --squash")
        adapters.resolve_head = lambda pr: SHA1
        captured = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            captured["argv"] = argv
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            return "main\n" if "baseRefName" in args else payload

        with mock.patch.object(review_loop, "_run", side_effect=fake_run):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        argv = captured["argv"]
        self.assertEqual(argv[0], "/usr/bin/gh")
        self.assertIn("--match-head-commit", argv)
        self.assertEqual(argv[argv.index("--match-head-commit") + 1], SHA1)

    def test_gh_merge_cmd_without_pin_gets_pinned(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1,
                                            merge_cmd="gh pr merge {pr} --squash")
        adapters.resolve_head = lambda pr: SHA1
        captured = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            captured["argv"] = argv
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            return "main\n" if "baseRefName" in args else payload

        with mock.patch.object(review_loop, "_run", side_effect=fake_run):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        self.assertIn("--match-head-commit", captured["argv"])
        self.assertEqual(captured["argv"][captured["argv"].index("--match-head-commit") + 1], SHA1)

    def test_gh_merge_cmd_with_wrong_pin_is_refused(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1,
                                            merge_cmd="gh pr merge {pr} --match-head-commit main")
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake()):
            with mock.patch.object(review_loop, "_run") as run:
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("pins", out.reason)
        run.assert_not_called()

    def test_single_reviewer_rejected(self):
        h = Harness({SHA1: {DEEPSEEK: PASS}})
        with self.assertRaises(ValueError):
            review_loop.ReviewLoop(pr=1, resolve_head=h.resolve_head,
                                   run_reviewer=h.run_reviewer, apply_fix=h.apply_fix,
                                   merge=h.merge, run_predone=h.run_predone,
                                   reviewers=(DEEPSEEK,))

    def test_boss_ok_prefix_shorter_than_full_sha_blocks(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1[:12])
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_run") as run:
            out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("full head SHA", out.reason)
        run.assert_not_called()

    def test_apply_fix_refuses_main_master_and_detached(self):
        for branch in ("main", "master", "HEAD", ""):
            adapters = review_loop.LiveAdapters(".")
            with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                    returncode=0, stdout=branch + "\n", stderr="")):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 12, SHA1, ("f",), 1)
            self.assertIn("refusing to push from branch", str(ctx.exception))

    def test_custom_merge_cmd_with_sha_flag_gets_match_head_commit(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1,
                                            merge_cmd="gh pr merge {pr} --squash --sha {sha}")
        adapters.resolve_head = lambda pr: SHA1
        captured = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            captured["argv"] = argv
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            return payload

        with mock.patch.object(review_loop, "_run", side_effect=fake_run):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        argv = captured["argv"]
        idx = argv.index("--match-head-commit")
        self.assertEqual(argv[idx + 1], SHA1)

    def test_gh_merge_cmd_duplicate_pin_is_refused(self):
        adapters = review_loop.LiveAdapters(
            ".", boss_ok_sha=SHA1,
            merge_cmd="gh pr merge {pr} --match-head-commit {sha} --match-head-commit deadbeef")
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake()):
            with mock.patch.object(review_loop, "_run") as run:
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("more than one", out.reason)
        run.assert_not_called()

    def test_merge_blocked_when_pr_not_open(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake(state="CLOSED")):
            with mock.patch.object(review_loop, "_run") as run:
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("not OPEN", out.reason)
        run.assert_not_called()

    def test_merge_nonzero_exit_but_merged_reads_back_success(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})
        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=1, stdout="", stderr="network blip")):
            with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake(payload=payload)):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        self.assertEqual(out.sha, SHA_MERGED)

    def test_merge_timeout_but_merged_reads_back_success(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            raise review_loop.LoopError("command timed out after 300s: gh")

        with mock.patch.object(review_loop, "_run", side_effect=fake_run):
            with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake(payload=payload)):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        self.assertEqual(out.sha, SHA_MERGED)

    def test_merge_readback_retries_then_succeeds(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})
        state = {"readbacks": 0}

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            state["readbacks"] += 1
            if state["readbacks"] == 1:
                raise review_loop.LoopError("gh pr view failed (1): transient")
            return payload

        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        self.assertEqual(state["readbacks"], 2)

    def test_merge_readback_unavailable_reports_outcome_unknown(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            raise review_loop.LoopError("gh pr view failed (1): down")

        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=1, stdout="", stderr="blip")), \
                mock.patch.object(review_loop.time, "sleep"):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("merge outcome unknown", out.reason)

    def test_merge_readback_retries_until_merge_commit_present(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        payload_wait = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                                   "mergeCommit": None, "headRefOid": SHA1})
        payload_done = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                                   "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})
        state = {"readbacks": 0}

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            state["readbacks"] += 1
            return payload_wait if state["readbacks"] == 1 else payload_done

        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")), \
                mock.patch.object(review_loop.time, "sleep"):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        self.assertEqual(state["readbacks"], 2)

    def test_run_timeout_kills_child_process_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            marker = root / "late.txt"
            child = root / "child.py"
            child.write_text(
                "import time\n"
                "time.sleep(3)\n"
                "open(%r, 'w').write('late')\n" % str(marker), encoding="utf-8")
            parent = root / "parent.py"
            parent.write_text(
                "import subprocess, sys, time\n"
                "subprocess.Popen([sys.executable, %r])\n"
                "time.sleep(30)\n" % str(child), encoding="utf-8")
            start = time.time()
            with self.assertRaises(review_loop.LoopError) as ctx:
                review_loop._run([sys.executable, str(parent)], str(root), timeout=1)
            elapsed = time.time() - start
            self.assertIn("timed out", str(ctx.exception))
            self.assertLess(elapsed, 15)
            time.sleep(4)
            self.assertFalse(marker.exists())

    def test_merge_readback_requests_state_field(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        calls = []
        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            calls.append(list(args))
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            return payload

        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.merge(12, SHA1)
        self.assertTrue(out.merged)
        readbacks = [c for c in calls if "mergedAt,mergeCommit,headRefOid" in " ".join(c)]
        self.assertEqual(len(readbacks), 1)
        self.assertIn("state", " ".join(readbacks[0]))

    def test_merge_blocked_when_readback_has_no_state(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        payload = json.dumps({"mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": SHA_MERGED}, "headRefOid": SHA1})
        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")):
            with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake(payload=payload)):
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("not MERGED", out.reason)

    def test_merge_blocked_when_base_is_empty(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake(base="")):
            with mock.patch.object(review_loop, "_run") as run:
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("not main", out.reason)
        run.assert_not_called()

    def test_merge_blocked_when_base_is_not_main(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake(base="develop")):
            with mock.patch.object(review_loop, "_run") as run:
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("not main", out.reason)
        run.assert_not_called()

    def test_protected_path_guard_covers_env_variants_and_soul_suffixes(self):
        for path in ("SOUL.md", "soul.md", ".env", ".env.local", ".env.production",
                     "config/.env.test", "secrets.env", "SOUL.md.bak", "SOUL.md.old"):
            self.assertTrue(review_loop._is_protected(path), path)
        for path in ("orchestrator/review_loop.py", "README.md", "docs/env.md"):
            self.assertFalse(review_loop._is_protected(path), path)
        hits = review_loop.protected_paths(["?? .env.local", "?? SOUL.md.bak", " M x.py"])
        self.assertEqual(sorted(hits), [".env.local", "SOUL.md.bak"])
        ignored = review_loop.protected_paths(["!! .env.local", "!! node_modules/"])
        self.assertEqual(ignored, [".env.local"])
        renames = review_loop.protected_paths(["R  SOUL.md -> notes.txt", "R  .env -> a.env.bak",
                                               "R  src/a.py -> src/b.py"])
        self.assertEqual(renames, ["SOUL.md", ".env"])

    def test_as_review_bool_true_is_rejected(self):
        with self.assertRaises(TypeError):
            review_loop._as_review(True)
        with self.assertRaises(TypeError):
            review_loop._as_review(False)

    def test_merge_failure_returns_reason(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        with mock.patch.object(review_loop, "_gh", side_effect=gh_merge_fake()):
            with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                    returncode=1, stdout="", stderr="checks are red")):
                out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("checks are red", out.reason)

    def test_merge_blocked_without_boss_ok_sha(self):
        with mock.patch.object(review_loop, "_run") as run:
            out = review_loop.LiveAdapters(".").merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("Boss OK", out.reason)
        run.assert_not_called()

    def test_merge_blocked_when_boss_ok_sha_is_a_different_sha(self):
        with mock.patch.object(review_loop, "_run") as run:
            out = review_loop.LiveAdapters(".", boss_ok_sha=SHA2).merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("Boss OK", out.reason)
        run.assert_not_called()

    def test_merge_mapping_without_explicit_merged_key_blocks(self):
        out = review_loop._as_merge({"error": "rate limited"}, SHA1)
        self.assertFalse(out.merged)
        self.assertIsNone(out.sha)
        self.assertIn("rate limited", out.reason)
        out = review_loop._as_merge({"message": "HTTP 500"}, SHA1)
        self.assertFalse(out.merged)
        self.assertIn("HTTP 500", out.reason)
        out = review_loop._as_merge({"merged": True, "sha": SHA_MERGED}, SHA1)
        self.assertTrue(out.merged)
        self.assertEqual(out.sha, SHA_MERGED)
        out = review_loop._as_merge({"merged": True}, SHA1)
        self.assertFalse(out.merged)
        self.assertIsNone(out.sha)

    def test_apply_fix_commits_pushes_and_returns_new_head(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            remote = root / "remote.git"
            repo.mkdir()

            def git(cwd, *args):
                res = subprocess.run(["git", *args], cwd=str(cwd),
                                     capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)
                return res.stdout.strip()

            git(root, "init", "--bare", str(remote))
            git(repo, "init", "-b", "fixbranch")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
            (repo / "a.txt").write_text("one\n", encoding="utf-8")
            git(repo, "add", "a.txt")
            git(repo, "commit", "-m", "base")
            old_sha = git(repo, "rev-parse", "HEAD")
            git(repo, "remote", "add", "origin", str(remote))
            git(repo, "push", "-u", "origin", "fixbranch")
            fixer = root / "fixer.py"
            fixer.write_text("open('fixed.txt', 'w').write('fixed\\n')\n", encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))
            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out = adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug one",), 1)
            self.assertIsNotNone(out.sha)
            self.assertNotEqual(out.sha, old_sha)
            self.assertEqual(out.sha, git(repo, "rev-parse", "HEAD"))
            self.assertEqual(out.findings_fixed, 1)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), out.sha)
            self.assertEqual(git(repo, "show", out.sha + ":fixed.txt"), "fixed")

            noop = root / "noop.py"
            noop.write_text("pass\n", encoding="utf-8")
            noop_template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(noop).replace("\\", "/"))
            adapters2 = review_loop.LiveAdapters(str(repo), fix_cmd=noop_template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                out2 = adapters2.apply_fix("deepseek-1214", 7, out.sha, ("bug two",), 2)
            self.assertEqual(out2.sha, out.sha)
            self.assertEqual(out2.findings_fixed, 0)

            adapters3 = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=lambda *a, **k: "not-fixbranch\n"):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters3.apply_fix("deepseek-1214", 7, out.sha, ("bug three",), 3)
            self.assertIn("not PR #7 head branch", str(ctx.exception))

            adapters4 = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters4.apply_fix("deepseek-1214", 7, SHA1, ("bug four",), 4)
            self.assertIn("not the reviewed SHA", str(ctx.exception))

            (repo / "dirty.txt").write_text("x\n", encoding="utf-8")
            adapters5 = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters5.apply_fix("deepseek-1214", 7, out.sha, ("bug five",), 5)
            self.assertIn("not clean before fix", str(ctx.exception))
            (repo / "dirty.txt").unlink()

            soul_fixer = root / "soul_fixer.py"
            soul_fixer.write_text("open('SOUL.md', 'w').write('changed')\n", encoding="utf-8")
            soul_template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(soul_fixer).replace("\\", "/"))
            adapters6 = review_loop.LiveAdapters(str(repo), fix_cmd=soul_template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters6.apply_fix("deepseek-1214", 7, out.sha, ("bug six",), 6)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), out.sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), out.sha)
            self.assertEqual(git(repo, "rev-parse", "HEAD"), out.sha)

            committer = root / "committer.py"
            committer.write_text(
                "import subprocess\n"
                "open('SOUL.md', 'w').write('changed')\n"
                "subprocess.run(['git', 'add', 'SOUL.md'], check=True)\n"
                "subprocess.run(['git', 'commit', '-m', 'bad'], check=True)\n",
                encoding="utf-8")
            commit_template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(committer).replace("\\", "/"))
            adapters7 = review_loop.LiveAdapters(str(repo), fix_cmd=commit_template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters7.apply_fix("deepseek-1214", 7, out.sha, ("bug seven",), 7)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), out.sha)

            git(repo, "reset", "--hard", out.sha)
            for name in (".env.local", "SOUL.md.bak"):
                leak_fixer = root / ("leak_%s.py" % name.replace(".", "_"))
                leak_fixer.write_text("open(%r, 'w').write('secret\\n')\n" % name,
                                      encoding="utf-8")
                leak_template = '"%s" "%s"' % (
                    sys.executable.replace("\\", "/"), str(leak_fixer).replace("\\", "/"))
                adapters8 = review_loop.LiveAdapters(str(repo), fix_cmd=leak_template)
                with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                    with self.assertRaises(review_loop.LoopError) as ctx:
                        adapters8.apply_fix("deepseek-1214", 7, out.sha, ("leak",), 8)
                self.assertIn("protected path", str(ctx.exception))
                self.assertEqual(git(repo, "rev-parse", "HEAD"), out.sha)
                self.assertEqual(git(remote, "rev-parse", "fixbranch"), out.sha)
                self.assertNotIn(name, git(repo, "ls-tree", "-r", "--name-only", "HEAD"))
                self.assertFalse((repo / name).exists())


class PushSafetyTests(unittest.TestCase):
    """Pre-push fetch and push must not be fooled by stale refs or a concurrent rewind."""

    def _git(self, cwd, *args):
        res = subprocess.run(["git", *args], cwd=str(cwd),
                             capture_output=True, text=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        return res.stdout.strip()

    def _setup(self, tmp):
        root = Path(tmp)
        repo = root / "repo"
        remote = root / "remote.git"
        repo.mkdir()
        self._git(root, "init", "--bare", str(remote))
        self._git(repo, "init", "-b", "fixbranch")
        self._git(repo, "config", "user.email", "test@example.com")
        self._git(repo, "config", "user.name", "Test")
        (repo / "a.txt").write_text("one\n", encoding="utf-8")
        self._git(repo, "add", "a.txt")
        self._git(repo, "commit", "-m", "base")
        self._git(repo, "remote", "add", "origin", str(remote))
        self._git(repo, "push", "-u", "origin", "fixbranch")
        return root, repo, remote

    def _fake_gh(self, repo):
        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "headRefName" in args:
                return "fixbranch\n"
            if "headRefOid" in args:
                return self._git(repo, "rev-parse", "HEAD") + "\n"
            return "diff --git a/a b/a\n"
        return fake_gh

    def _fixer_template(self, root):
        fixer = root / "fixer.py"
        fixer.write_text("open('fixed.txt', 'w').write('fixed\\n')\n", encoding="utf-8")
        return '"%s" "%s"' % (
            sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

    def test_stale_tracking_ref_with_restrictive_fetch_refspec_is_refreshed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote = self._setup(tmp)
            base = self._git(repo, "rev-parse", "HEAD")
            (repo / "SOUL.md").write_text("locked\n", encoding="utf-8")
            self._git(repo, "add", "SOUL.md")
            self._git(repo, "commit", "-m", "protected")
            reviewed = self._git(repo, "rev-parse", "HEAD")
            self._git(repo, "push", "origin", "fixbranch")
            # Rewind the remote to base so the next push would republish the protected
            # commit, then leave the tracking ref stale at the protected commit and
            # configure a fetch refspec that excludes fixbranch.
            self._git(repo, "push", "--force", "origin", "%s:refs/heads/fixbranch" % base)
            self._git(repo, "update-ref", "refs/remotes/origin/fixbranch", reviewed)
            self._git(repo, "config", "remote.origin.fetch",
                      "+refs/heads/other:refs/remotes/origin/other")
            adapters = review_loop.LiveAdapters(str(repo),
                                                fix_cmd=self._fixer_template(root))
            with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh(repo)):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, reviewed, ("bug",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(self._git(remote, "rev-parse", "fixbranch"), base)
            self.assertEqual(
                self._git(repo, "rev-parse", "refs/remotes/origin/fixbranch"), base)

    def test_concurrent_remote_rewind_prevents_push(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote = self._setup(tmp)
            base = self._git(repo, "rev-parse", "HEAD")
            (repo / "b.txt").write_text("two\n", encoding="utf-8")
            self._git(repo, "add", "b.txt")
            self._git(repo, "commit", "-m", "second")
            reviewed = self._git(repo, "rev-parse", "HEAD")
            self._git(repo, "push", "origin", "fixbranch")
            real_run = review_loop._run

            def rewinding_run(argv, cwd, timeout=1500, stdin_text=None):
                if list(argv)[:2] == ["git", "push"]:
                    # Concurrent remote rewind after the scan, before the push lands.
                    self._git(repo, "push", "--force", "origin",
                              "%s:refs/heads/fixbranch" % base)
                return real_run(argv, cwd, timeout=timeout, stdin_text=stdin_text)

            adapters = review_loop.LiveAdapters(str(repo),
                                                fix_cmd=self._fixer_template(root))
            with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh(repo)), \
                    mock.patch.object(review_loop, "_run", side_effect=rewinding_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, reviewed, ("bug",), 1)
            self.assertIn("git push failed", str(ctx.exception))
            self.assertEqual(self._git(remote, "rev-parse", "fixbranch"), base)


class FixerGuardAndState(unittest.TestCase):
    def _repo(self, tmp, gitignore=None):
        root = Path(tmp)
        repo = root / "repo"
        remote = root / "remote.git"
        repo.mkdir()

        def git(cwd, *args):
            res = subprocess.run(["git", *args], cwd=str(cwd),
                                 capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stderr)
            return res.stdout.strip()

        git(root, "init", "--bare", str(remote))
        git(repo, "init", "-b", "fixbranch")
        git(repo, "config", "user.email", "test@example.com")
        git(repo, "config", "user.name", "Test")
        (repo / "a.txt").write_text("one\n", encoding="utf-8")
        files = ["a.txt"]
        if gitignore is not None:
            (repo / ".gitignore").write_text(gitignore, encoding="utf-8")
            files.append(".gitignore")
        git(repo, "add", *files)
        git(repo, "commit", "-m", "base")
        old_sha = git(repo, "rev-parse", "HEAD")
        git(repo, "remote", "add", "origin", str(remote))
        git(repo, "push", "-u", "origin", "fixbranch")
        return root, repo, remote, git, old_sha

    def test_fixer_creating_new_directory_with_protected_file_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp)
            fixer = root / "newdir_fixer.py"
            fixer.write_text(
                "import os\n"
                "os.makedirs('newdir', exist_ok=True)\n"
                "open('newdir/.env', 'w').write('secret\\n')\n"
                "open('newdir/SOUL.md', 'w').write('hacked\\n')\n",
                encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("leak",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)
            self.assertNotIn("newdir/.env",
                             git(repo, "ls-tree", "-r", "--name-only", "HEAD"))
            self.assertFalse((repo / "newdir" / ".env").exists())
            self.assertFalse((repo / "newdir" / "SOUL.md").exists())

    def test_fixer_exit_nonzero_after_soul_md_edit_still_restores_and_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, _ = self._repo(tmp)
            (repo / "SOUL.md").write_text("original soul\n", encoding="utf-8")
            git(repo, "add", "SOUL.md")
            git(repo, "commit", "-m", "soul")
            old_sha = git(repo, "rev-parse", "HEAD")
            git(repo, "push", "origin", "fixbranch")
            fixer = root / "fail_fixer.py"
            fixer.write_text(
                "import sys\n"
                "open('SOUL.md', 'w').write('hacked\\n')\n"
                "sys.exit(1)\n",
                encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertIn("exited 1", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)
            self.assertEqual((repo / "SOUL.md").read_text(encoding="utf-8"),
                             "original soul\n")

    def test_fixer_modifying_preexisting_ignored_env_is_blocked_and_restored(self):
        for action, body in (("modify", "open('.env', 'w').write('CHANGED=1\\n')\n"),
                             ("delete", "import os\nos.remove('.env')\n")):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as tmp:
                root, repo, remote, git, old_sha = self._repo(tmp, gitignore=".env\n")
                (repo / ".env").write_text("LOCAL=1\n", encoding="utf-8")
                fixer = root / "env_fixer.py"
                fixer.write_text(body, encoding="utf-8")
                template = '"%s" "%s"' % (
                    sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

                def fake_gh(repo_dir, gh_repo, args, timeout=90):
                    if "headRefName" in args:
                        return "fixbranch\n"
                    if "headRefOid" in args:
                        return git(repo, "rev-parse", "HEAD") + "\n"
                    return "diff --git a/a b/a\n"

                adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
                with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                    with self.assertRaises(review_loop.LoopError) as ctx:
                        adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
                self.assertIn("preexisting protected file", str(ctx.exception))
                self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
                self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)
                self.assertEqual((repo / ".env").read_text(encoding="utf-8"), "LOCAL=1\n")

    def test_fixer_commit_then_delete_of_protected_file_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp)
            fixer = root / "commit_then_delete.py"
            fixer.write_text(
                "import os, subprocess\n"
                "open('SOUL.md', 'w').write('secret in history\\n')\n"
                "subprocess.run(['git', 'add', 'SOUL.md'], check=True)\n"
                "subprocess.run(['git', 'commit', '-m', 'add soul'], check=True)\n"
                "os.remove('SOUL.md')\n"
                "subprocess.run(['git', 'add', '-A'], check=True)\n"
                "subprocess.run(['git', 'commit', '-m', 'drop soul'], check=True)\n",
                encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("leak",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)

    def _fake_gh_factory(self, git, repo):
        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "headRefName" in args:
                return "fixbranch\n"
            if "headRefOid" in args:
                return git(repo, "rev-parse", "HEAD") + "\n"
            return "diff --git a/a b/a\n"
        return fake_gh

    def test_gitignore_edit_exposing_preexisting_env_keeps_env_restored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp, gitignore=".env\n")
            (repo / ".env").write_text("LOCAL=1\n", encoding="utf-8")
            fixer = root / "drop_ignore.py"
            fixer.write_text("open('.gitignore', 'w').write('')\n", encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))
            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh_factory(git, repo)):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)
            self.assertTrue((repo / ".env").exists())
            self.assertEqual((repo / ".env").read_text(encoding="utf-8"), "LOCAL=1\n")

    def test_fixer_force_adds_and_commits_preexisting_env_keeps_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp, gitignore=".env\n")
            (repo / ".env").write_text("LOCAL=1\n", encoding="utf-8")
            fixer = root / "force_add.py"
            fixer.write_text(
                "import subprocess\n"
                "subprocess.run(['git', 'add', '-f', '.env'], check=True)\n"
                "subprocess.run(['git', 'commit', '-m', 'force env'], check=True)\n",
                encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))
            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh_factory(git, repo)):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("leak",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)
            self.assertEqual((repo / ".env").read_text(encoding="utf-8"), "LOCAL=1\n")

    def test_fixer_changes_env_and_soul_both_handled_and_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, _ = self._repo(tmp, gitignore=".env\n")
            (repo / "SOUL.md").write_text("original soul\n", encoding="utf-8")
            (repo / ".env").write_text("LOCAL=1\n", encoding="utf-8")
            git(repo, "add", "SOUL.md")
            git(repo, "commit", "-m", "soul")
            old_sha = git(repo, "rev-parse", "HEAD")
            git(repo, "push", "origin", "fixbranch")
            fixer = root / "both.py"
            fixer.write_text(
                "open('SOUL.md', 'w').write('hacked\\n')\n"
                "open('.env', 'w').write('CHANGED=1\\n')\n",
                encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))
            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh_factory(git, repo)):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            msg = str(ctx.exception)
            self.assertIn("protected path", msg)
            self.assertIn("SOUL.md", msg)
            self.assertIn(".env", msg)
            self.assertIn("preexisting protected file", msg)
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)
            self.assertEqual((repo / "SOUL.md").read_text(encoding="utf-8"), "original soul\n")
            self.assertEqual((repo / ".env").read_text(encoding="utf-8"), "LOCAL=1\n")

    def test_protected_file_under_ignored_directory_is_seen(self):
        for action, body in (("create", "import os\nos.makedirs('secretdir', exist_ok=True)\nopen('secretdir/.env', 'w').write('secret\\n')\n"),
                             ("modify", "open('secretdir/.env', 'w').write('CHANGED=1\\n')\n")):
            with self.subTest(action=action), tempfile.TemporaryDirectory() as tmp:
                root, repo, remote, git, old_sha = self._repo(tmp, gitignore="secretdir/\n")
                if action == "modify":
                    (repo / "secretdir").mkdir()
                    (repo / "secretdir" / ".env").write_text("LOCAL=1\n", encoding="utf-8")
                fixer = root / "ignored_dir_fixer.py"
                fixer.write_text(body, encoding="utf-8")
                template = '"%s" "%s"' % (
                    sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))
                adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
                with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh_factory(git, repo)):
                    with self.assertRaises(review_loop.LoopError) as ctx:
                        adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
                if action == "create":
                    self.assertIn("protected path", str(ctx.exception))
                    self.assertFalse((repo / "secretdir" / ".env").exists())
                else:
                    self.assertIn("preexisting protected file", str(ctx.exception))
                    self.assertEqual((repo / "secretdir" / ".env").read_text(encoding="utf-8"),
                                     "LOCAL=1\n")
                self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
                self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)

    def test_fixer_commits_protected_file_under_non_ascii_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp)
            fixer = root / "unicode_commit.py"
            fixer.write_text(
                "import os, subprocess\n"
                "os.makedirs('d\\u00e9', exist_ok=True)\n"
                "open('d\\u00e9/.env', 'w').write('secret\\n')\n"
                "subprocess.run(['git', 'add', '-A'], check=True)\n"
                "subprocess.run(['git', 'commit', '-m', 'leak'], check=True)\n",
                encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))
            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh_factory(git, repo)):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("leak",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)

    def test_fixer_switching_to_master_blocks_without_moving_refs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp)
            git(repo, "branch", "master")
            fixer = root / "switch_plain.py"
            fixer.write_text(
                "import subprocess\n"
                "subprocess.run(['git', 'checkout', 'master'], check=True)\n"
                "open('plain.txt', 'w').write('x\\n')\n",
                encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))
            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh_factory(git, repo)):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            self.assertIn("branch changed", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "master"), old_sha)
            self.assertEqual(git(repo, "rev-parse", "fixbranch"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)

    def test_fixer_switching_to_master_and_editing_soul_restores_without_moving_refs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, _ = self._repo(tmp)
            (repo / "SOUL.md").write_text("original soul\n", encoding="utf-8")
            git(repo, "add", "SOUL.md")
            git(repo, "commit", "-m", "soul")
            old_sha = git(repo, "rev-parse", "HEAD")
            git(repo, "push", "origin", "fixbranch")
            git(repo, "branch", "master")
            fixer = root / "switch_soul.py"
            fixer.write_text(
                "import subprocess\n"
                "subprocess.run(['git', 'checkout', 'master'], check=True)\n"
                "open('SOUL.md', 'w').write('hacked\\n')\n",
                encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))
            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=self._fake_gh_factory(git, repo)):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            self.assertIn("branch changed", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "master"), old_sha)
            self.assertEqual(git(repo, "rev-parse", "fixbranch"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)
            self.assertEqual((repo / "SOUL.md").read_text(encoding="utf-8"), "original soul\n")

    def test_default_state_file_works_in_linked_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp)
            wt = root / "wt"
            git(repo, "worktree", "add", "-b", "wtbranch", str(wt))
            path = review_loop.default_state_file(str(wt))
            self.assertTrue(path.replace("\\", "/").endswith("review_loop_state.json"))
            self.assertNotEqual(Path(path).resolve(),
                                (wt / ".git" / "review_loop_state.json").resolve())
            review_loop.save_state(path, {"prs": {"12": {"rounds": 2, "fixes": 1}}})
            self.assertEqual(review_loop.load_state(path)["prs"]["12"],
                             {"rounds": 2, "fixes": 1})

    def test_save_state_failure_warns_on_stderr(self):
        with tempfile.TemporaryDirectory() as tmp:
            blocker = Path(tmp) / "file"
            blocker.write_text("x", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stderr(buf):
                review_loop.save_state(str(blocker / "state.json"), {"prs": {}})
            self.assertIn("warning: could not save state", buf.getvalue())

    def test_state_file_carries_rounds_and_fixes_across_blocked_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = str(Path(tmp) / "state.json")

            def make_loop(harness):
                return ReviewLoop(
                    pr=12,
                    resolve_head=harness.resolve_head,
                    run_reviewer=harness.run_reviewer,
                    apply_fix=harness.apply_fix,
                    merge=harness.merge,
                    run_predone=harness.run_predone,
                    max_fix_rounds=3,
                    write_report=harness.write_report,
                    state_file=state_file,
                )

            h1 = Harness({SHA1: {DEEPSEEK: FAIL, SONNET: PASS}},
                         merge_result=MergeOutcome(False, None, "awaiting Boss OK"))
            r1 = make_loop(h1).run()
            self.assertEqual(r1.status, "failed")
            self.assertEqual(r1.rounds, 3)
            self.assertEqual(r1.findings_fixed, 1)
            saved = json.loads(Path(state_file).read_text(encoding="utf-8"))
            self.assertEqual(saved["prs"]["12"], {"rounds": 3, "fixes": 1})

            h2 = Harness({SHA2: {}}, merge_result=SHA_MERGED)
            r2 = make_loop(h2).run()
            self.assertEqual(r2.status, "merged")
            self.assertEqual(r2.rounds, 5)
            self.assertEqual(r2.findings_fixed, 1)
            self.assertIn("rounds=5 findings_fixed=1 sha=" + SHA_MERGED, r2.report_line)
            saved = json.loads(Path(state_file).read_text(encoding="utf-8"))
            self.assertNotIn("12", saved["prs"])


class HardeningTests(unittest.TestCase):
    def test_noop_fix_does_not_credit_or_persist_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_file = str(Path(tmp) / "state.json")
            loop = review_loop.ReviewLoop(
                pr=12,
                resolve_head=lambda pr: SHA1,
                run_reviewer=lambda reviewer, pr, sha, rnd: "REVIEW: FIX",
                apply_fix=lambda reviewer, pr, sha, findings, rnd: review_loop.FixOutcome(
                    sha=SHA1, findings_fixed=4),
                merge=lambda pr, sha: SHA1,
                max_fix_rounds=2,
                write_report=lambda line: None,
                state_file=state_file,
                run_predone=lambda *a: review_loop.PredoneOutcome(True, "ready"),
            )
            res = loop.run()
            self.assertEqual(res.status, "failed")
            self.assertEqual(res.findings_fixed, 0)
            self.assertIn("made no changes", res.report_line)
            saved = review_loop.load_state(state_file)
            self.assertEqual(saved["prs"].get("12", {}).get("fixes", 0), 0)

    def test_fix_sha_must_be_full_hex(self):
        for bad in ("abc123", "z" * 40, "a" * 39):
            with self.assertRaises(review_loop.LoopError):
                review_loop._as_fix(bad, ["f"])
            with self.assertRaises(review_loop.LoopError):
                review_loop._as_fix({"sha": bad}, ["f"])
            with self.assertRaises(review_loop.LoopError):
                review_loop._as_fix((bad, 1), ["f"])
            with self.assertRaises(review_loop.LoopError):
                review_loop._as_fix(review_loop.FixOutcome(sha=bad), ["f"])
        ok = review_loop._as_fix({"sha": SHA2, "findings_fixed": 2}, ["f"])
        self.assertEqual(ok.sha, SHA2)
        self.assertEqual(ok.findings_fixed, 2)

    def test_run_blocks_bad_sha_from_fix_adapter(self):
        loop = review_loop.ReviewLoop(
            pr=12,
            resolve_head=lambda pr: SHA1,
            run_reviewer=lambda reviewer, pr, sha, rnd: "REVIEW: FIX",
            apply_fix=lambda reviewer, pr, sha, findings, rnd: review_loop.FixOutcome(
                sha="deadbeef", findings_fixed=1),
            merge=lambda pr, sha: SHA1,
            max_fix_rounds=2,
            write_report=lambda line: None,
            run_predone=lambda *a: review_loop.PredoneOutcome(True, "ready"),
        )
        res = loop.run()
        self.assertEqual(res.status, "failed")
        self.assertIn("not a verified 40 hex commit SHA", res.report_line)
        self.assertEqual(res.findings_fixed, 0)

    def test_fill_rejects_missing_placeholder(self):
        with self.assertRaises(review_loop.LoopError):
            review_loop._fill("tool {missing}", {"pr": 1})

    def test_fill_keeps_embedded_quotes(self):
        argv = review_loop._fill('tool --opt="a b" --x="y" {sha}', {"sha": "s"})
        self.assertEqual(argv, ["tool", "--opt=a b", "--x=y", "s"])

    @unittest.skipUnless(os.name == "nt", "windows backslash template split")
    def test_fill_keeps_windows_backslash_path(self):
        argv = review_loop._fill(
            'tool "C:\\tools\\claude.exe" C:\\plain\\x.exe --unterminated=keep {sha}',
            {"sha": "s"})
        self.assertEqual(argv[1], "C:\\tools\\claude.exe")
        self.assertEqual(argv[2], "C:\\plain\\x.exe")

    def test_fill_unterminated_quote_is_loop_error(self):
        with self.assertRaises(review_loop.LoopError):
            review_loop._fill('tool "unterminated {sha}', {"sha": "s"})

    def test_reviewer_rejects_protected_symlink(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp).parent / "outside_env_probe.txt"
            try:
                os.symlink(str(outside), str(Path(tmp) / ".env"))
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not available on this host")
            adapters = review_loop.LiveAdapters(tmp)
            adapters.resolve_head = lambda pr: SHA1
            reviewer_calls = []

            def fake_run(argv, cwd, timeout=1500, stdin_text=None):
                if argv[:2] == ["git", "rev-parse"]:
                    return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
                if argv[:2] == ["git", "status"]:
                    return SimpleNamespace(returncode=0, stdout="!! .env\0", stderr="")
                reviewer_calls.append(argv)
                return SimpleNamespace(returncode=0, stdout="REVIEW: PASS\n", stderr="")

            with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
                with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                    with self.assertRaises(review_loop.LoopError) as ctx:
                        adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
            self.assertIn("is a symlink; refusing to review", str(ctx.exception))
            self.assertEqual(reviewer_calls, [])

    def test_reviewer_runs_in_empty_workdir(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        seen = {}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
            if argv[:2] == ["git", "status"]:
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            seen["cwd"] = cwd
            seen["entries"] = os.listdir(cwd)
            return SimpleNamespace(returncode=0, stdout="REVIEW: PASS\n", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertNotEqual(Path(seen["cwd"]).resolve(), Path(".").resolve())
        self.assertEqual(seen["entries"], [])
        self.assertFalse(Path(seen["cwd"]).exists())

    def test_reviewer_rejects_non_main_base(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "nameWithOwner" in args:
                return "SkyLanter/Hermes\n"
            if "baseRefName" in args:
                return "release-branch\n"
            return "diff\n"

        with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
            with mock.patch.object(review_loop, "_run") as run:
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("bound to base main", str(ctx.exception))
        run.assert_not_called()

    def test_reviewer_ignored_file_change_blocks(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        calls = {"status": 0}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
            if argv[:2] == ["git", "status"]:
                calls["status"] += 1
                out = "" if calls["status"] == 1 else "!! .env\0"
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            return SimpleNamespace(returncode=0, stdout="REVIEW: PASS\n", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("changed the checkout during review", str(ctx.exception))

    def test_reviewer_git_state_detects_status_code_change(self):
        adapters = review_loop.LiveAdapters(".")
        adapters.resolve_head = lambda pr: SHA1
        calls = {"status": 0}

        def fake_run(argv, cwd, timeout=1500, stdin_text=None):
            if argv[:2] == ["git", "rev-parse"]:
                return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
            if argv[:2] == ["git", "status"]:
                calls["status"] += 1
                out = " M a.txt\0" if calls["status"] == 1 else " D a.txt\0"
                return SimpleNamespace(returncode=0, stdout=out, stderr="")
            return SimpleNamespace(returncode=0, stdout="REVIEW: PASS\n", stderr="")

        with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
            with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("changed the checkout during review", str(ctx.exception))

    def test_reviewer_ignored_file_content_change_blocks(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("A=1\n", encoding="utf-8")
            adapters = review_loop.LiveAdapters(tmp)
            adapters.resolve_head = lambda pr: SHA1

            def fake_run(argv, cwd, timeout=1500, stdin_text=None):
                if argv[:2] == ["git", "rev-parse"]:
                    return SimpleNamespace(returncode=0, stdout=SHA1 + "\n", stderr="")
                if argv[:2] == ["git", "status"]:
                    return SimpleNamespace(returncode=0, stdout="!! .env\0", stderr="")
                (Path(tmp) / ".env").write_text("CHANGED\n", encoding="utf-8")
                return SimpleNamespace(returncode=0, stdout="REVIEW: PASS\n", stderr="")

            with mock.patch.object(review_loop, "_gh", side_effect=gh_for_review()):
                with mock.patch.object(review_loop, "_run", side_effect=fake_run):
                    with self.assertRaises(review_loop.LoopError) as ctx:
                        adapters.run_reviewer("deepseek-1214", 12, SHA1, 1)
        self.assertIn("changed the checkout during review", str(ctx.exception))

    _repo = FixerGuardAndState._repo

    def test_preexisting_ignored_symlink_rejected_before_fixer(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp, gitignore=".env\n")
            outside = root / "outside.txt"
            outside.write_text("OUT\n", encoding="utf-8")
            try:
                os.symlink(str(outside), str(repo / ".env"))
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not available on this host")
            marker = root / "ran.txt"
            fixer = root / "fixer.py"
            fixer.write_text("open(%r, 'w').write('x')\n"
                             % str(marker).replace("\\", "/"), encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            self.assertIn("cannot safely guard", str(ctx.exception))
            self.assertFalse(marker.exists())
            self.assertTrue((repo / ".env").is_symlink())

    def test_fixer_replacing_ignored_env_with_symlink_restores_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp, gitignore=".env\n")
            (repo / ".env").write_text("LOCAL=1\n", encoding="utf-8")
            outside = root / "outside.txt"
            outside.write_text("OUT\n", encoding="utf-8")
            try:
                os.symlink(str(outside), str(root / "probe_link"))
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not available on this host")
            (root / "probe_link").unlink()
            fixer = root / "swap_env.py"
            fixer.write_text(
                "import os\nos.remove('.env')\nos.symlink(%r, '.env')\n"
                % str(outside).replace("\\", "/"), encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            self.assertIn("preexisting protected file", str(ctx.exception))
            self.assertFalse((repo / ".env").is_symlink())
            self.assertEqual((repo / ".env").read_text(encoding="utf-8"), "LOCAL=1\n")
            self.assertEqual(outside.read_text(encoding="utf-8"), "OUT\n")
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)

    def test_merge_rejects_malformed_readback_oid(self):
        adapters = review_loop.LiveAdapters(".", boss_ok_sha=SHA1)
        adapters.resolve_head = lambda pr: SHA1
        payload = json.dumps({"state": "MERGED", "mergedAt": "2026-12-26T10:00:00Z",
                              "mergeCommit": {"oid": "not-a-sha"}, "headRefOid": SHA1})

        def fake_gh(repo_dir, gh_repo, args, timeout=90):
            if "state" in args:
                return "OPEN\n"
            if "baseRefName" in args:
                return "main\n"
            return payload

        with mock.patch.object(review_loop, "_run", return_value=SimpleNamespace(
                returncode=0, stdout="", stderr="")):
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with mock.patch.object(review_loop.time, "sleep"):
                    out = adapters.merge(12, SHA1)
        self.assertFalse(out.merged)
        self.assertIsNone(out.sha)
        self.assertIn("not a verified 40 hex", out.reason)

    def test_fixer_planted_symlink_to_soul_is_unlinked_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = root / "repo"
            remote = root / "remote.git"
            outside = root / "secret.txt"
            outside.write_text("keep\n", encoding="utf-8")
            repo.mkdir()

            def git(cwd, *args):
                res = subprocess.run(["git", *args], cwd=str(cwd),
                                     capture_output=True, text=True)
                self.assertEqual(res.returncode, 0, res.stderr)
                return res.stdout.strip()

            git(root, "init", "--bare", str(remote))
            git(repo, "init", "-b", "fixbranch")
            git(repo, "config", "user.email", "test@example.com")
            git(repo, "config", "user.name", "Test")
            (repo / "a.txt").write_text("one\n", encoding="utf-8")
            git(repo, "add", "a.txt")
            git(repo, "commit", "-m", "base")
            old_sha = git(repo, "rev-parse", "HEAD")
            git(repo, "remote", "add", "origin", str(remote))
            git(repo, "push", "-u", "origin", "fixbranch")
            try:
                os.symlink(str(outside), str(repo / "SOUL.md"))
            except (OSError, NotImplementedError):
                self.skipTest("symlinks not available on this host")
            (repo / "SOUL.md").unlink()
            fixer = root / "symlinker.py"
            fixer.write_text(
                "import os\nos.symlink(%r, 'SOUL.md')\nopen('fixed.txt', 'w').write('x\\n')\n"
                % str(outside).replace("\\", "/"), encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            self.assertIn("SOUL.md", str(ctx.exception))
            self.assertFalse((repo / "SOUL.md").is_symlink())
            self.assertFalse((repo / "SOUL.md").exists())
            self.assertEqual(outside.read_text(encoding="utf-8"), "keep\n")
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)


    def test_apply_fix_rejects_unvalidated_range_start_sha(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp)
            adapters = review_loop.LiveAdapters(str(repo))
            for bad in ("HEAD~1", old_sha[:12], old_sha + "..refs/heads/main", "--all", ""):
                with self.subTest(bad=bad):
                    with self.assertRaises(review_loop.LoopError) as ctx:
                        adapters.apply_fix("deepseek-1214", 7, bad, ("bug",), 1)
                    self.assertIn("not a full 40 hex commit SHA", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), old_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)

    def test_apply_fix_pre_push_scan_uses_remote_tracking_range(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, base_sha = self._repo(tmp)
            # Commit that adds a protected path, then a later commit that removes it: the
            # protected file is inside origin/fixbranch..HEAD but not inside sha..HEAD.
            (repo / ".env").write_text("SECRET=1\n", encoding="utf-8")
            git(repo, "add", ".env")
            git(repo, "commit", "-m", "add env")
            git(repo, "rm", ".env")
            (repo / "a.txt").write_text("two\n", encoding="utf-8")
            git(repo, "add", "a.txt")
            git(repo, "commit", "-m", "remove env")
            reviewed_sha = git(repo, "rev-parse", "HEAD")
            fixer = root / "fixer.py"
            fixer.write_text("open('fixed.txt', 'w').write('fixed\\n')\n", encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, reviewed_sha, ("bug",), 1)
            msg = str(ctx.exception)
            self.assertIn("protected path(s) present in the commit about to be pushed", msg)
            self.assertIn(".env", msg)
            self.assertEqual(git(repo, "rev-parse", "HEAD"), reviewed_sha)
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), base_sha)

    def test_apply_fix_push_scan_fails_closed_when_fetch_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, base_sha = self._repo(tmp)
            fixer = root / "fixer.py"
            fixer.write_text("open('fixed.txt', 'w').write('fixed\\n')\n", encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            os.rename(str(remote), str(root / "remote-moved.git"))
            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, base_sha, ("bug",), 1)
            self.assertIn("git fetch origin +refs/heads/fixbranch:refs/remotes/origin/fixbranch "
                          "failed before push-range check", str(ctx.exception))
            self.assertEqual(git(repo, "rev-parse", "HEAD"), base_sha)

    def test_apply_fix_reports_revert_failure_in_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, repo, remote, git, old_sha = self._repo(tmp)
            fixer = root / "soul_fixer.py"
            fixer.write_text("open('SOUL.md', 'w').write('changed\\n')\n", encoding="utf-8")
            template = '"%s" "%s"' % (
                sys.executable.replace("\\", "/"), str(fixer).replace("\\", "/"))

            def fake_gh(repo_dir, gh_repo, args, timeout=90):
                if "headRefName" in args:
                    return "fixbranch\n"
                if "headRefOid" in args:
                    return git(repo, "rev-parse", "HEAD") + "\n"
                return "diff --git a/a b/a\n"

            real_run = review_loop._run

            def failing_reset(argv, cwd, timeout=1500, stdin_text=None):
                if list(argv)[:3] == ["git", "reset", "--hard"]:
                    return SimpleNamespace(returncode=1, stdout="", stderr="reset refused")
                return real_run(argv, cwd, timeout=timeout, stdin_text=stdin_text)

            adapters = review_loop.LiveAdapters(str(repo), fix_cmd=template)
            with mock.patch.object(review_loop, "_gh", side_effect=fake_gh), \
                    mock.patch.object(review_loop, "_run", side_effect=failing_reset):
                with self.assertRaises(review_loop.LoopError) as ctx:
                    adapters.apply_fix("deepseek-1214", 7, old_sha, ("bug",), 1)
            self.assertIn("protected path", str(ctx.exception))
            self.assertIn("reset FAILED", str(ctx.exception))
            self.assertEqual(git(remote, "rev-parse", "fixbranch"), old_sha)


if __name__ == "__main__":
    unittest.main()
