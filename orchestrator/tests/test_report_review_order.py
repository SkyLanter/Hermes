"""Tests for orchestrator/report_review_order.py.

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_report_review_order.py" -v
"""
import copy
import hashlib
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
    return rro.submit_report(rro.new_state(sha), text, path="result.md")


def deepseek(verdict="PASS", sha=SHA, round_no=1, **extra):
    return {"reviewer": "deepseek-1214", "model": "deepseek-v4.1-flash-1214",
            "sha": sha, "verdict": verdict, "round": round_no, **extra}


def sonnet(verdict="PASS", sha=SHA, round_no=1, **extra):
    return {"reviewer": "sonnet-5.6", "model": "claude-sonnet-5-6",
            "sha": sha, "verdict": verdict, "round": round_no, **extra}


class GateCase(unittest.TestCase):
    def assertRejected(self, state, review, pattern):
        """The review raises and the state is byte for byte what it was."""
        before = json.dumps(state)
        with self.assertRaisesRegex(rro.OrderError, pattern):
            rro.record_review(state, review)
        self.assertEqual(json.dumps(state), before)

    def assertReportRejected(self, state, text, pattern, **kwargs):
        before = json.dumps(state)
        with self.assertRaisesRegex(rro.OrderError, pattern):
            rro.submit_report(state, text, **kwargs)
        self.assertEqual(json.dumps(state), before)


class OrderTests(GateCase):
    def test_happy_path_in_exact_order_reaches_merge_ready(self):
        text = "Report body."
        st = rro.new_state(SHA)
        self.assertFalse(rro.check_merge_ready(st)[0])
        st = rro.submit_report(st, text)
        self.assertEqual(st["stage"], "await_deepseek")
        self.assertEqual(st["report"]["sha256"], hashlib.sha256(text.encode()).hexdigest())
        self.assertFalse(rro.check_merge_ready(st)[0])
        st = rro.record_review(st, deepseek())
        self.assertEqual(st["stage"], "await_sonnet")
        self.assertFalse(rro.check_merge_ready(st)[0])
        st = rro.record_review(st, sonnet())
        self.assertEqual(st["stage"], "done")
        self.assertEqual(rro.check_merge_ready(st, SHA), (True, []))
        self.assertEqual([(r["reviewer"], r["model"], r["sha"], r["seq"]) for r in st["reviews"]],
                         [("deepseek-1214", "deepseek-v4.1-flash-1214", SHA, 1),
                          ("sonnet-5.6", "claude-sonnet-5-6", SHA, 2)])

    def test_sonnet_before_deepseek_is_rejected(self):
        self.assertRejected(predone(), sonnet(), "out of order")
        self.assertRejected(predone(), sonnet("FAIL"), "out of order")

    def test_any_review_before_predone_report_is_rejected(self):
        st = rro.new_state(SHA)
        for review in (deepseek(), deepseek("FAIL"), sonnet(), sonnet("FAIL")):
            self.assertRejected(st, review, "not predone")

    def test_empty_or_non_text_report_is_rejected(self):
        st = rro.new_state(SHA)
        for bad in ("", "  \n\t ", None, b"bytes"):
            self.assertReportRejected(st, bad, "empty")

    def test_report_for_another_sha_is_rejected(self):
        self.assertReportRejected(rro.new_state(SHA), "report", "not head SHA", sha=OTHER)

    def test_report_cannot_be_replaced_once_predone(self):
        st = predone()
        self.assertReportRejected(st, "swapped", "already predone")
        st = rro.record_review(st, deepseek())
        self.assertReportRejected(st, "swapped", "already predone")

    def test_review_for_different_or_missing_sha_is_rejected(self):
        first = predone()
        second = rro.record_review(first, deepseek())
        for state, make in ((first, deepseek), (second, sonnet)):
            self.assertRejected(state, make(sha=OTHER), "not head SHA")
            self.assertRejected(state, make(sha=None), "missing reviewed SHA")
            self.assertRejected(state, make(sha="abc123"), "40 hex")
            missing = make()
            del missing["sha"]
            self.assertRejected(state, missing, "missing reviewed SHA")

    def test_duplicate_reviewer_is_rejected(self):
        st = rro.record_review(predone(), deepseek())
        self.assertRejected(st, deepseek(), "already answered")
        self.assertRejected(st, deepseek("FAIL"), "already answered")
        st = rro.record_review(st, sonnet())
        self.assertRejected(st, sonnet(), "already answered")
        self.assertRejected(st, deepseek(), "already answered")

    def test_invalid_verdict_reviewer_or_flag_is_rejected(self):
        st = predone()
        for verdict in ("OK", "", None, True, "PASS with notes"):
            self.assertRejected(st, deepseek(verdict), "PASS or FAIL")
        for name in ("opus-5.6", "deepseek-v3", "not-sonnet", "", None):
            self.assertRejected(st, dict(deepseek(), reviewer=name), "unknown reviewer")
        for flag in (False, None, "false"):
            self.assertRejected(st, deepseek(valid=flag), "marked invalid")

    def test_mismatched_reviewer_model_is_rejected(self):
        first = predone()
        for model in ("claude-sonnet-5-6", "deepseek-v4.1-flash", "deepseek-v3"):
            self.assertRejected(first, deepseek(model=model), "does not match")
        for model in ("", "  ", None, 1214):
            self.assertRejected(first, deepseek(model=model), "missing model")
        second = rro.record_review(first, deepseek())
        for model in ("deepseek-v4.1-flash-1214", "claude-sonnet-4-5", "claude-opus-5-6"):
            self.assertRejected(second, sonnet(model=model), "does not match")

    def test_every_alias_maps_to_its_reviewer(self):
        for alias in ("deepseek", "deepseek-1214", "DeepSeek-V4.1-Flash-1214"):
            self.assertEqual(rro.reviewer_key(alias), "deepseek-1214")
        for alias in ("sonnet", "sonnet-5.6", "sonnet-5-6", "claude-sonnet-5-6"):
            self.assertEqual(rro.reviewer_key(alias), "sonnet-5.6")
        st = rro.record_review(predone(), {"reviewer": "deepseek", "verdict": "pass", "sha": SHA.upper(),
                                           "model": "deepseek-v4.1-flash-1214", "round": 1})
        st = rro.record_review(st, {"reviewer": "sonnet-5-6", "verdict": "PASS", "sha": SHA,
                                    "model": "claude-sonnet-5-6", "round": 1})
        self.assertTrue(rro.check_merge_ready(st)[0])
        self.assertEqual(st["reviews"][1]["model"], "claude-sonnet-5-6")

    def test_deepseek_fail_requires_new_report_and_new_deepseek_pass(self):
        st = rro.record_review(predone(), deepseek("FAIL", findings="1. fix it"))
        self.assertEqual((st["stage"], st["round"]), ("await_report", 2))
        self.assertFalse(st["report"]["predone"])
        self.assertEqual(st["reviews"][0]["findings"], "1. fix it")
        self.assertRejected(st, sonnet(), "not predone")
        self.assertRejected(st, deepseek(), "not predone")
        st = rro.submit_report(st, "Round 2 report.")
        self.assertRejected(st, sonnet(round_no=2), "out of order")
        st = rro.record_review(st, deepseek(round_no=2))
        st = rro.record_review(st, sonnet(round_no=2))
        self.assertTrue(rro.check_merge_ready(st)[0])

    def test_sonnet_fail_restarts_the_whole_order(self):
        st = rro.record_review(predone(), deepseek())
        st = rro.record_review(st, sonnet("FAIL"))
        self.assertEqual((st["stage"], st["round"]), ("await_report", 2))
        self.assertFalse(rro.check_merge_ready(st)[0])
        self.assertRejected(st, sonnet(), "not predone")
        st = rro.submit_report(st, "Round 2 report.")
        self.assertRejected(st, sonnet(round_no=2), "out of order")

    def test_missing_model_is_rejected(self):
        first = predone()
        for make in (deepseek, sonnet):
            review = make()
            del review["model"]
            self.assertRejected(first, review, "missing model")
            self.assertRejected(first, dict(make(), model=""), "missing model")
            self.assertRejected(first, dict(make(), model=None), "missing model")

    def test_missing_report_binding_is_rejected(self):
        st = predone()
        for make in (deepseek, sonnet):
            review = make()
            del review["round"]
            self.assertRejected(st, review, "missing report sha256 or round")
            self.assertRejected(st, dict(make(), report_sha256="", round=None), "missing report sha256 or round")
            self.assertRejected(st, dict(make(), report_sha256="abc123", round=None), "64 hex")
            self.assertRejected(st, dict(make(), round="1"), "stale verdict for round")
            self.assertRejected(st, dict(make(), round=2), "stale verdict for round")

    def test_report_sha256_must_match_the_predone_report(self):
        st = rro.submit_report(rro.new_state(SHA), "Report body.")
        digest = st["report"]["sha256"]
        self.assertRejected(st, deepseek(report_sha256="0" * 64), "stale verdict for report")
        ok = rro.record_review(st, deepseek(report_sha256=digest))
        self.assertEqual(ok["reviews"][0]["report_sha256"], digest)
        # round and report_sha256 both given: both must match
        self.assertRejected(ok, sonnet(report_sha256="0" * 64), "stale verdict for report")

    def test_stale_verdict_from_earlier_round_is_rejected(self):
        st = rro.submit_report(rro.new_state(SHA), "Round 1 report.")
        old_digest = st["report"]["sha256"]
        st = rro.record_review(st, deepseek("FAIL", report_sha256=old_digest, findings="1. fix it"))
        self.assertEqual((st["stage"], st["round"]), ("await_report", 2))
        st = rro.submit_report(st, "Round 2 report.")
        new_digest = st["report"]["sha256"]
        self.assertNotEqual(old_digest, new_digest)
        # A late verdict from the earlier report or round is stale and changes nothing.
        self.assertRejected(st, deepseek(report_sha256=old_digest), "stale verdict for report")
        self.assertRejected(st, deepseek(round_no=1), "stale verdict for round 1")
        self.assertRejected(st, deepseek(report_sha256=old_digest, round_no=1), "stale verdict for report")
        st = rro.record_review(st, deepseek(report_sha256=new_digest, round_no=2))
        self.assertRejected(st, sonnet(report_sha256=old_digest, round_no=2), "stale verdict for report")
        self.assertRejected(st, sonnet(round_no=1), "stale verdict for round 1")
        st = rro.record_review(st, sonnet(round_no=2))
        self.assertTrue(rro.check_merge_ready(st)[0])

    def test_head_sha_change_resets_the_gate(self):
        done = rro.record_review(rro.record_review(predone(), deepseek()), sonnet())
        self.assertFalse(rro.check_merge_ready(done, OTHER)[0])
        st = rro.reset_for_sha(done, OTHER)
        self.assertEqual((st["head_sha"], st["stage"], st["reviews"]), (OTHER, "await_report", []))
        self.assertFalse(st["report"]["predone"])
        self.assertFalse(rro.check_merge_ready(st)[0])
        self.assertRejected(st, deepseek(sha=OTHER), "not predone")
        self.assertRejected(st, sonnet(sha=OTHER), "not predone")
        st = rro.submit_report(st, "New head report.")
        self.assertRejected(st, deepseek(sha=SHA), "not head SHA")
        self.assertEqual(rro.reset_for_sha(done, SHA), done)

    def test_edited_state_is_never_merge_ready(self):
        done = rro.record_review(rro.record_review(predone(), deepseek()), sonnet())

        def edited(change):
            st = copy.deepcopy(done)
            change(st)
            return st

        cases = {
            "head moved": lambda s: s.update(head_sha=OTHER),
            "report not predone": lambda s: s["report"].update(predone=False),
            "report hash gone": lambda s: s["report"].update(sha256=None),
            "report hash changed": lambda s: s["report"].update(sha256="0" * 64),
            "deepseek removed": lambda s: s["reviews"].pop(0),
            "sonnet removed": lambda s: s["reviews"].pop(),
            "swapped": lambda s: s["reviews"].reverse(),
            "wrong model": lambda s: s["reviews"][0].update(model="deepseek-v3"),
            "wrong sha": lambda s: s["reviews"][1].update(sha=OTHER),
            "failed verdict": lambda s: s["reviews"][1].update(verdict="FAIL"),
        }
        for label, change in cases.items():
            with self.subTest(label):
                self.assertFalse(rro.check_merge_ready(edited(change))[0])
        forged = dict(rro.new_state(SHA), stage="done")
        self.assertFalse(rro.check_merge_ready(forged)[0])
        self.assertRejected(dict(predone(), stage="await_sonnet"), sonnet(), "disagrees")


class CliTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.state = self.dir / "state.json"
        self.report = self.dir / "result.md"
        self.report.write_bytes(b"Predone report body.\r\n")

    def cli(self, cmd, *args, code=0):
        run = subprocess.run(
            [sys.executable, str(HERE.parent / "report_review_order.py"), cmd,
             "--state", str(self.state), *args],
            capture_output=True, text=True)
        self.assertEqual(run.returncode, code, run.stdout + run.stderr)
        return run

    def rejected(self, pattern, cmd, *args):
        before = self.state.read_bytes()
        self.assertRegex(self.cli(cmd, *args, code=2).stderr, pattern)
        self.assertEqual(self.state.read_bytes(), before)

    def digest(self):
        return hashlib.sha256(self.report.read_bytes()).hexdigest()

    def review(self, reviewer, verdict="PASS", sha=SHA, report_sha=None, round_no=None, model=None):
        argv = ("review", "--reviewer", reviewer, "--verdict", verdict, "--sha", sha,
                "--model", model or ("deepseek-v4.1-flash-1214"
                                     if "deepseek" in reviewer.lower() else "claude-sonnet-5-6"))
        if report_sha is not None:
            argv += ("--report-sha256", report_sha)
        if round_no is not None:
            argv += ("--round", str(round_no))
        return argv

    def raw_cli(self, *argv):
        return subprocess.run(
            [sys.executable, str(HERE.parent / "report_review_order.py"), *argv],
            capture_output=True, text=True)

    def test_cli_end_to_end(self):
        self.cli("new", "--sha", SHA)
        self.rejected("not predone", *self.review("sonnet", report_sha="0" * 64))
        self.rejected("not predone", *self.review("deepseek", report_sha="0" * 64))
        self.cli("report", "--file", str(self.report), "--sha", SHA)
        first = self.digest()
        self.assertEqual(json.loads(self.state.read_text(encoding="utf-8"))["report"]["sha256"], first)
        self.rejected("out of order", *self.review("sonnet", report_sha=first))
        self.rejected("not head SHA", *self.review("deepseek", sha=OTHER, report_sha=first))
        self.rejected("does not match", *self.review("deepseek", report_sha=first), "--model", "claude-sonnet-5-6")
        self.rejected("missing report sha256 or round", *self.review("deepseek"))
        self.rejected("stale verdict for report", *self.review("deepseek", report_sha="0" * 64))
        # --model is required: omitting it is a usage error, non-zero exit, state untouched
        before = self.state.read_bytes()
        run = self.raw_cli("review", "--state", str(self.state), "--reviewer", "deepseek",
                           "--verdict", "PASS", "--sha", SHA, "--report-sha256", first)
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("--model", run.stderr)
        self.assertEqual(self.state.read_bytes(), before)
        self.cli(*self.review("deepseek", "FAIL", report_sha=first), "--findings", "1. fix it")
        self.rejected("not predone", *self.review("sonnet", report_sha=first))
        self.report.write_bytes(b"Round 2 predone report body.\r\n")
        self.cli("report", "--file", str(self.report))
        second = self.digest()
        self.assertNotEqual(first, second)
        self.rejected("stale verdict for report", *self.review("deepseek", report_sha=first))
        self.rejected("stale verdict for round 1", *self.review("deepseek", round_no=1))
        self.cli(*self.review("deepseek-v4.1-flash-1214", report_sha=second))
        self.cli("check", "--sha", SHA, code=1)
        self.cli(*self.review("claude-sonnet-5-6", report_sha=second))
        self.assertTrue(json.loads(self.cli("check", "--sha", SHA).stdout)["merge_ready"])
        self.assertTrue(json.loads(self.cli("status").stdout)["merge_ready"])
        self.cli("check", "--sha", OTHER, code=1)
        # check requires --sha: omitting it is a usage error, non-zero exit
        run = self.raw_cli("check", "--state", str(self.state))
        self.assertNotEqual(run.returncode, 0)
        self.assertIn("--sha", run.stderr)

        before = self.state.read_bytes()
        self.cli("new", "--sha", SHA)
        self.assertEqual(self.state.read_bytes(), before)
        self.cli("new", "--sha", OTHER)
        self.cli("check", "--sha", OTHER, code=1)
        self.rejected("not predone", *self.review("deepseek", sha=OTHER, report_sha=second))
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["result.md", "state.json"])

    def test_cli_rejects_empty_report_and_damaged_state(self):
        self.cli("new", "--sha", SHA)
        self.report.write_bytes(b"\xef\xbb\xbf \r\n")
        self.rejected("empty", "report", "--file", str(self.report))
        self.state.write_text("{not json", encoding="utf-8")
        self.rejected("error", "new", "--sha", OTHER)
        self.rejected("error", "check", "--sha", SHA)


if __name__ == "__main__":
    unittest.main()
