#!/usr/bin/env python3
"""Tests for the PR review-signature workflow trigger behavior and merge gate.

Run: python -m unittest tests/test_review_signature_workflow.py -v

Pinned behavior:
- Noise triggers are gone: pull_request opened no longer starts a run, and
  unlabeled, synchronize, edited, reopened, ready_for_review and review events
  are skipped by the job-level 'if' unless the PR carries the
  'ready-to-merge' label. A skipped job sends no failure email.
- The gate runs only for workflow_dispatch or a PR with the 'ready-to-merge'
  label, in enforce mode: it exits 1 with no valid signature, and passes with
  a valid PASS signature for the head commit.
- The orchestrator merge gate (workflow_auto.merge_block_reason) still blocks
  merging without a valid review signature and passes with one.
"""
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "review-signature.yml"
GATE_JS = ROOT / ".github" / "scripts" / "review_signature_gate.js"
HEAD = "a1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0"
OLD = "ffffffffffffffffffffffffffffffffffffffff"

SIG_PASS = "\n".join([
    "Reviewer: Neon",
    "Model: Opus 5.6",
    "Commit reviewed: " + HEAD[:12],
    "Date (PT): 2026-12-26 02:10 PT",
    "Verdict: PASS",
    "Signed-off: Neon",
])
SIG_FAIL = SIG_PASS.replace("Verdict: PASS", "Verdict: FAIL")
SIG_STALE = SIG_PASS.replace(HEAD[:12], OLD[:12])

NODE_RUN = (
    "const g = require(process.env.GATE_JS);"
    "const input = JSON.parse(require('fs').readFileSync(0, 'utf8'));"
    "process.stdout.write(JSON.stringify(g.decide(input)));"
)


def run_gate(input_data):
    env = dict(os.environ, GATE_JS=str(GATE_JS))
    proc = subprocess.run(
        ["node", "-e", NODE_RUN],
        input=json.dumps(input_data),
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    if proc.returncode != 0:
        raise AssertionError("node helper failed: " + proc.stderr[:500])
    return json.loads(proc.stdout)


def pr(number=123, draft=False, labels=None, sha=HEAD):
    return {"number": number, "draft": draft, "labels": labels or [], "head": {"sha": sha}}


class WorkflowTriggerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = WORKFLOW.read_text(encoding="utf-8")
        cls.doc = yaml.safe_load(cls.text)
        # PyYAML parses the bare key "on" as boolean True.
        cls.on = cls.doc.get("on", cls.doc.get(True))

    def test_dispatch_and_pr_triggers_present(self):
        self.assertIn("workflow_dispatch", self.on)
        self.assertIn("pull_request", self.on)
        self.assertIn("pull_request_review", self.on)

    def test_noise_triggers_removed(self):
        types = self.on["pull_request"]["types"]
        # Opening a PR, or removing a label, must not start a run at all.
        self.assertNotIn("opened", types)
        self.assertNotIn("unlabeled", types)
        for event in ("labeled", "edited", "synchronize", "reopened", "ready_for_review"):
            self.assertIn(event, types)
        self.assertEqual(self.on["pull_request"]["branches"], ["main"])
        review_types = self.on["pull_request_review"]["types"]
        for event in ("submitted", "edited", "dismissed"):
            self.assertIn(event, review_types)

    def test_job_skips_events_without_ready_to_merge_label(self):
        job = self.doc["jobs"]["review-signature"]
        cond = str(job.get("if", ""))
        self.assertIn("github.event_name == 'workflow_dispatch'", cond)
        self.assertIn("github.event.pull_request.base.ref == 'main'", cond)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ready-to-merge')", cond)
        self.assertIn("||", cond)

    def test_enforce_only_on_dispatch_or_label(self):
        steps = self.doc["jobs"]["review-signature"]["steps"]
        env = {}
        for step in steps:
            env.update(step.get("env", {}))
        mode = str(env.get("GATE_MODE", ""))
        self.assertIn("workflow_dispatch", mode)
        self.assertIn("'enforce'", mode)
        self.assertIn("'advisory'", mode)
        # Enforce is selected by workflow_dispatch or the ready-to-merge label,
        # for any event type (pull_request and pull_request_review alike).
        self.assertNotIn("github.event_name == 'pull_request' &&", mode)
        self.assertIn("contains(github.event.pull_request.labels.*.name, 'ready-to-merge')", mode)
        self.assertIn("&& 'enforce' || 'advisory'", mode)
        self.assertIn("github.event_name", str(env.get("GATE_EVENT_NAME", "")))
        self.assertIn("github.event.inputs.pr_number", str(env.get("PR_NUMBER", "")))

    def _starts_job(self, event_name, action=None, labels=()):
        """Dry-run GitHub's trigger filter then the job-level 'if'."""
        if event_name not in self.on:
            return False
        trigger = self.on[event_name]
        if action is not None:
            types = trigger.get("types")
            if types and action not in types:
                return False
        if event_name == "workflow_dispatch":
            return True
        cond = str(self.doc["jobs"]["review-signature"].get("if", ""))
        # The condition is an OR of the dispatch check and the label check.
        return "ready-to-merge" in labels and "ready-to-merge" in cond

    def test_trigger_dry_run_matrix(self):
        cases = [
            ("noise: PR opened", "pull_request", "opened", (), False),
            ("noise: push to unlabeled PR", "pull_request", "synchronize", (), False),
            ("noise: other label added", "pull_request", "labeled", ("bug",), False),
            ("noise: comment review on unlabeled PR", "pull_request_review", "submitted", (), False),
            ("enforce: ready-to-merge label added", "pull_request", "labeled", ("ready-to-merge",), True),
            ("enforce: new commit on labeled PR", "pull_request", "synchronize", ("ready-to-merge",), True),
            ("enforce: review on labeled PR", "pull_request_review", "submitted", ("ready-to-merge",), True),
            ("enforce: manual dispatch", "workflow_dispatch", None, (), True),
        ]
        for name, event_name, action, labels, want in cases:
            self.assertEqual(self._starts_job(event_name, action, labels), want, name)

    def test_advisory_exit_one_is_tolerated_in_step_but_enforce_propagates(self):
        steps = self.doc["jobs"]["review-signature"]["steps"]
        run = "\n".join(str(s.get("run", "")) for s in steps)
        self.assertIn("node .github/scripts/review_signature_gate.js", run)
        self.assertIn('if [ "$code" -eq 1 ] && [ "$GATE_MODE" != "enforce" ]', run)
        self.assertIn('exit "$code"', run)

    def test_gate_self_test_passes(self):
        proc = subprocess.run(
            ["node", str(GATE_JS)],
            capture_output=True, text=True,
            env=dict(os.environ, GATE_SELF_TEST="1"),
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("gate self-test:", proc.stdout)


class GateAdvisoryEnforceTests(unittest.TestCase):
    def check(self, event_name, mode, pr_obj, body="", comments=None, reviews=None, want_code=0, want_enforce=False):
        out = run_gate({
            "eventName": event_name, "mode": mode, "pr": pr_obj,
            "body": body, "comments": comments or [], "reviews": reviews or [],
        })
        self.assertEqual(out["exitCode"], want_code, out)
        self.assertEqual(out["enforce"], want_enforce, out)
        return out

    def test_normal_pull_request_events_do_not_fail_unreviewed_pr(self):
        for action in ("opened", "edited", "synchronize", "reopened", "ready_for_review"):
            out = self.check("pull_request", "advisory", pr())
            self.assertIn("Advisory", out["message"])
            out = self.check("pull_request", "advisory", pr(), body="## Review signature\nReviewer:\nVerdict:")
            self.assertIn("Advisory", out["message"])

    def test_draft_pr_skipped_even_with_label(self):
        out = self.check("pull_request", "advisory", pr(draft=True, labels=["ready-to-merge"]), want_code=0)
        self.assertTrue(out["skipped"])
        self.assertIn("draft", out["message"].lower())

    def test_ready_to_merge_label_enforces(self):
        out = self.check("pull_request", "advisory", pr(labels=["ready-to-merge"]), want_code=1, want_enforce=True)
        self.assertIn("FAILED", out["message"])
        # Other labels do not enforce.
        self.check("pull_request", "advisory", pr(labels=["bug"]), want_code=0, want_enforce=False)

    def test_workflow_dispatch_enforces(self):
        out = self.check("workflow_dispatch", "enforce", pr(), want_code=1, want_enforce=True)
        self.assertIn("FAILED", out["message"])

    def test_enforce_fails_without_signature_or_with_bad_signature(self):
        labels = ["ready-to-merge"]
        self.check("pull_request", "advisory", pr(labels=labels), want_code=1, want_enforce=True)
        self.check("pull_request", "advisory", pr(labels=labels), body=SIG_FAIL, want_code=1, want_enforce=True)
        self.check("pull_request", "advisory", pr(labels=labels), body=SIG_STALE, want_code=1, want_enforce=True)
        self.check("pull_request", "advisory", pr(labels=labels, sha=OLD), body=SIG_PASS, want_code=1, want_enforce=True)

    def test_enforce_passes_with_valid_signature_in_body_or_comment(self):
        labels = ["ready-to-merge"]
        out = self.check("pull_request", "advisory", pr(labels=labels), body=SIG_PASS, want_code=0, want_enforce=True)
        self.assertTrue(out["ok"])
        out = self.check("pull_request", "advisory", pr(labels=labels), comments=[{"body": SIG_PASS}], want_code=0, want_enforce=True)
        self.assertTrue(out["ok"])
        out = self.check("workflow_dispatch", "enforce", pr(), reviews=[{"body": SIG_PASS}], want_code=0, want_enforce=True)
        self.assertTrue(out["ok"])

    def test_advisory_passes_with_valid_signature(self):
        out = self.check("pull_request", "advisory", pr(), body=SIG_PASS, want_code=0, want_enforce=False)
        self.assertTrue(out["ok"])
        # An advisory FAIL verdict is still not a failure; only the merge gate fails.
        out = self.check("pull_request", "advisory", pr(), body=SIG_FAIL, want_code=0, want_enforce=False)
        self.assertFalse(out["ok"])


class MergeGateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "orchestrator"))
        import workflow_auto
        cls.wa = workflow_auto

    def make_pr(self):
        return {
            "number": 20,
            "state": "OPEN",
            "isDraft": False,
            "merged": False,
            "headRefOid": HEAD,
            "baseRefName": "main",
            "files": ["orchestrator/x.py"],
            "mergeable": "MERGEABLE",
            "mergeStateStatus": "CLEAN",
            "boss_ok": True,
            "boss_ok_sha": HEAD,
            "mergeable": True,
            "mergeStateStatus": "CLEAN",
        }

    def sig(self, reviewer="deepseek-1214", model="deepseek-v4.1-flash-1214"):
        text = "\n".join([
            "Reviewer: " + reviewer,
            "Model: " + model,
            "Commit reviewed: " + HEAD[:12],
            "Date (PT): 2026-12-26 02:10 PT",
            "Verdict: PASS",
            "Signed-off: " + reviewer,
        ])
        parsed = self.wa.parse_signature(text)
        self.assertEqual(parsed.get("verdict"), "PASS")
        self.assertEqual(str(parsed.get("commit", "")).lower(), HEAD[:12])
        return parsed

    def pair(self):
        return [self.sig("deepseek-1214", "deepseek-v4.1-flash-1214"),
                self.sig("sonnet-5.6", "claude-sonnet-5-6")]

    def test_blocks_merge_without_signature(self):
        pr_obj = self.make_pr()
        reason = self.wa.merge_block_reason(pr_obj, {}, None, [{"conclusion": "SUCCESS"}], now=1000)
        self.assertEqual(reason, "no review")
        self.assertEqual(self.wa.merge_block_reason(pr_obj, {}, {}, [{"conclusion": "SUCCESS"}], now=1000), "no review")
        # One of the two reviewers is not enough.
        self.assertEqual(self.wa.merge_block_reason(pr_obj, {}, self.sig(), [{"conclusion": "SUCCESS"}], now=1000),
                         "no review")
        self.assertEqual(self.wa.merge_block_reason(pr_obj, {}, self.pair()[1], [{"conclusion": "SUCCESS"}], now=1000),
                         "no review")

    def test_blocks_merge_with_stale_or_failing_signature(self):
        pr_obj = self.make_pr()
        parsed = self.sig()
        stale = dict(parsed, commit=OLD[:12])
        self.assertEqual(self.wa.merge_block_reason(pr_obj, {}, [stale, self.pair()[1]],
                                                    [{"conclusion": "SUCCESS"}], now=1000), "no review")
        failing = dict(parsed, verdict="FAIL")
        self.assertEqual(self.wa.merge_block_reason(pr_obj, {}, [failing, self.pair()[1]],
                                                    [{"conclusion": "SUCCESS"}], now=1000), "no review")

    def test_passes_merge_gate_with_valid_signature_and_green_checks(self):
        pr_obj = self.make_pr()
        reason = self.wa.merge_block_reason(pr_obj, {}, self.pair(), [{"conclusion": "SUCCESS"}], now=1000)
        self.assertIsNone(reason)
        # A 12-char prefix (what the gate accepts) also passes the merge gate.
        short = [dict(self.pair()[0], commit=HEAD[:12]), dict(self.pair()[1], commit=HEAD[:12])]
        self.assertIsNone(self.wa.merge_block_reason(pr_obj, {}, short, [{"conclusion": "SUCCESS"}], now=1000))
        # Boss's approval gate: two valid signatures alone never merge to main.
        self.assertEqual(
            self.wa.merge_block_reason(dict(pr_obj, boss_ok=False, boss_ok_sha=""), {}, self.pair(),
                                       [{"conclusion": "SUCCESS"}], now=1000),
            "no boss_ok",
        )
        self.assertEqual(
            self.wa.merge_block_reason(dict(pr_obj, boss_ok_sha=OLD), {}, self.pair(),
                                       [{"conclusion": "SUCCESS"}], now=1000),
            "no boss_ok",
        )
        # A conflicting PR is never merged; unknown mergeable state also blocks.
        self.assertEqual(
            self.wa.merge_block_reason(dict(pr_obj, mergeable="CONFLICTING"), {}, self.pair(),
                                       [{"conclusion": "SUCCESS"}], now=1000),
            "merge conflict",
        )
        self.assertEqual(
            self.wa.merge_block_reason(dict(pr_obj, mergeable=None), {}, self.pair(),
                                       [{"conclusion": "SUCCESS"}], now=1000),
            "mergeability unknown",
        )
        # Red checks still block.
        self.assertEqual(
            self.wa.merge_block_reason(pr_obj, {}, self.pair(), [{"conclusion": "FAILURE"}], now=1000),
            "checks red",
        )


class GateCliEndToEndTests(unittest.TestCase):
    """Runs the real gate main() against a local mock GitHub API (no network)."""

    @classmethod
    def setUpClass(cls):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        import threading

        cls.state = {"pr": None, "reviews": [], "comments": []}

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                path = self.path.split("?")[0]
                if path == "/repos/o/r/pulls/123":
                    payload = cls.state["pr"]
                elif path == "/repos/o/r/pulls/123/reviews":
                    payload = cls.state["reviews"]
                elif path == "/repos/o/r/issues/123/comments":
                    payload = cls.state["comments"]
                else:
                    self.send_response(404)
                    self.end_headers()
                    return
                data = json.dumps(payload).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.api = "http://127.0.0.1:%d" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def run_main(self, pr_state, event="pull_request", mode="advisory", body="", draft_env=""):
        self.state["pr"] = {"number": 123, "draft": pr_state.get("draft", False),
                            "labels": [{"name": n} for n in pr_state.get("labels", [])],
                            "body": body, "head": {"sha": HEAD}}
        env = dict(os.environ, GITHUB_TOKEN="fake-token", GITHUB_REPOSITORY="o/r", PR_NUMBER="123",
                   PR_DRAFT=draft_env, GATE_MODE=mode, GATE_EVENT_NAME=event, GATE_API_URL=self.api)
        proc = subprocess.run(["node", str(GATE_JS)], capture_output=True, text=True, env=env, timeout=60)
        return proc.returncode, proc.stdout + proc.stderr

    def test_unreviewed_open_pr_exits_zero(self):
        code, out = self.run_main({"draft": False, "labels": []})
        self.assertEqual(code, 0, out)
        self.assertIn("Advisory", out)
        self.assertNotIn("FAILED", out)

    def test_draft_pr_exits_zero(self):
        code, out = self.run_main({"draft": True, "labels": ["ready-to-merge"]}, draft_env="true")
        self.assertEqual(code, 0, out)
        self.assertIn("draft", out.lower())

    def test_ready_to_merge_label_without_signature_exits_one(self):
        code, out = self.run_main({"draft": False, "labels": ["ready-to-merge"]})
        self.assertEqual(code, 1, out)
        self.assertIn("FAILED", out)

    def test_ready_to_merge_label_with_signature_exits_zero(self):
        code, out = self.run_main({"draft": False, "labels": ["ready-to-merge"]}, body=SIG_PASS)
        self.assertEqual(code, 0, out)
        self.assertIn("Review signature OK", out)

    def test_workflow_dispatch_without_signature_exits_one(self):
        code, out = self.run_main({"draft": False, "labels": []}, event="workflow_dispatch", mode="enforce")
        self.assertEqual(code, 1, out)
        self.assertIn("FAILED", out)

    def test_workflow_dispatch_with_signature_exits_zero(self):
        code, out = self.run_main({"draft": False, "labels": []}, event="workflow_dispatch", mode="enforce", body=SIG_PASS)
        self.assertEqual(code, 0, out)
        self.assertIn("Review signature OK", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)