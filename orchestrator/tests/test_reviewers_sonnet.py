"""Tests for the Sonnet 5.6 reviewer path in orchestrator/reviewers.py.

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_reviewers_sonnet.py" -v
"""
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import reviewers  # noqa: E402

SHA = "25c22122b0cf5b0d27f7be5d53b38b610e5b1a8d"
DIFF = "diff --git a/x.py b/x.py\n+print('hi')\n"


class FakeCompleted:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class FakeRunner:
    def __init__(self, stdout):
        self.calls = []
        self.stdout = stdout

    def __call__(self, argv, input=None, capture_output=True, timeout=None, cwd=None):
        self.calls.append({"argv": list(argv), "input": input})
        return FakeCompleted(self.stdout)


def pass_text(sha=SHA):
    return f"REVIEWED-SHA: {sha}\nVERDICT: PASS\nFINDINGS: none\n"


class TestSonnetReviewer(unittest.TestCase):
    def test_sonnet_5_6_default_model_and_argv(self):
        runner = FakeRunner(pass_text())
        res = reviewers.run_sonnet_review("C:/repo", SHA, DIFF, runner=runner, cli="C:/fake/claude.exe",
                                          exists=lambda p: True)
        self.assertEqual(res["reviewer"], "sonnet-5.6")
        self.assertEqual(res["model"], "claude-sonnet-5-6")
        self.assertEqual(res["verdict"], "PASS")
        self.assertTrue(res["valid"])
        argv = runner.calls[0]["argv"]
        self.assertIn("--model", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet-5-6")
        self.assertIn("--permission-mode", argv)
        self.assertIn("plan", argv)

    def test_non_sonnet_model_refused(self):
        res = reviewers.run_sonnet_review("C:/repo", SHA, DIFF, model="claude-opus-5-6",
                                          runner=FakeRunner(pass_text()),
                                          cli="C:/fake/claude.exe", exists=lambda p: True)
        self.assertIn("not a Sonnet model", res["error"])

    def test_wrong_sha_verdict_is_invalid_not_pass(self):
        runner = FakeRunner(pass_text("1111111111111111111111111111111111111111"))
        res = reviewers.run_sonnet_review("C:/repo", SHA, DIFF, runner=runner, cli="C:/fake/claude.exe",
                                          exists=lambda p: True)
        self.assertFalse(res["valid"])
        self.assertNotEqual(res["verdict"], "PASS")

    def test_constants(self):
        self.assertEqual(reviewers.SONNET_NAME, "sonnet-5.6")
        self.assertEqual(reviewers.SONNET_MODEL, "claude-sonnet-5-6")


if __name__ == "__main__":
    unittest.main()
