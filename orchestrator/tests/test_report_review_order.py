"""Tests for orchestrator/report_review_order.py.

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_report_review_order.py" -v
"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import report_review_order as rro  # noqa: E402

SHA = "a" * 40
OTHER = "b" * 40


def predone(sha=SHA, text="Report: fix built and tested."):
    st = rro.new_state(sha)
    return rro.submit_report(st, text, path="result.md")


def deepseek(verdict="PASS", sha=SHA):
    return {"reviewer": "deepseek-1214", "model": "deepseek-v4.1-flash-1214",
            "sha": sha, "verdict": verdict, "findings": "" if verdict == "PASS" else "1. fix it"}


def sonnet(verdict="PASS", sha=SHA):
    return {"reviewer": "sonnet-5.6", "model": "claude-sonnet-5-6",
            "sha": sha, "verdict": verdict, "findings": "" if verdict == "PASS" else "1. fix it"}


class OrderTests(unittest.TestCase):
    def test_full_order_predone_then_deepseek_then_sonnet(self):
        st = predone()
        self.assertEqual(st["stage"], "await_deepseek")
        st = rro.record_review(st, deepseek())
        self.assertEqual(st["stage"], "await_sonnet")
        ready, reasons = rro.check_merge_ready(st)
        self.assertFalse(ready)
        self.assertTrue(any("sonnet-5.6 PASS missing" in r for r in reasons))
        st = rro.record_review(st, sonnet())
        self.assertEqual(st["stage"], "done")
        ready, reasons = rro.check_merge_ready(st)
        self.assertTrue(ready, reasons)
        names = [r["reviewer"] for r in st["reviews"]]
        self.assertEqual(names, ["deepseek-1214", "sonnet-5.6"])
        self.assertEqual([r["seq"] for r in st["reviews"]], [1, 2])
        self.assertEqual(st["reviews"][0]["round"], st["reviews"][1]["round"])
        self.assertTrue(all(r["sha"] == SHA for r in st["reviews"]))

    def test_review_before_predone_report_is_rejected(self):
        st = rro.new_state(SHA)
        for review in (deepseek(), sonnet()):
            with self.assertRaisesRegex(rro.OrderError, "not predone"):
                rro.record_review(st, review)
        self.assertEqual(st["stage"], "await_report")
        self.assertEqual(st["reviews"], [])

    def test_empty_report_is_rejected(self):
        st = rro.new_state(SHA)
        for bad in ("", "   \n\t "):
            with self.assertRaisesRegex(rro.OrderError, "empty"):
                rro.submit_report(st, bad)
        self.assertEqual(st["stage"], "await_report")

    def test_sonnet_before_deepseek_is_rejected_out_of_order(self):
        st = predone()
        with self.assertRaisesRegex(rro.OrderError, "out of order"):
            rro.record_review(st, sonnet())
        # State untouched: still waiting for DeepSeek, no review recorded.
        self.assertEqual(st["stage"], "await_deepseek")
        self.assertEqual(st["reviews"], [])
        # DeepSeek can still run and the order still completes.
        st = rro.record_review(st, deepseek())
        st = rro.record_review(st, sonnet())
        self.assertTrue(rro.check_merge_ready(st)[0])

    def test_sonnet_after_deepseek_fail_is_rejected(self):
        st = predone()
        st = rro.record_review(st, deepseek("FAIL"))
        self.assertEqual(st["stage"], "await_report")
        self.assertEqual(st["round"], 2)
        self.assertFalse(st["report"]["predone"])
        with self.assertRaises(rro.OrderError):
            rro.record_review(st, sonnet())
        # DeepSeek also cannot run until the report is predone again.
        with self.assertRaisesRegex(rro.OrderError, "not predone"):
            rro.record_review(st, deepseek())

    def test_fail_sends_back_to_predone_then_same_order(self):
        st = predone()
        st = rro.record_review(st, deepseek("FAIL"))
        st = rro.submit_report(st, "Report round 2: fixed finding 1.", path="result.md")
        self.assertEqual(st["stage"], "await_deepseek")
        self.assertEqual(st["report"]["round"], 2)
        st = rro.record_review(st, deepseek())
        with self.assertRaisesRegex(rro.OrderError, "already answered"):
            # Duplicate deepseek PASS in the same round is rejected too.
            rro.record_review(st, deepseek())
        st = rro.record_review(st, sonnet("FAIL"))
        self.assertEqual(st["stage"], "await_report")
        self.assertEqual(st["round"], 3)
        st = rro.submit_report(st, "Report round 3.", path="result.md")
        st = rro.record_review(st, deepseek())
        st = rro.record_review(st, sonnet())
        self.assertTrue(rro.check_merge_ready(st)[0])

    def test_wrong_sha_review_is_rejected_for_both_reviewers(self):
        st = predone()
        with self.assertRaisesRegex(rro.OrderError, "same-SHA"):
            rro.record_review(st, deepseek(sha=OTHER))
        self.assertEqual(st["reviews"], [])
        st = rro.record_review(st, deepseek())
        with self.assertRaisesRegex(rro.OrderError, "same-SHA"):
            rro.record_review(st, sonnet(sha=OTHER))
        self.assertEqual(st["stage"], "await_sonnet")

    def test_missing_sha_review_is_rejected(self):
        st = predone()
        with self.assertRaisesRegex(rro.OrderError, "missing reviewed SHA"):
            rro.record_review(st, {"reviewer": "deepseek-1214", "verdict": "PASS"})

    def test_wrong_sha_report_is_rejected(self):
        st = rro.new_state(SHA)
        with self.assertRaisesRegex(rro.OrderError, "same-SHA"):
            rro.submit_report(st, "report", sha=OTHER)

    def test_invalid_verdict_and_unknown_reviewer_and_invalid_flag(self):
        st = predone()
        with self.assertRaisesRegex(rro.OrderError, "PASS or FAIL"):
            rro.record_review(st, {"reviewer": "deepseek-1214", "verdict": "OK", "sha": SHA})
        with self.assertRaisesRegex(rro.OrderError, "unknown reviewer"):
            rro.record_review(st, {"reviewer": "opus-5.6", "verdict": "PASS", "sha": SHA})
        bad = dict(deepseek())
        bad["valid"] = False
        with self.assertRaisesRegex(rro.OrderError, "invalid"):
            rro.record_review(st, bad)
        self.assertEqual(st["reviews"], [])

    def test_duplicate_review_after_pass_is_rejected(self):
        st = predone()
        st = rro.record_review(st, deepseek())
        with self.assertRaisesRegex(rro.OrderError, "already answered"):
            rro.record_review(st, deepseek())
        st = rro.record_review(st, sonnet())
        with self.assertRaisesRegex(rro.OrderError, "already complete"):
            rro.record_review(st, sonnet())

    def test_report_cannot_be_redone_after_review_started(self):
        st = predone()
        with self.assertRaisesRegex(rro.OrderError, "review already started"):
            rro.submit_report(st, "updated report")
        st = rro.record_review(st, deepseek())
        with self.assertRaisesRegex(rro.OrderError, "review already started"):
            rro.submit_report(st, "rolled back report")

    def test_new_head_sha_resets_report_and_reviews(self):
        st = predone()
        st = rro.record_review(st, deepseek())
        st = rro.reset_for_sha(st, OTHER)
        self.assertEqual(st["head_sha"], OTHER)
        self.assertEqual(st["stage"], "await_report")
        self.assertFalse(st["report"]["predone"])
        self.assertEqual(st["reviews"], [])
        with self.assertRaisesRegex(rro.OrderError, "not predone"):
            rro.record_review(st, deepseek(sha=OTHER))

    def test_rejected_review_leaves_state_identical(self):
        st = predone()
        before = json.dumps(st, sort_keys=True)
        with self.assertRaises(rro.OrderError):
            rro.record_review(st, sonnet())
        self.assertEqual(json.dumps(st, sort_keys=True), before)

    def test_mismatched_model_family_is_rejected(self):
        st = predone()
        with self.assertRaisesRegex(rro.OrderError, "cannot claim model"):
            rro.record_review(st, {"reviewer": "deepseek-1214", "model": "claude-sonnet-5-6",
                                    "verdict": "PASS", "sha": SHA})
        st = rro.record_review(st, deepseek())
        with self.assertRaisesRegex(rro.OrderError, "cannot claim model"):
            rro.record_review(st, {"reviewer": "sonnet-5.6", "model": "deepseek-v4.1-flash-1214",
                                    "verdict": "PASS", "sha": SHA})
        self.assertEqual(st["stage"], "await_sonnet")

    def test_reviewer_aliases_and_model_ids_map_to_same_order(self):
        st = predone()
        st = rro.record_review(st, {"reviewer": "deepseek", "verdict": "pass", "sha": SHA})
        st = rro.record_review(st, {"model": "claude-sonnet-5-6", "verdict": "PASS", "reviewed_sha": SHA})
        self.assertEqual(st["stage"], "done")
        self.assertEqual([r["reviewer"] for r in st["reviews"]],
                         ["deepseek-1214", "sonnet-5.6"])
        self.assertEqual(st["reviews"][1]["model"], "claude-sonnet-5-6")


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run([sys.executable, str(HERE.parent / "report_review_order.py"), *args],
                              capture_output=True, text=True)

    def test_cli_enforces_order_and_rejects_sonnet_first(self):
        with tempfile.TemporaryDirectory() as td:
            state = str(Path(td) / "state.json")
            rep = Path(td) / "result.md"
            rep.write_text("Predone report body.", encoding="utf-8")
            self.assertEqual(self.run_cli("new", "--state", state, "--sha", SHA).returncode, 0)
            bad = self.run_cli("review", "--state", state, "--reviewer", "sonnet",
                               "--verdict", "PASS", "--sha", SHA)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("not predone", bad.stderr)
            self.assertEqual(self.run_cli("report", "--state", state, "--file", str(rep)).returncode, 0)
            bad = self.run_cli("review", "--state", state, "--reviewer", "sonnet",
                               "--verdict", "PASS", "--sha", SHA)
            self.assertEqual(bad.returncode, 2)
            self.assertIn("out of order", bad.stderr)
            self.assertEqual(self.run_cli("review", "--state", state, "--reviewer", "deepseek",
                                          "--verdict", "PASS", "--sha", SHA).returncode, 0)
            self.assertEqual(self.run_cli("review", "--state", state, "--reviewer", "sonnet",
                                          "--verdict", "PASS", "--sha", SHA).returncode, 0)
            chk = self.run_cli("check", "--state", state)
            self.assertEqual(chk.returncode, 0)
            self.assertTrue(json.loads(chk.stdout)["merge_ready"])


if __name__ == "__main__":
    unittest.main()
