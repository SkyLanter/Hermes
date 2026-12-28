#!/usr/bin/env python3
"""Live prompt contents and report freshness tests for the PR review loop CLI.

Run from the repo root:
    python -m unittest discover -s tests -p "test_review_prompt.py" -v

Covers Sonnet note 2 on PR 77: the reviewer prompt must contain the full recorded report
text (predone file or PR body) and a report whose sha256 changed must start a new review
round before dispatch and before merge instead of reusing an old verdict.
"""
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ORCH = Path(__file__).resolve().parents[1] / "orchestrator"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import pr_review_loop_cli as cli  # noqa: E402
import report_review_order as rro  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40


def _sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class _Result:
    returncode = 0
    stderr = ""
    stdout = ""


def _review_transport(digest, served_model, captured):
    """Fake review_runner module + _run that records the written prompt and PASSes."""
    class FakeRunner:
        @staticmethod
        def command(settings, prompt_file):
            captured["prompt"] = Path(prompt_file).read_text(encoding="utf-8")
            captured["settings"] = dict(settings)
            return ["fake-reviewer", str(prompt_file)], None

    def fake_run(argv, timeout, cwd=None, stdin_text=None, env=None):
        captured["ran"] = True
        out = _Result()
        body = f"Reviewed.\nREPORT-SHA256: {digest}\nREVIEW: PASS\n"
        out.stdout = json.dumps({"type": "result", "result": body,
                                 "modelUsage": {served_model: {"inputTokens": 1}}})
        return out

    return FakeRunner, fake_run


class LivePromptContentsTests(unittest.TestCase):
    def _review_with_file(self, report_text):
        d = tempfile.mkdtemp(prefix="prprompt-")
        path = Path(d) / "42-report.md"
        path.write_text(report_text, encoding="utf-8")
        cfg = {
            "report_file": "",
            "predone_report_file": str(Path(d) / "{number}-report.md"),
            "reviewers": {"opus": {"provider": "claude-cli", "model": "claude-sonnet-5-6",
                                   "cli": "claude"}},
        }
        ad = cli.LiveAdapters("SkyLanter/Hermes", cfg)
        pr = {"title": "T", "body": "unrelated PR body", "report_sha256": _sha256(report_text),
              "report_round": 1}
        return self._run_review(ad, "opus", pr, _sha256(report_text), "claude-sonnet-5-6")

    def _run_review(self, ad, reviewer, pr, digest, served_model):
        captured = {}

        def fake_gh(args, timeout=90):
            if args[:2] == ["pr", "diff"]:
                return "diff --git a/x b/x\n+ok\n"
            if args[:2] == ["pr", "view"]:
                return json.dumps({"headRefOid": SHA_A, "body": pr.get("body") or ""})
            raise AssertionError(f"unexpected gh args {args}")

        runner_mod, fake_run = _review_transport(digest, served_model, captured)
        with mock.patch.object(cli, "_gh", fake_gh), \
                mock.patch.object(cli, "_run", fake_run), \
                mock.patch.object(cli, "_review_runner_module", lambda: runner_mod):
            res = ad.review(reviewer, 42, SHA_A, pr)
        return res, captured

    def test_predone_file_text_is_in_the_prompt_in_full(self):
        report_text = "REPORT-FILE-START\n" + ("line of report\n" * 600) + "\nREPORT-FILE-END"
        self.assertGreater(len(report_text), 4000)  # would have been cut by the old [:4000]
        res, captured = self._review_with_file(report_text)
        self.assertEqual(res["verdict"], "pass", res)
        prompt = captured["prompt"]
        self.assertIn(report_text, prompt)
        self.assertIn("REPORT-FILE-START", prompt)
        self.assertIn("REPORT-FILE-END", prompt)
        self.assertIn(f"Predone report sha256: {_sha256(report_text)}", prompt)
        self.assertIn("Predone report source:", prompt)
        self.assertIn("42-report.md", prompt)
        self.assertNotIn("unrelated PR body", prompt)

    def test_pr_body_text_is_in_the_prompt_in_full_when_used_as_report(self):
        body = "BODY-START\n" + ("body line\n" * 700) + "\nBODY-END"
        self.assertGreater(len(body), 4000)
        cfg = {
            "report_file": "",
            "predone_report_file": "",
            "reviewers": {"deepseek": {"provider": "custom:openkodo",
                                       "model": "deepseek-v4.1-flash-1214", "cli": "hermes"}},
        }
        ad = cli.LiveAdapters("SkyLanter/Hermes", cfg)
        # get_pr must hand the full body to the gate so the hash covers what the reviewer sees.
        with mock.patch.object(cli, "_gh", lambda args, timeout=90: json.dumps({
                "number": 42, "title": "T", "state": "OPEN", "isDraft": False,
                "headRefOid": SHA_A, "mergedAt": None, "body": body,
                "author": {"login": "SkyLanter"}, "comments": [], "statusCheckRollup": []})):
            got = ad.get_pr(42)
        self.assertEqual(got["body"], body)
        digest = _sha256(got["body"])
        pr = {"title": "T", "body": got["body"], "report_sha256": digest, "report_round": 1}
        res, captured = self._run_review(ad, "deepseek", pr, digest, "deepseek-v4.1-flash-1214")
        self.assertEqual(res["verdict"], "pass", res)
        prompt = captured["prompt"]
        self.assertIn(body, prompt)
        self.assertIn("BODY-START", prompt)
        self.assertIn("BODY-END", prompt)
        self.assertIn("Predone report source: PR body", prompt)

    def test_oversize_report_is_refused_not_truncated(self):
        report_text = "R" * (cli.REPORT_CAP + 1)
        res, captured = self._review_with_file(report_text)
        self.assertEqual(res["verdict"], "error", res)
        self.assertIn(f"over the {cli.REPORT_CAP} char report cap", res["why"])
        self.assertIn("truncated", res["why"])
        self.assertNotIn("prompt", captured)
        self.assertFalse(captured.get("ran"))

    def test_changed_report_is_refused_before_dispatch(self):
        old_text = "old report text"
        cfg = {
            "report_file": "",
            "predone_report_file": "",
            "reviewers": {"opus": {"provider": "claude-cli", "model": "claude-sonnet-5-6",
                                   "cli": "claude"}},
        }
        ad = cli.LiveAdapters("SkyLanter/Hermes", cfg)
        pr = {"title": "T", "body": "edited body after report recorded",
              "report_sha256": _sha256(old_text), "report_round": 1}
        res, captured = self._run_review(ad, "opus", pr, _sha256(old_text), "claude-sonnet-5-6")
        self.assertEqual(res["verdict"], "error", res)
        self.assertIn("does not match recorded", res["why"])
        self.assertNotIn("prompt", captured)
        self.assertFalse(captured.get("ran"))


class FlowAdapters:
    """Adapters whose report is a mutable body, for round/freshness tests."""

    def __init__(self):
        self.body = "report round one"
        self.reviews = []
        self.merges = []
        self.merged = False

    def get_pr(self, number):
        return {
            "number": number, "title": "Test PR", "state": "MERGED" if self.merged else "OPEN",
            "isDraft": False, "merged": self.merged, "mergedAt": "2026-12-28T00:00:00Z" if self.merged else None,
            "merge_commit": SHA_A if self.merged else "", "headRefOid": SHA_A,
            "body": self.body, "checks": [{"name": "ci", "conclusion": "SUCCESS"}],
            "boss_ok": True, "boss_ok_sha": SHA_A,
        }

    def predone_report(self, number, sha, pr):
        text = str(pr.get("body") or "")
        return {"text": text, "path": "PR body"} if text.strip() else None

    def review(self, reviewer, number, sha, pr):
        self.reviews.append({"reviewer": reviewer, "sha": sha,
                             "report_sha256": pr.get("report_sha256"),
                             "report_round": pr.get("report_round"),
                             "report_text": pr.get("report_text")})
        return {"verdict": "pass", "sha": sha,
                "model": rro.MODELS[rro.DEEPSEEK] if reviewer == "deepseek" else rro.MODELS[rro.SONNET],
                "report_sha256": pr.get("report_sha256")}

    def fix(self, reviewer, number, sha, notes, pr):
        return {"pushed": False, "error": "fix not scripted"}

    def merge(self, number, sha, pr):
        self.merges.append((number, sha))
        self.merged = True
        return {"merged": True, "merge_sha": sha}

    def report(self, payload):
        pass


class FreshRoundTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "state.json"
        self.ad = FlowAdapters()
        self.cfg = {"repo": "SkyLanter/Hermes", "priority_prs": [12]}
        self.now = [1000.0]
        self.loop = cli.FreshReviewLoop(self.state_path, self.ad, self.cfg, now=lambda: self.now[0])

    def tearDown(self):
        self.tmp.cleanup()

    def tick(self):
        self.now[0] += 10
        return self.loop.tick([12])["prs"][0]

    def rec(self):
        return self.loop.state["prs"]["12"]

    def test_review_gets_recorded_report_text_and_full_round_passes(self):
        step = self.tick()
        self.assertEqual(step["stage"], "opus_review", step)
        first = self.ad.reviews[0]
        self.assertEqual(first["report_text"], "report round one")
        self.assertEqual(first["report_sha256"], _sha256("report round one"))
        step = self.tick()
        self.assertEqual(step["stage"], "merge", step)
        self.assertEqual(self.ad.reviews[1]["report_text"], "report round one")
        step = self.tick()
        self.assertEqual(step["stage"], "done", step)
        self.assertEqual(self.ad.merges, [(12, SHA_A)])

    def test_body_edited_before_sonnet_dispatch_starts_new_round(self):
        step = self.tick()  # DeepSeek PASS on round 1 report
        self.assertEqual(step["stage"], "opus_review", step)
        self.assertEqual(self.rec()["report_order"]["round"], 1)
        self.ad.body = "report round two edited"
        new_digest = _sha256(self.ad.body)
        step = self.tick()  # Sonnet dispatch must not reuse the old verdict/report
        self.assertEqual(step["step"]["event"], "report_changed_new_round", step)
        self.assertEqual(step["stage"], "deepseek_review", step)
        gate = self.rec()["report_order"]
        self.assertEqual(gate["stage"], rro.AWAIT_REPORT)
        self.assertEqual(gate["round"], 2)
        self.assertEqual(len(self.ad.reviews), 1)  # Sonnet was NOT dispatched on stale hash
        self.assertEqual(self.ad.reviews[0]["reviewer"], "deepseek")
        # Next tick records the new report and DeepSeek reviews round 2.
        step = self.tick()
        self.assertEqual(step["stage"], "opus_review", step)
        self.assertEqual(len(self.ad.reviews), 2)
        self.assertEqual(self.ad.reviews[1]["report_sha256"], new_digest)
        self.assertEqual(self.ad.reviews[1]["report_text"], "report round two edited")
        self.assertEqual(self.ad.reviews[1]["report_round"], 2)
        step = self.tick()  # Sonnet PASS on round 2
        self.assertEqual(step["stage"], "merge", step)
        self.assertEqual(self.ad.reviews[2]["reviewer"], "opus")
        self.assertEqual(self.ad.reviews[2]["report_sha256"], new_digest)

    def test_body_edited_before_merge_starts_new_round_and_blocks_merge(self):
        self.tick()  # DeepSeek PASS
        self.tick()  # Sonnet PASS -> merge stage
        self.assertEqual(self.rec()["stage"], "merge")
        self.ad.body = "report edited after both passes"
        new_digest = _sha256(self.ad.body)
        step = self.tick()  # would have merged; freshness check must run first
        self.assertEqual(step["step"]["event"], "report_changed_new_round", step)
        self.assertEqual(step["stage"], "deepseek_review", step)
        self.assertEqual(self.ad.merges, [])
        gate = self.rec()["report_order"]
        self.assertEqual((gate["stage"], gate["round"]), (rro.AWAIT_REPORT, 2))
        # Drive the new round to merge: new report, DeepSeek, Sonnet, then merge.
        self.assertEqual(self.tick()["stage"], "opus_review")
        self.assertEqual(self.tick()["stage"], "merge")
        step = self.tick()
        self.assertEqual(step["stage"], "done", step)
        self.assertEqual(self.ad.merges, [(12, SHA_A)])
        self.assertEqual(self.ad.reviews[-1]["report_sha256"], new_digest)
        self.assertEqual(self.rec()["report_order"]["round"], 2)

    def test_merge_waits_when_report_file_missing(self):
        self.tick()  # DeepSeek PASS
        self.tick()  # Sonnet PASS -> merge stage
        self.assertEqual(self.rec()["stage"], "merge")
        self.ad.body = "   "  # report no longer present
        step = self.tick()
        self.assertEqual(step["stage"], "deepseek_review", step)
        self.assertEqual(self.ad.merges, [])
        self.assertEqual(self.rec()["report_order"]["round"], 2)


if __name__ == "__main__":
    unittest.main()
