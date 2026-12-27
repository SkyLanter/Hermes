"""Tests for orchestrator/reviewers.py (reviewer invocation layer).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_reviewers.py" -v
"""
import subprocess
import sys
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

    def __call__(self, argv, input=None, capture_output=True, timeout=None):
        self.calls.append({"argv": list(argv), "input": input, "timeout": timeout})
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
        self.assertEqual(p["reason"], "missing-sha")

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


class DeepSeekTests(unittest.TestCase):
    def test_invocation_shape_and_parse(self):
        seen = {}

        def on_call(argv, data):
            p = Path(argv[argv.index("--query-file") + 1])
            seen["prompt"] = p.read_text(encoding="utf-8")

        runner = FakeRunner(stdout=(pass_text() + "\nsession_id: local-x\n").encode(), on_call=on_call)
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, cli="hermes",
                                            which=lambda n: "/usr/bin/hermes",
                                            exists=lambda p: True)
        argv = runner.calls[0]["argv"]
        self.assertEqual(argv[:9], ["/usr/bin/hermes", "chat", "-Q", "--provider",
                                    "custom:openkodo", "-m", "deepseek-v4.1-flash-1214", "-t", ""])
        self.assertEqual(argv[9], "--query-file")
        self.assertIn(SHA, seen["prompt"])
        self.assertIn(f"git diff origin/main...{SHA}", seen["prompt"])
        self.assertIn("+print('hi')", seen["prompt"])
        self.assertEqual(res["verdict"], "PASS")
        self.assertTrue(res["valid"])
        self.assertEqual(res["reviewed_sha"], SHA)
        self.assertEqual(res["reviewer"], "deepseek-1214")
        self.assertEqual(res["model"], "deepseek-v4.1-flash-1214")

    def test_wrong_sha_output_is_invalid(self):
        runner = FakeRunner(stdout=pass_text(OTHER).encode())
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, cli="hermes", exists=lambda p: True)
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
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, cli="hermes", exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("401 unauthorized", res["error"])

    def test_timeout_is_error(self):
        runner = FakeRunner(exc=subprocess.TimeoutExpired(["hermes"], 5))
        res = reviewers.run_deepseek_review("C:/repo", SHA, DIFF, runner=runner, cli="hermes", exists=lambda p: True)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("timed out", res["error"])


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
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "plan")
        self.assertEqual(argv[argv.index("--tools") + 1], "")
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("--no-session-persistence", argv)
        self.assertIn(SHA, seen["stdin"])
        self.assertIn("git diff origin/main...", seen["stdin"])
        self.assertIn("+print('hi')", seen["stdin"])
        self.assertEqual(res["verdict"], "FAIL")
        self.assertTrue(res["valid"])
        self.assertEqual(res["reviewed_sha"], SHA)
        self.assertIn("Missing test", res["findings"])
        self.assertEqual(res["reviewer"], "opus-5.6")

    def test_pass_parse(self):
        runner = FakeRunner(stdout=pass_text().encode())
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", exists=lambda p: True)
        self.assertEqual(res["verdict"], "PASS")
        self.assertTrue(res["valid"])

    def test_wrong_sha_output_invalid(self):
        runner = FakeRunner(stdout=pass_text(OTHER).encode())
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", exists=lambda p: True)
        self.assertEqual(res["verdict"], "INVALID")
        self.assertEqual(res["reason"], "wrong-sha")

    def test_missing_cli_is_error(self):
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, cli="C:/missing/claude.exe",
                                        which=lambda n: None, exists=lambda p: False)
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("Claude CLI not found", res["error"])

    def test_nonzero_exit_is_error(self):
        runner = FakeRunner(stdout=b"", stderr=b"invalid model name", returncode=1)
        res = reviewers.run_opus_review("C:/repo", SHA, DIFF, runner=runner,
                                        cli="claude", exists=lambda p: True)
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
                                            cli="claude", exists=lambda p: True)
        finally:
            reviewers.build_diff = orig
        self.assertEqual(res["verdict"], "PASS")
        self.assertTrue(any(c["argv"][0] == "git" for c in runner.calls))
        prompt = runner.calls[1]["input"].decode("utf-8")
        self.assertIn("+print('hi')", prompt)


if __name__ == "__main__":
    unittest.main()
