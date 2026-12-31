"""Tests for orchestrator/reviewers.py (reviewer invocation layer).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_reviewers.py" -v
"""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import reviewers  # noqa: E402

SHA = "25c22122b0cf5b0d27f7be5d53b38b610e5b1a8d"
OTHER = "1111111111111111111111111111111111111111"
DIFF = "diff --git a/x.py b/x.py\n+print('hi')\n"


class FakeCompleted:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class FakeRunner:
    """Records argv/input and returns a scripted answer or raises."""

    def __init__(self, stdout="", stderr="", returncode=0, exc=None, on_call=None):
        self.calls = []
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.exc = exc
        self.on_call = on_call

    def __call__(self, argv, input=None, capture_output=True, timeout=None, cwd=None):
        self.calls.append({"argv": list(argv), "input": input, "timeout": timeout, "cwd": cwd})
        if self.on_call:
            self.on_call(argv, input)
        if self.exc:
            raise self.exc
        return FakeCompleted(self.stdout, self.stderr, self.returncode)


def pass_text(sha=SHA):
    return f"Looks good.\nREVIEWED-SHA: {sha}\nVERDICT: PASS\nFINDINGS: none\n"


def fail_text(sha=SHA):
    return (f"REVIEWED-SHA: {sha}\nVERDICT: FAIL\nFINDINGS: 1. Missing test for the empty case.\n"
            "2. Error path swallows the exit code.\n")


class ParseTests(unittest.TestCase):
    def test_pass(self):
        p = reviewers.parse_verdict(pass_text(), SHA)
        self.assertEqual(p["verdict"], "PASS")
        self.assertTrue(p["valid"])
        self.assertEqual(p["reviewed_sha"], SHA)
        self.assertEqual(p["findings"], "none")
        self.assertIsNone(p["reason"])

    def test_fail_with_multiline_findings(self):
        p = reviewers.parse_verdict(fail_text(), SHA)
        self.assertEqual(p["verdict"], "FAIL")
        self.assertTrue(p["valid"])
        self.assertEqual(p["reviewed_sha"], SHA)
        self.assertIn("Missing test for the empty case", p["findings"])
        self.assertIn("swallows the exit code", p["findings"])

    def test_malformed_empty(self):
        p = reviewers.parse_verdict("", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertFalse(p["valid"])
        self.assertEqual(p["reason"], "empty-output")

    def test_malformed_no_verdict_line(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nlgtm\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertFalse(p["valid"])
        self.assertEqual(p["reason"], "missing-verdict")

    def test_malformed_verdict_value(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: MAYBE\nFINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "malformed-verdict")

    def test_lowercase_verdict_is_malformed(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: pass\nFINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "malformed-verdict")

    def test_wrong_sha_is_not_valid(self):
        p = reviewers.parse_verdict(pass_text(OTHER), SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertFalse(p["valid"])
        self.assertEqual(p["reason"], "wrong-sha")
        self.assertEqual(p["reviewed_sha"], OTHER)

    def test_wrong_sha_fail_is_also_invalid(self):
        p = reviewers.parse_verdict(fail_text(OTHER), SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "wrong-sha")

    def test_missing_sha_line_is_invalid(self):
        p = reviewers.parse_verdict("VERDICT: PASS\nFINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "missing-sha")

    def test_short_sha_is_not_a_sha_line(self):
        p = reviewers.parse_verdict("REVIEWED-SHA: 25c22122\nVERDICT: PASS\nFINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "malformed-sha")

    def test_conflicting_verdicts_invalid(self):
        p = reviewers.parse_verdict(f"VERDICT: PASS\nVERDICT: FAIL\nREVIEWED-SHA: {SHA}\n"
                                    "FINDINGS: 1. bad\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "conflicting-verdicts")

    def test_fail_without_findings_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: FAIL\nFINDINGS:\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "missing-findings")

    def test_missing_findings_line_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: PASS\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "missing-findings")

    def test_trailing_hermes_session_line_ignored(self):
        text = pass_text() + "\nsession_id: local-abc123\n"
        p = reviewers.parse_verdict(text, SHA)
        self.assertEqual(p["verdict"], "PASS")
        self.assertTrue(p["valid"])

    def test_sha_is_case_insensitive(self):
        p = reviewers.parse_verdict(pass_text(SHA.upper()), SHA)
        self.assertEqual(p["verdict"], "PASS")
        self.assertEqual(p["reviewed_sha"], SHA)

    def test_bad_expected_sha_raises(self):
        with self.assertRaises(ValueError):
            reviewers.parse_verdict(pass_text(), "not-a-sha")

    def test_duplicate_identical_verdict_lines_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: PASS\nVERDICT: PASS\n"
                                    "FINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "duplicate-verdict")

    def test_duplicate_identical_sha_lines_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nREVIEWED-SHA: {SHA}\n"
                                    "VERDICT: PASS\nFINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "duplicate-sha")

    def test_duplicate_findings_lines_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: FAIL\nFINDINGS: none\n"
                                    "FINDINGS: 1. real problem\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "duplicate-findings")

    def test_pass_with_problem_text_is_contradictory_and_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: PASS\n"
                                    "FINDINGS: 1. missing test\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "pass-with-findings")

    def test_pass_with_empty_findings_line_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: PASS\nFINDINGS:\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "missing-findings")

    def test_fail_with_findings_none_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: FAIL\nFINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "missing-findings")

    def test_bare_sha_marker_malformed(self):
        p = reviewers.parse_verdict(f"SHA: {SHA}\nVERDICT: PASS\nFINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "malformed-sha")
        q = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nSHA: {SHA}\nVERDICT: PASS\n"
                                    "FINDINGS: none\n", SHA)
        self.assertEqual(q["verdict"], "INVALID")
        self.assertEqual(q["reason"], "malformed-sha")

    def test_malformed_sha_line_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nSHA: short\nVERDICT: PASS\n"
                                    "FINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "malformed-sha")

    def test_out_of_order_findings_then_verdict_invalid(self):
        # findings "none", then PASS, then a real problem: must never pass
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nFINDINGS: none\nVERDICT: PASS\n"
                                    "1. real bug\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "out-of-order")

    def test_out_of_order_verdict_before_sha_invalid(self):
        p = reviewers.parse_verdict(f"VERDICT: PASS\nREVIEWED-SHA: {SHA}\nFINDINGS: none\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertEqual(p["reason"], "out-of-order")

    def test_marker_after_findings_invalid(self):
        p = reviewers.parse_verdict(f"REVIEWED-SHA: {SHA}\nVERDICT: FAIL\n"
                                    "FINDINGS: 1. bug\nVERDICT: PASS\n", SHA)
        self.assertEqual(p["verdict"], "INVALID")
        self.assertFalse(p["valid"])
        self.assertEqual(p["reason"], "conflicting-verdicts")


class DiffTests(unittest.TestCase):
    def test_build_diff_exact_range(self):
        runner = FakeRunner(stdout=DIFF.encode())
        out = reviewers.build_diff("C:/repo", SHA, runner=runner)
        self.assertEqual(out.rstrip("\n"), DIFF.rstrip("\n"))
        self.assertEqual(runner.calls[0]["argv"],
                         ["git", "-C", "C:/repo", "diff", f"origin/main...{SHA}"])

    def test_build_diff_rejects_bad_sha(self):
        with self.assertRaises(ValueError):
            reviewers.build_diff("C:/repo", "abc", runner=FakeRunner())

    def test_build_diff_git_failure_raises(self):
        runner = FakeRunner(stderr=b"fatal: bad object", returncode=128)
        with self.assertRaises(reviewers.ReviewError):
            reviewers.build_diff("C:/repo", SHA, runner=runner)

    def test_build_diff_empty_raises(self):
        with self.assertRaises(reviewers.ReviewError):
            reviewers.build_diff("C:/repo", SHA, runner=FakeRunner(stdout=b""))

    def test_build_diff_oversized_raises_never_truncates(self):
        big = b"x" * (reviewers.DIFF_CAP + 1)
        with self.assertRaises(reviewers.ReviewError):
            reviewers.build_diff("C:/repo", SHA, runner=FakeRunner(stdout=big))

    def test_build_diff_git_missing(self):
        with self.assertRaises(reviewers.ReviewError):
            reviewers.build_diff("C:/repo", SHA,
                                 runner=FakeRunner(exc=FileNotFoundError("git missing")))

    def test_build_diff_timeout(self):
        with self.assertRaises(reviewers.ReviewError):
            reviewers.build_diff("C:/repo", SHA,
                                 runner=FakeRunner(exc=subprocess.TimeoutExpired(["git"], 120)))

    def test_resolve_cli_explicit_missing_path(self):
        self.assertIsNone(reviewers._resolve_cli("C:/nope/claude.exe", which=lambda n: None,
                                                 exists=lambda p: False))

    def test_resolve_cli_rejects_which_result_in_cwd(self):
        import os
        planted = os.path.join(os.getcwd(), "claude.exe")
        self.assertIsNone(reviewers._resolve_cli("claude", which=lambda n: planted,
                                                 exists=lambda p: True))

    def test_guard_diff_rejects_empty_and_oversized(self):
        with self.assertRaises(reviewers.ReviewError):
            reviewers._guard_diff("")
        with self.assertRaises(reviewers.ReviewError):
            reviewers._guard_diff("   \n")
        with self.assertRaises(reviewers.ReviewError):
            reviewers._guard_diff("x" * (reviewers.DIFF_CAP + 1))
        self.assertEqual(reviewers._guard_diff(DIFF), DIFF)


DS_KW = dict(cli="/usr/bin/hermes", which=lambda n: "/usr/bin/hermes", exists=lambda p: True)


class DeepSeekTests(unittest.TestCase):
    def test_invocation_shape_and_parse(self):
        seen = {}

        def on_call(argv, data):
            p = Path(argv[argv.index("--query-file") + 1])
            seen["prompt"] = p.read_text(encoding="utf-8")

        runner = FakeRunner(stdout=(pass_text() + "\nsession_id: local-x\n").encode(), on_call=on_call)
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, **DS_KW)
        argv = runner.calls[0]["argv"]
        self.assertEqual(argv[:11], ["/usr/bin/hermes", "chat", "-Q", "--provider",
                                     "custom:openkodo", "-m", "deepseek-v4.1-flash-1214",
                                     "-t", "todo", "--ignore-rules", "--query-file"])
        self.assertIn(SHA, seen["prompt"])
        # trusted header with the exact sha sits above the dashed line, diff below it
        head, _, body = seen["prompt"].partition("-" * 64)
        self.assertIn(f"HEAD SHA: {SHA}", head)
        self.assertIn(f"DIFF RANGE: git diff origin/main...{SHA}", head)
        self.assertIn("+print('hi')", body)
        self.assertIn(f"git diff origin/main...{SHA}", seen["prompt"])
        self.assertIn("+print('hi')", seen["prompt"])
        self.assertEqual(res["verdict"], "PASS")
        self.assertTrue(res["valid"])
        self.assertEqual(res["reviewed_sha"], SHA)
        self.assertEqual(res["reviewer"], "deepseek-1214")
        self.assertEqual(res["model"], "deepseek-v4.1-flash-1214")

    def test_wrong_sha_output_is_invalid(self):
        runner = FakeRunner(stdout=pass_text(OTHER).encode())
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, **DS_KW)
        self.assertEqual(res["verdict"], "INVALID")
        self.assertFalse(res["valid"])
        self.assertEqual(res["reason"], "wrong-sha")
        self.assertEqual(res["reviewed_sha"], OTHER)

    def test_missing_cli_is_error(self):
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, cli="hermes",
                                            which=lambda n: None, exists=lambda p: False)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertFalse(res["valid"])
        self.assertIn("hermes CLI not found", res["error"])

    def test_nonzero_exit_is_error(self):
        runner = FakeRunner(stdout=b"", stderr=b"401 unauthorized", returncode=1)
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, **DS_KW)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("401 unauthorized", res["error"])

    def test_timeout_is_error(self):
        runner = FakeRunner(exc=subprocess.TimeoutExpired(["hermes"], 5))
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, **DS_KW)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("timed out", res["error"])

    def test_uses_git_diff_when_no_diff_given(self):
        runner = FakeRunner(stdout=pass_text().encode())
        orig = reviewers.build_diff

        def fake_build(repo, sha, runner=None, timeout=120):
            runner.calls.append({"argv": ["git", "-C", repo, "diff", f"origin/main...{sha}"],
                                 "input": None, "timeout": timeout})
            return DIFF

        reviewers.build_diff = fake_build
        try:
            res = reviewers.run_deepseek_review("C:/repo", SHA, None, runner=runner, **DS_KW)
        finally:
            reviewers.build_diff = orig
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(runner.calls[0]["argv"][0], "git")
        self.assertEqual(runner.calls[0]["argv"][3], "diff")
        self.assertEqual(runner.calls[0]["argv"][4], f"origin/main...{SHA}")
        prompt = Path(runner.calls[1]["argv"][runner.calls[1]["argv"].index("--query-file") + 1])
        self.assertTrue(prompt.name.endswith(".prompt.md"))

    def test_missing_diff_error_recorded(self):
        runner = FakeRunner(stderr=b"fatal: bad revision", returncode=128)
        res = reviewers.run_deepseek_review("C:/repo", SHA, None, runner=runner, **DS_KW)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("git diff origin/main...", res["error"])

    def test_file_not_found_is_error(self):
        runner = FakeRunner(exc=FileNotFoundError("no hermes"))
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, **DS_KW)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("not runnable", res["error"])

    def test_generic_exception_is_error(self):
        runner = FakeRunner(exc=OSError("boom"))
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, **DS_KW)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("boom", res["error"])

    def test_prompt_file_and_temp_dir_cleaned_up(self):
        import os
        for exc in (None, subprocess.TimeoutExpired(["hermes"], 5)):
            with self.subTest(exc=type(exc).__name__):
                seen = {}

                def on_call(argv, data):
                    p = Path(argv[argv.index("--query-file") + 1])
                    seen["file"] = p
                    seen["dir"] = p.parent
                    seen["exists_during"] = p.is_file()
                    seen["cwd"] = runner.calls[0]["cwd"] if runner.calls else None

                runner = FakeRunner(stdout=pass_text().encode(), exc=exc, on_call=on_call)
                reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, **DS_KW)
                self.assertTrue(seen["exists_during"])
                self.assertFalse(seen["file"].exists())
                self.assertFalse(seen["dir"].exists())

    def test_deepseek_runs_in_empty_temp_cwd(self):
        import os
        runner = FakeRunner(stdout=pass_text().encode())
        reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, **DS_KW)
        cwd = runner.calls[0]["cwd"]
        self.assertTrue(cwd)
        self.assertNotEqual(Path(cwd).resolve(), Path(os.getcwd()).resolve())
        self.assertFalse(Path(cwd).exists())  # cleaned up after the call

    def test_supplied_empty_diff_is_error(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_deepseek_review("C:/repo", SHA, "", runner=runner, **DS_KW)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("empty", res["error"])
        self.assertEqual(runner.calls, [])

    def test_supplied_oversized_diff_is_error(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_deepseek_review("C:/repo", SHA, "x" * (reviewers.DIFF_CAP + 1),
                                            runner=runner, **DS_KW)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("too large", res["error"])
        self.assertEqual(runner.calls, [])


class OpusTests(unittest.TestCase):
    def test_invocation_shape_plan_mode_and_parse(self):
        seen = {}

        def on_call(argv, data):
            seen["argv"] = argv
            seen["stdin"] = data.decode("utf-8") if data else ""

        runner = FakeRunner(stdout=fail_text().encode(), on_call=on_call)
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="C:/bin/claude.exe", exists=lambda p: True)
        argv = seen["argv"]
        self.assertEqual(argv[0], "C:/bin/claude.exe")
        self.assertIn("-p", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet-5-6")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "plan")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("--no-session-persistence", argv)
        self.assertEqual(argv[argv.index("--setting-sources") + 1], "user")
        self.assertIn(SHA, seen["stdin"])
        self.assertIn("git diff origin/main...", seen["stdin"])
        self.assertIn("+print('hi')", seen["stdin"])
        self.assertEqual(res["verdict"], "FAIL")
        self.assertTrue(res["valid"])
        self.assertEqual(res["reviewed_sha"], SHA)
        self.assertIn("Missing test", res["findings"])
        self.assertEqual(res["reviewer"], "sonnet-5.6")

    def test_pass_parse(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", which=lambda n: "C:/bin/claude.exe",
                                        exists=lambda p: True)
        self.assertEqual(res["verdict"], "PASS")
        self.assertTrue(res["valid"])

    def test_wrong_sha_output_invalid(self):
        runner = FakeRunner(stdout=pass_text(OTHER).encode())
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", which=lambda n: "C:/bin/claude.exe",
                                        exists=lambda p: True)
        self.assertEqual(res["verdict"], "INVALID")
        self.assertEqual(res["reason"], "wrong-sha")

    def test_missing_cli_is_error(self):
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, cli="C:/missing/claude.exe",
                                        which=lambda n: None, exists=lambda p: False)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("Claude CLI not found", res["error"])

    def test_supplied_empty_diff_is_error(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_opus_review("C:/repo", SHA, "", runner=runner,
                                        cli="claude", which=lambda n: "C:/bin/claude.exe",
                                        exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("empty", res["error"])
        self.assertEqual(runner.calls, [])

    def test_supplied_oversized_diff_is_error(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_opus_review("C:/repo", SHA, "x" * (reviewers.DIFF_CAP + 1),
                                        runner=runner, cli="claude",
                                        which=lambda n: "C:/bin/claude.exe", exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("too large", res["error"])
        self.assertEqual(runner.calls, [])

    def test_model_override_names_reviewer_from_model(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, model="claude-sonnet-4-5",
                                        runner=runner, cli="claude",
                                        which=lambda n: "C:/bin/claude.exe", exists=lambda p: True)
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["model"], "claude-sonnet-4-5")
        self.assertEqual(res["reviewer"], "sonnet-4.5")
        argv = runner.calls[0]["argv"]
        self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet-4-5")

    def test_bare_cli_name_resolved_through_path(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner, cli="claude",
                                        which=lambda n: "C:/found/claude.exe",
                                        exists=lambda p: p == "C:/found/claude.exe")
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(runner.calls[0]["argv"][0], "C:/found/claude.exe")

    def test_opus_runs_in_empty_temp_cwd(self):
        import os
        runner = FakeRunner(stdout=pass_text().encode())
        reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                  cli="claude", which=lambda n: "C:/bin/claude.exe",
                                  exists=lambda p: True)
        cwd = runner.calls[0]["cwd"]
        self.assertTrue(cwd)
        self.assertNotEqual(Path(cwd).resolve(), Path(os.getcwd()).resolve())
        self.assertFalse(Path(cwd).exists())

    def test_bare_cli_not_on_path_never_runs_local_file(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner, cli="claude",
                                        which=lambda n: None,
                                        exists=lambda p: True)  # a local ./claude file must not win
        self.assertEqual(res["verdict"], "ERROR")
        self.assertFalse(res["valid"])
        self.assertIn("Claude CLI not found", res["error"])
        self.assertEqual(runner.calls, [])

    def test_timeout_is_error(self):
        runner = FakeRunner(exc=subprocess.TimeoutExpired(["claude"], 5))
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", which=lambda n: "C:/bin/claude.exe",
                                        exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertFalse(res["valid"])
        self.assertIn("timed out", res["error"])

    def test_file_not_found_is_error(self):
        runner = FakeRunner(exc=FileNotFoundError("no such file"))
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", which=lambda n: "C:/bin/claude.exe",
                                        exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("not runnable", res["error"])

    def test_generic_exception_is_error(self):
        runner = FakeRunner(exc=OSError("boom"))
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", which=lambda n: "C:/bin/claude.exe",
                                        exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("boom", res["error"])

    def test_default_cli_from_path_when_exe_missing(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        which=lambda n: "C:/onpath/claude.exe",
                                        exists=lambda p: p == "C:/onpath/claude.exe")
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(runner.calls[0]["argv"][0], "C:/onpath/claude.exe")

    def test_default_cli_missing_everywhere_is_error(self):
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF,
                                        which=lambda n: None, exists=lambda p: False)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("Claude CLI not found", res["error"])

    def test_non_sonnet_model_rejected(self):
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, model="opus",
                                        cli="claude", exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("not a Sonnet model", res["error"])

    def test_nonzero_exit_is_error(self):
        runner = FakeRunner(stdout=b"", stderr=b"invalid model name", returncode=1)
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", which=lambda n: "C:/bin/claude.exe",
                                        exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("invalid model name", res["error"])

    def test_uses_git_diff_when_no_diff_given(self):
        runner = FakeRunner(stdout=pass_text().encode())
        orig = reviewers.build_diff

        def fake_build(repo, sha, runner=None, timeout=120):
            runner.calls.append({"argv": ["git", "-C", repo, "diff", f"origin/main...{sha}"],
                                 "input": None, "timeout": timeout})
            return DIFF

        reviewers.build_diff = fake_build
        try:
            res = reviewers.run_opus_review("C:/repo", SHA, None, runner=runner,
                                            cli="claude", which=lambda n: "C:/bin/claude.exe",
                                            exists=lambda p: True)
        finally:
            reviewers.build_diff = orig
        self.assertEqual(res["verdict"], "PASS")
        self.assertTrue(any(c["argv"][0] == "git" for c in runner.calls))
        prompt = runner.calls[1]["input"].decode("utf-8")
        self.assertIn("+print('hi')", prompt)


class MainCliTests(unittest.TestCase):
    def _run_main(self, argv):
        buf = io.StringIO()
        err = io.StringIO()
        code = None
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(err):
            try:
                code = reviewers.main(argv)
            except SystemExit as exc:
                code = exc.code
        return code, buf.getvalue()

    def test_deepseek_cli_passes_diff_file_and_timeout(self):
        seen = {}

        def fake(repo, sha, diff=None, *, timeout=reviewers.DEFAULT_TIMEOUT_S, **kw):
            seen.update(repo=repo, sha=sha, diff=diff, timeout=timeout)
            return {"verdict": "PASS", "valid": True, "sha": sha, "reviewed_sha": sha,
                    "findings": "none", "reviewer": "deepseek-1214", "model": reviewers.DEEPSEEK_MODEL,
                    "reason": None, "raw": "", "error": None, "returncode": 0, "command": []}

        orig = reviewers.run_deepseek_review
        reviewers.run_deepseek_review = fake
        with tempfile.TemporaryDirectory() as d:
            df = Path(d) / "d.patch"
            df.write_text(DIFF, encoding="utf-8")
            try:
                code, out = self._run_main(["--repo", "C:/repo", "--sha", SHA, "--reviewer", "deepseek",
                                            "--diff-file", str(df), "--timeout", "77"])
            finally:
                reviewers.run_deepseek_review = orig
        self.assertEqual(code, 0)
        self.assertEqual(seen["diff"], DIFF)
        self.assertEqual(seen["timeout"], 77)
        self.assertEqual(json.loads(out)["verdict"], "PASS")

    def test_opus_cli_passes_model(self):
        seen = {}

        def fake(repo, sha, diff=None, **kw):
            seen.update(kw)
            return {"verdict": "FAIL", "valid": True, "sha": sha, "reviewed_sha": sha,
                    "findings": "1. bad", "reviewer": "sonnet-5.6", "model": kw.get("model"),
                    "reason": None, "raw": "", "error": None, "returncode": 0, "command": []}

        orig = reviewers.run_opus_review
        reviewers.run_opus_review = fake
        try:
            code, out = self._run_main(["--repo", "C:/repo", "--sha", SHA, "--reviewer", "opus",
                                        "--model", "claude-sonnet-5-6"])
        finally:
            reviewers.run_opus_review = orig
        self.assertEqual(code, 0)
        self.assertEqual(seen["model"], "claude-sonnet-5-6")
        self.assertEqual(json.loads(out)["verdict"], "FAIL")

    def test_bad_sha_and_missing_diff_file_exit_2(self):
        code, _ = self._run_main(["--repo", "C:/repo", "--sha", "abc", "--reviewer", "deepseek"])
        self.assertEqual(code, 2)
        code, _ = self._run_main(["--repo", "C:/repo", "--sha", SHA, "--reviewer", "deepseek",
                                  "--diff-file", "C:/definitely/missing.patch"])
        self.assertEqual(code, 2)

    def test_model_rejected_for_deepseek(self):
        code, _ = self._run_main(["--repo", "C:/repo", "--sha", SHA, "--reviewer", "deepseek",
                                  "--model", "opus"])
        self.assertEqual(code, 2)

    def test_invalid_result_exits_2(self):
        def fake(repo, sha, diff=None, **kw):
            return {"verdict": "INVALID", "valid": False, "sha": sha, "reviewed_sha": OTHER,
                    "findings": "", "reviewer": "deepseek-1214", "model": reviewers.DEEPSEEK_MODEL,
                    "reason": "wrong-sha", "raw": "", "error": None, "returncode": 0, "command": []}

        orig = reviewers.run_deepseek_review
        reviewers.run_deepseek_review = fake
        try:
            code, out = self._run_main(["--repo", "C:/repo", "--sha", SHA, "--reviewer", "deepseek"])
        finally:
            reviewers.run_deepseek_review = orig
        self.assertEqual(code, 2)
        self.assertEqual(json.loads(out)["reason"], "wrong-sha")


if __name__ == "__main__":
    unittest.main()
