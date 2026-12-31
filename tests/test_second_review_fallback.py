#!/usr/bin/env python3
"""Tests for the Sol 6.2 second-review fallback (orchestrator/second_review_fallback.py).

Run from the repo root:
    python -m unittest discover -s tests -p "test_second_review_fallback.py" -v

Covers: fallback triggers when the Sonnet 5.6 second review is unavailable (Claude CLI
missing) or fails to start (runner error verdict), the gate swaps in Sol 6.2 (codex-cli,
gpt-6.2-sol), and the review signature records the reviewer that actually ran, its model
and the Pacific time.
"""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

SRC = Path(os.environ.get("REVIEWER_SRC_DIR", str(Path(__file__).resolve().parents[1] / "orchestrator")))
sys.path.insert(0, str(SRC))
SIG = Path(__file__).resolve().parents[1] / "review-signature"
if str(SIG) not in sys.path:
    sys.path.insert(0, str(SIG))

import reviewer_gate  # noqa: E402
import reviewer_slot  # noqa: E402
import second_review_fallback as srf  # noqa: E402
import review_sig  # noqa: E402

CLAUDE = r"C:\Users\skyla\.local\bin\claude.exe"
SHA = "a" * 40
NOW = datetime(2026, 12, 28, 16, 30, 0, tzinfo=timezone.utc)  # 08:30 PT (PST)


def settings():
    return {
        "enabled": True,
        "require_all": True,
        "loop_on_no": True,
        "reviewers": [
            {"name": "deepseek-1214", "provider": "custom:openkodo",
             "model": "deepseek-v4.1-flash-1214", "cli": "hermes"},
            {"name": "sonnet-5.6", "provider": "claude-cli",
             "model": "claude-sonnet-5-6", "cli": CLAUDE},
        ],
    }


def plan():
    return {
        "work_id": "W-TEST-1",
        "goal": "test the fallback",
        "done_means": "fallback triggers and signature records it",
        "briefs": [{"kind": "coding"}],
        "opened_prs": [{"num": 123, "repo": "skylanter/hermes", "title": "t", "detail": "d"}],
        "head_sha": SHA,
        "reviewer": {"status": "pending", "round": 1, "fix_rounds": 0, "errors": 0},
    }


class FallbackTriggerTests(unittest.TestCase):
    def test_sonnet_second_reviewer_detected(self):
        rv = settings()["reviewers"][1]
        self.assertTrue(srf.is_second_reviewer(rv))
        self.assertFalse(srf.is_second_reviewer(settings()["reviewers"][0]))
        self.assertFalse(srf.is_second_reviewer(srf.fallback_reviewer()))

    def test_fallback_triggers_when_claude_cli_missing(self):
        why = srf.second_review_unavailable(settings(), exists=lambda p: False)
        self.assertIsNotNone(why)
        self.assertIn("Claude CLI not found", why)
        fb = srf.apply_fallback(settings(), why, now=NOW)
        rs = reviewer_slot.reviewers_of(fb)
        self.assertEqual(rs[0]["name"], "deepseek-1214")
        self.assertEqual(rs[1]["name"], "sol-6.2")
        self.assertEqual(rs[1]["provider"], "codex-cli")
        self.assertEqual(rs[1]["model"], "gpt-6.2-sol")
        self.assertEqual(rs[1]["cli"], "codex")
        self.assertIsNone(reviewer_slot.unsupported(rs[1]))
        self.assertEqual(fb["second_review_fallback"]["from"]["name"], "sonnet-5.6")
        self.assertEqual(fb["second_review_fallback"]["to"]["model"], "gpt-6.2-sol")
        self.assertEqual(fb["second_review_fallback"]["at"], "2026-12-28T08:30:00-08:00")

    def test_no_fallback_when_sonnet_available(self):
        self.assertIsNone(srf.second_review_unavailable(settings(), exists=lambda p: True,
                                                        which=lambda x: x))

    def test_no_fallback_when_second_reviewer_is_not_sonnet(self):
        cfg = settings()
        cfg["reviewers"][1] = srf.fallback_reviewer()
        self.assertIsNone(srf.second_review_unavailable(cfg, exists=lambda p: False))
        same = srf.apply_fallback(cfg, "x", now=NOW)
        self.assertEqual(same["reviewers"][1]["name"], "sol-6.2")
        self.assertNotIn("second_review_fallback", same)

    def test_failed_to_start_detects_runner_error(self):
        v = {"deepseek-1214": {"verdict": "pass", "text": "ok"},
             "sonnet-5.6": {"verdict": "error", "text": "reviewer call failed: FileNotFoundError"}}
        why = srf.failed_to_start(v)
        self.assertIsNotNone(why)
        self.assertIn("reviewer call failed", why)
        self.assertIsNone(srf.failed_to_start({"sonnet-5.6": {"verdict": "pass", "text": "ok"}}))
        self.assertIsNone(srf.failed_to_start({"sonnet-5.6": {"verdict": "fix", "text": "no"}}))
        self.assertIsNone(srf.failed_to_start({"sonnet-5.6": {"verdict": "limit", "text": "limit"}}))


class SignatureTests(unittest.TestCase):
    def test_signature_records_fallback_reviewer_model_time(self):
        fb = srf.apply_fallback(settings(), "Claude CLI not found", now=NOW)
        rec = srf.signature(plan(), fb, "pass", SHA, now=NOW, source="nuc2")
        self.assertEqual(rec["reviewer_name"], "Sol 6.2")
        self.assertEqual(rec["reviewer_model"], "gpt-6.2-sol")
        self.assertEqual(rec["reviewed_at"], "2026-12-28T08:30:00-08:00")
        self.assertEqual(rec["verdict"], "OK")
        self.assertEqual(rec["repo"], "skylanter/hermes")
        self.assertEqual(rec["pr_number"], 123)
        self.assertEqual(rec["commit_sha"], SHA)
        self.assertIn("fallback from sonnet-5.6", rec["notes"])
        trailer = review_sig.trailer_line(rec)
        self.assertIn("Sol 6.2 gpt-6.2-sol 2026-12-28T08:30:00-08:00", trailer)
        self.assertIn("verdict=OK", trailer)

    def test_signature_records_primary_when_no_fallback(self):
        rec = srf.signature(plan(), settings(), "fix", SHA, now=NOW, source="nuc2")
        self.assertEqual(rec["reviewer_name"], "Sonnet 5.6")
        self.assertEqual(rec["reviewer_model"], "claude-sonnet-5-6")
        self.assertEqual(rec["verdict"], "FAIL")
        self.assertIsNone(rec["notes"])

    def test_record_signature_skips_bad_sha(self):
        self.assertIsNone(srf.record_signature(plan(), settings(), "pass", "not-a-sha", now=NOW))

    def test_record_signature_appends_to_ledger(self):
        with tempfile.TemporaryDirectory() as td:
            ledger = os.path.join(td, "ledger.jsonl")
            fb = srf.apply_fallback(settings(), "Claude CLI not found", now=NOW)
            rec = srf.record_signature(plan(), fb, "pass", SHA, now=NOW, source="nuc2",
                                       ledger_path=ledger)
            self.assertIsNotNone(rec)
            rows = review_sig.read_ledger(ledger)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["reviewer_name"], "Sol 6.2")
            self.assertEqual(rows[0]["reviewer_model"], "gpt-6.2-sol")
            self.assertEqual(rows[0]["reviewed_at"], "2026-12-28T08:30:00-08:00")


class GateWiringTests(unittest.TestCase):
    def test_unsupported_sonnet_cli_is_replaced_before_validation(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            cfg = settings()
            cfg["reviewers"][1]["cli"] = "untested"
            reviewer_gate.config_path(root).write_text(json.dumps(cfg), encoding="utf-8")
            start = mock.Mock()
            reviewer_gate.gate(root, plan(), start, mock.Mock(), mock.Mock())
            self.assertEqual(start.call_args.args[2]["reviewers"][1], srf.fallback_reviewer())

    def test_first_vote_cannot_mask_named_sonnet_failure(self):
        with tempfile.TemporaryDirectory() as td, mock.patch.object(
                srf, "second_review_unavailable", return_value=None):
            root = self._root(td)
            cfg = settings()
            cfg["require_all"] = False
            cfg["reviewers"][1]["name"] = "secondary"
            reviewer_gate.config_path(root).write_text(json.dumps(cfg), encoding="utf-8")
            p = plan()
            p["review_ledger"] = str(root / "ledger.jsonl")
            p["reviewer"]["errors"] = reviewer_gate.MAX_ERRORS
            start = mock.Mock()
            args = root, p, start, mock.Mock(), mock.Mock()
            reviewer_gate.gate(*args)
            path = start.call_args.args[3]
            path.parent.mkdir()
            path.write_text(json.dumps({
                "status": "ok", "text": "REVIEW: PASS",
                "verdicts": {"deepseek-1214": {"verdict": "pass"},
                             "secondary": {"verdict": "error", "text": "Claude CLI failed: private stderr"}},
            }), encoding="utf-8")
            self.assertEqual(reviewer_gate.gate(*args), "running")
            reviewer_gate.gate(*args)
            self.assertEqual(start.call_args.args[2]["reviewers"][1], srf.fallback_reviewer())
            self.assertNotIn("private stderr", json.dumps(p))
            self.assertFalse(Path(p["review_ledger"]).exists())

    def _root(self, td):
        root = Path(td)
        (root / "orchestrator").mkdir(parents=True, exist_ok=True)
        (root / "orchestrator" / "reviewer.json").write_text(json.dumps(settings()), encoding="utf-8")
        return root

    def test_gate_falls_back_when_sonnet_unavailable_and_signs(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            p = plan()
            p["review_ledger"] = os.path.join(td, "ledger.jsonl")
            seen = {}

            def start(root_, plan_, cfg, out_path):
                seen["settings"] = cfg
                names = [rv["name"] for rv in reviewer_slot.reviewers_of(cfg)]
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps({
                    "status": "ok", "approved": True,
                    "text": "--- ok ---\nREVIEW: PASS",
                    "verdicts": {n: {"verdict": "pass", "text": "ok"} for n in names},
                }), encoding="utf-8")

            with mock.patch.object(srf, "second_review_unavailable",
                                   return_value="Claude CLI not found at 'x'"):
                r1 = reviewer_gate.gate(root, p, start, lambda m: None, lambda *a: None, now=1000.0)
                self.assertEqual(r1, "running")
                res = reviewer_gate.gate(root, p, start, lambda m: None, lambda *a: None, now=1010.0)
            self.assertEqual(res, "done")
            self.assertEqual(seen["settings"]["reviewers"][1]["name"], "sol-6.2")
            self.assertEqual(seen["settings"]["reviewers"][1]["model"], "gpt-6.2-sol")
            self.assertEqual(p["reviewer"]["second_review_fallback"]["to"]["model"], "gpt-6.2-sol")
            sig = p["reviewer"]["signature"]
            self.assertEqual(sig["reviewer_name"], "Sol 6.2")
            self.assertEqual(sig["reviewer_model"], "gpt-6.2-sol")
            self.assertEqual(sig["reviewed_at"], srf._pt_now(1010).isoformat(timespec="seconds"))
            rows = review_sig.read_ledger(p["review_ledger"])
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["reviewer_model"], "gpt-6.2-sol")

    def test_gate_falls_back_after_sonnet_fails_to_start(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            p = plan()
            p["review_ledger"] = os.path.join(td, "ledger.jsonl")
            calls = []

            def start(root_, plan_, cfg, out_path):
                calls.append([rv["name"] for rv in reviewer_slot.reviewers_of(cfg)])
                out_path.parent.mkdir(parents=True, exist_ok=True)
                if len(calls) == 1:
                    out_path.write_text(json.dumps({
                        "status": "error", "approved": False,
                        "verdicts": {
                            "deepseek-1214": {"verdict": "pass", "text": "ok"},
                            "sonnet-5.6": {"verdict": "error",
                                           "text": "reviewer call failed: FileNotFoundError"},
                        },
                    }), encoding="utf-8")
                else:
                    names = [rv["name"] for rv in reviewer_slot.reviewers_of(cfg)]
                    out_path.write_text(json.dumps({
                        "status": "ok", "approved": True, "text": "REVIEW: PASS",
                        "verdicts": {n: {"verdict": "pass", "text": "ok"} for n in names},
                    }), encoding="utf-8")

            with mock.patch.object(srf, "second_review_unavailable", return_value=None):
                r1 = reviewer_gate.gate(root, p, start, lambda m: None, lambda *a: None, now=1000.0)
                self.assertEqual(r1, "running")
                r2 = reviewer_gate.gate(root, p, start, lambda m: None, lambda *a: None, now=1010.0)
                self.assertEqual(r2, "running")
                self.assertIn("second_review_failed", p["reviewer"])
                r3 = reviewer_gate.gate(root, p, start, lambda m: None, lambda *a: None, now=1020.0)
                self.assertEqual(r3, "running")
                r4 = reviewer_gate.gate(root, p, start, lambda m: None, lambda *a: None, now=1030.0)
            self.assertEqual(r4, "done")
            self.assertEqual(calls[0], ["deepseek-1214", "sonnet-5.6"])
            self.assertEqual(calls[1], ["deepseek-1214", "sol-6.2"])
            self.assertEqual(p["reviewer"]["signature"]["reviewer_model"], "gpt-6.2-sol")

    def test_gate_keeps_sonnet_when_available(self):
        with tempfile.TemporaryDirectory() as td:
            root = self._root(td)
            p = plan()
            p["review_ledger"] = os.path.join(td, "ledger.jsonl")
            seen = {}

            def start(root_, plan_, cfg, out_path):
                seen["settings"] = cfg
                names = [rv["name"] for rv in reviewer_slot.reviewers_of(cfg)]
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_text(json.dumps({
                    "status": "ok", "approved": True, "text": "REVIEW: PASS",
                    "verdicts": {n: {"verdict": "pass", "text": "ok"} for n in names},
                }), encoding="utf-8")

            with mock.patch.object(srf, "second_review_unavailable", return_value=None):
                r1 = reviewer_gate.gate(root, p, start, lambda m: None, lambda *a: None, now=1000.0)
                self.assertEqual(r1, "running")
                res = reviewer_gate.gate(root, p, start, lambda m: None, lambda *a: None, now=1010.0)
            self.assertEqual(res, "done")
            self.assertEqual(seen["settings"]["reviewers"][1]["name"], "sonnet-5.6")
            self.assertNotIn("second_review_fallback", p["reviewer"])
            self.assertEqual(p["reviewer"]["signature"]["reviewer_name"], "Sonnet 5.6")
            self.assertEqual(p["reviewer"]["signature"]["reviewer_model"], "claude-sonnet-5-6")


if __name__ == "__main__":
    unittest.main()
