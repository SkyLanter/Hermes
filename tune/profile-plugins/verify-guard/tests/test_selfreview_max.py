#!/usr/bin/env python3
r"""[R1-B B4] verify-guard self-review max effort test (no Hermes runtime needed).

Run: python C:\AI\shared\hermes-tuning\repo-B\tune\profile-plugins\verify-guard\tests\test_selfreview_max.py
Proves: an EASY job brief (kind: writing) keeps its normal effort (medium), and the verify-guard
self-review nudge inside that job ([verify-guard] Before you tell Boss... / Your draft reply...)
raises the request to thinking=enabled + reasoning_effort=max. A HARD job brief is max anyway.
"""
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
PLUGIN = HERE.parent / "__init__.py"
REVIEW_NUDGE = ("[verify-guard] Before you tell Boss it is done: run the verification you promised "
                "in this turn, then report the exact proof (what you checked, what it showed).")
EASY_BRIEF_PROMPT = ("You are running as a headless job.\n===== JOB BRIEF =====\ntitle: x\nkind: writing\n\n"
                     "write a blog article about tea\n===== END JOB BRIEF =====\n"
                     "[Call budget: 150 calls for this writing job. At 120 calls, checkpoint and wrap up: "
                     "progress.md, result.md, done.json.]")
HARD_BRIEF_PROMPT = ("You are running as a headless job.\n===== JOB BRIEF =====\ntitle: x\nkind: coding\n"
                     "difficulty: hard\n\nedit repo, run tests\n===== END JOB BRIEF =====\n"
                     "[Call budget: 400 calls for this coding job. At 320 calls, checkpoint and wrap up: "
                     "progress.md, result.md, done.json.]")


class TestSelfReviewMax(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("verify_guard_b4_test", str(PLUGIN))
        cls.vg = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.vg)
        cfg = cls.vg._settings()
        if not (cfg.get("enabled") and cfg.get("thinking")):
            raise unittest.SkipTest("verify-guard thinking disabled in settings")

    def _call(self, sid, turn, user_msg, sent_effort, call_no=1):
        self.vg.pre_llm_call(session_id=sid, turn_id=turn, user_message=user_msg, is_first_turn=(call_no == 1))
        req = {"model": "deepseek-v4.1-flash-1214", "messages": [{"role": "user", "content": user_msg}],
               "reasoning_effort": sent_effort}
        return self.vg.llm_request_middleware(req, sid, turn, "deepseek-v4.1-flash-1214", call_no)

    def test_easy_job_keeps_normal_effort(self):
        r = self._call("s-easy", "t1", EASY_BRIEF_PROMPT, "medium", 1)
        self.assertIsNotNone(r)
        self.assertEqual(r["request"]["reasoning_effort"], "medium")

    def test_self_review_nudge_in_easy_job_gets_max(self):
        self._call("s-easy2", "t1", EASY_BRIEF_PROMPT, "medium", 1)
        r = self._call("s-easy2", "t2", REVIEW_NUDGE, "medium", 2)
        self.assertIsNotNone(r, "self-review nudge must trigger the max-effort middleware")
        self.assertEqual(r["request"]["reasoning_effort"], "max")
        self.assertEqual(r["request"]["extra_body"]["thinking"], {"type": "enabled"})

    def test_self_review_regex_variants(self):
        for msg in ("[verify-guard] Before you tell Boss it is done: prove it",
                    "  [verify-guard] Your draft reply claims done. Verify first."):
            with self.subTest(msg=msg[:40]):
                self._call("s-easy3", "t1", EASY_BRIEF_PROMPT, "medium", 1)
                r = self._call("s-easy3", "t2", msg, "medium", 2)
                self.assertEqual(r["request"]["reasoning_effort"], "max")

    def test_hard_job_is_max(self):
        r = self._call("s-hard", "t1", HARD_BRIEF_PROMPT, "medium", 1)
        self.assertIsNotNone(r)
        self.assertEqual(r["request"]["reasoning_effort"], "max")

    def test_plain_easy_chat_not_self_review(self):
        # a normal chat question is not a self-review nudge and not a job -> unchanged
        r = self._call("s-chat", "t1", "what is the capital of France?", "medium", 1)
        self.assertIsNone(r)


if __name__ == "__main__":
    unittest.main(verbosity=2)
