#!/usr/bin/env python3
"""End-to-end zero-human-step pipeline test with a stubbed PR.

Run from the repo root:
    python -m unittest tests.test_zero_human_pipeline -v

Chain exercised with real code, stubs only at external edges:
  1. handoff.submit writes the instruction in the orchestrator inbox.
  2. orchestrator.tick_once plans it (stub manager script prints the plan JSON) and
     dispatches the phase-1 briefs to the worker queue.
  3. workers finish (stub result folders with Verdict: PASS and a PR opened line);
     orchestrator.advance marks the plan done and the review hook launches the
     configured loop CLI (pr_review_loop_cli) for the opened PR.
  4. pr_review_loop_cli tick runs the real engine and CLI adapters (gh and the
     reviewer CLIs stubbed): DeepSeek 1214 reviews the head SHA, then Sonnet 5.6
     reviews the SAME head SHA and fills the PR body's Review signature block. The
     merge gate then holds the PR for Boss OK: boss_ok is the only live merge policy,
     so nothing merges without Boss naming the exact head SHA.
"""
import contextlib
import importlib.util as ilu
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH = ROOT / "orchestrator"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))


def _load_stub(name):
    spec = ilu.spec_from_file_location(name, ROOT / "tests" / "planner_stubs" / (name + ".py"))
    mod = ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


if "review_gate" not in sys.modules:
    try:
        __import__("review_gate")
    except ImportError:
        sys.modules["review_gate"] = _load_stub("review_gate")

import review_runner  # noqa: E402
if not hasattr(review_runner, "busy"):
    review_runner.busy = lambda path: False
if not hasattr(review_runner, "unsupported"):
    review_runner.unsupported = lambda cfg: None

import handoff  # noqa: E402
import orchestrator as O  # noqa: E402
import pr_review_loop_cli as cli  # noqa: E402
import review_loop_hook as hook  # noqa: E402

SHA_A = "a" * 40
MERGE_SHA = "c" * 40
PR_NUMBER = 24  # in the shipped priority roster, so the hook accepts the stubbed PR
WORKFLOW = ROOT / "orchestrator" / "priority_review_workflow.json"

PLAN_JSON = {
    "reason": "two independent work pieces plus a separate check piece",
    "subagents": [
        {"piece": "Build the widget module", "done_means": "widget.py exists and its test passes",
         "kind": "coding", "phase": 1, "owns": ["work/widget.py"]},
        {"piece": "Register the widget in the app", "done_means": "app lists the widget",
         "kind": "coding", "phase": 1, "owns": ["work/app.py"]},
        {"piece": "Check the widget end to end", "done_means": "independent check passes",
         "kind": "review", "phase": 2, "needs": [1, 2], "check": True, "owns": ["qa/check/"]},
    ],
}


def _manager_script(tmp):
    path = Path(tmp) / "manager_stub.py"
    path.write_text("import json, sys\nprint(json.dumps(json.loads(sys.argv[1])))\n", encoding="utf-8")
    return path


class StubGh:
    """Stubbed GitHub PR and reviewer CLIs for the real pr_review_loop_cli adapters."""

    def __init__(self):
        self.pr = {
            "number": PR_NUMBER, "title": "Add widget", "state": "OPEN", "isDraft": False,
            "headRefOid": SHA_A, "merged": False, "mergedAt": None, "mergeCommit": None,
            "body": ("## Review signature\n\nReviewer:\nModel:\nCommit reviewed:\n"
                     "Date (PT):\nVerdict:\nSigned-off: <reviewer name>\n"),
            "author": {"login": "worker-bot"}, "comments": [], "mergeable": "MERGEABLE",
            "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
        }
        self.review_calls = []
        self.merge_calls = []
        self.edit_calls = []

    def gh(self, args, timeout=90):
        if args[:2] == ["pr", "view"]:
            return json.dumps(self.pr)
        if args[:2] == ["pr", "diff"]:
            return "diff --git a/work/widget.py b/work/widget.py\n+widget = True\n"
        raise AssertionError("unexpected gh call: %r" % (args,))

    def gh_run(self, args, timeout=120):
        if args[:3] == ["gh", "pr", "merge"]:
            self.merge_calls.append(list(args))
            self.pr.update(state="MERGED", merged=True, mergedAt="2026-12-27T15:00:00Z",
                           mergeCommit={"oid": MERGE_SHA})
            return types.SimpleNamespace(returncode=0, stdout="merged\n", stderr="")
        raise AssertionError("unexpected gh run: %r" % (args,))

    def run(self, argv, timeout=None, cwd=None, stdin_text=None, env=None):
        exe = str(argv[0]).replace("\\", "/").rsplit("/", 1)[-1].lower()
        if exe == "gh":
            if len(argv) > 2 and argv[1:3] == ["pr", "edit"]:
                self.edit_calls.append(list(argv))
                if stdin_text is not None:
                    self.pr["body"] = stdin_text
                return types.SimpleNamespace(returncode=0, stdout="", stderr="")
            return self.gh_run(argv, timeout=timeout or 120)
        model = ""
        if "--model" in argv:
            model = argv[argv.index("--model") + 1]
        elif "-m" in argv:
            model = argv[argv.index("-m") + 1]
        provider = argv[argv.index("--provider") + 1] if "--provider" in argv else ""
        self.review_calls.append({"exe": exe, "model": model, "provider": provider,
                                  "sha_expected": SHA_A, "argv": list(argv)})
        # both reviewers pass; the test checks they were asked in DeepSeek then Sonnet order
        return types.SimpleNamespace(returncode=0, stdout="Looks good here.\nREVIEW: PASS\n", stderr="")


class ZeroHumanPipelineEndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.logs = []
        self._orig_tick = O.review_gate.tick
        O.review_gate.tick = lambda *a, **k: "done"
        self.addCleanup(setattr, O.review_gate, "tick", self._orig_tick)
        self.launches = []
        orig_lookup, orig_launch = hook.lookup_head_sha, hook._launch_detached
        hook.lookup_head_sha = lambda repo, number: SHA_A

        def fake_launch(argv, cwd, log_path, timeout_s):
            Path(log_path).parent.mkdir(parents=True, exist_ok=True)
            Path(log_path).write_text("stub launch\n", encoding="utf-8")
            self.launches.append({"argv": list(argv), "cwd": cwd, "timeout_s": timeout_s})
            return {"pid": os.getpid(), "rc": None, "log": str(log_path)}

        hook._launch_detached = fake_launch
        self.addCleanup(setattr, hook, "lookup_head_sha", orig_lookup)
        self.addCleanup(setattr, hook, "_launch_detached", orig_launch)

    def _worker_result(self, stem, pr_line=True):
        d = self.root / "test-results" / ("20261227-120000-" + stem)
        d.mkdir(parents=True, exist_ok=True)
        (d / "brief.md").write_text(O.NEW_VERDICT_BRIEF_MARK + "\nVerdict: PASS required\n", encoding="utf-8")
        (d / "status.json").write_text(json.dumps({"state": "done", "device": "nuc3"}), encoding="utf-8")
        body = "Verdict: PASS\nWidget step finished and tested.\n"
        if pr_line:
            body += ("PR opened: https://github.com/SkyLanter/Hermes/pull/%d"
                     " - Add widget: end to end pipeline test\n" % PR_NUMBER)
        (d / "result.md").write_text(body, encoding="utf-8")
        (d / "done.json").write_text(json.dumps({"schema": "hermes-done/1", "status": "complete"}), encoding="utf-8")

    def test_handoff_to_plan_to_worker_to_two_reviews_then_waits_for_boss_ok(self):
        # 1. handoff writes the instruction file (no kick, no subprocess)
        code, payload = handoff.submit(self.root, goal="Add the widget end to end",
                                       done_means="PR open with green reviews",
                                       priority="normal", no_kick=True)
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])
        inbox = list((self.root / "orchestrator" / "inbox").glob("*.json"))
        self.assertEqual(len(inbox), 1)

        # 2. orchestrator plans (stub manager returns PLAN_JSON) and dispatches phase 1 briefs
        script = _manager_script(self.tmp.name)
        manager_cmd = [sys.executable, str(script), json.dumps(PLAN_JSON)]
        # ask_manager replaces {prompt_file} only when present, so pass the command as-is
        rc = O.tick_once(self.root, manager_cmd=manager_cmd, manager_timeout=30, log=self.logs.append)
        self.assertEqual(rc, 0)
        plans = list((self.root / "orchestrator" / "plans").glob("*.json"))
        self.assertEqual(len(plans), 1)
        plan = json.loads(plans[0].read_text(encoding="utf-8"))
        self.assertEqual(plan["work_id"], payload["id"])
        self.assertEqual(plan["count"], 3)
        queue = self.root / "test-queue"
        queued = sorted(p.name for p in queue.glob("*.md"))
        self.assertEqual(len(queued), 2, queued)
        self.assertTrue(all("-p1s1.md" in n or "-p1s2.md" in n for n in queued), queued)

        # 3. workers finish phase 1, then the check piece, then the plan goes done
        stems = [b["stem"] for b in plan["briefs"]]
        self._worker_result(stems[0], pr_line=True)
        self._worker_result(stems[1], pr_line=False)
        O.advance(self.root, queue, self.root / "test-results", self.logs.append)
        plan = json.loads(plans[0].read_text(encoding="utf-8"))
        self.assertTrue((queue / (stems[2] + ".md")).exists(), "check piece was not dispatched")
        self._worker_result(stems[2], pr_line=False)
        O.advance(self.root, queue, self.root / "test-results", self.logs.append)
        plan = json.loads(plans[0].read_text(encoding="utf-8"))
        self.assertEqual(plan["state"], "done")

        # the hook launched the configured zero-human review CLI for the opened PR
        hook_state_path = self.root / "orchestrator" / "review_loop_hook_state.json"
        hook_state = json.loads(hook_state_path.read_text(encoding="utf-8"))
        recs = list(hook_state["triggered"].values())
        self.assertEqual(len(recs), 1)
        rec = recs[0]
        self.assertEqual(rec["pr"], PR_NUMBER)
        self.assertEqual(rec["sha"], SHA_A)
        self.assertEqual(rec["engine"], "pr_review_loop_cli")
        self.assertIn("orchestrator/pr_review_loop_cli.py", rec["argv"])
        self.assertIn("--config", rec["argv"])
        self.assertIn("orchestrator/priority_review_workflow.json", rec["argv"])
        self.assertEqual(len(self.launches), 1)
        self.assertEqual([str(x) for x in self.launches[0]["argv"][1:3]],
                         ["orchestrator/pr_review_loop_cli.py", "tick"])

        # 4. run the real CLI tick against the stubbed PR: DeepSeek -> Sonnet -> signature -> wait for Boss OK
        stub = StubGh()
        orig_gh, orig_run = cli._gh, cli._run
        cli._gh = stub.gh
        cli._run = stub.run
        self.addCleanup(setattr, cli, "_gh", orig_gh)
        self.addCleanup(setattr, cli, "_run", orig_run)
        state_path = self.root / "state" / "pr-review-loop.json"
        rounds = []
        codes = []
        for _ in range(5):
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                codes.append(cli.main(["tick", "--repo", "SkyLanter/Hermes", "--state", str(state_path),
                                       "--prs", str(PR_NUMBER), "--config", str(WORKFLOW)]))
            res = json.loads(buf.getvalue())
            rounds.append((res["prs"][0]["stage"], res["prs"][0]["status"]))
            if res["prs"][0]["stage"] in ("done", "blocked"):
                break
        self.assertTrue(all(c in (0, 2) for c in codes), (codes, rounds))
        state = json.loads(state_path.read_text(encoding="utf-8"))
        record = state["prs"][str(PR_NUMBER)]
        self.assertEqual(record["stage"], "merge")
        self.assertEqual(record["status"], "waiting")

        # reviewer order: DeepSeek 1214 first, Sonnet 5.6 second, both on the SAME head SHA
        self.assertEqual([c["exe"] for c in stub.review_calls], ["hermes", "claude.exe"])
        self.assertEqual(stub.review_calls[0]["provider"], "custom:openkodo")
        self.assertEqual(stub.review_calls[0]["model"], "deepseek-v4.1-flash-1214")
        self.assertEqual(stub.review_calls[1]["model"], "claude-sonnet-5-6")
        self.assertEqual(record["deepseek"]["sha"], SHA_A)
        self.assertEqual(record["sonnet"]["sha"], SHA_A)
        self.assertEqual(record["deepseek"]["verdict"], "pass")
        self.assertEqual(record["sonnet"]["verdict"], "pass")

        # the review step filled the PR body's Review signature block for this head SHA
        self.assertEqual(len(stub.edit_calls), 1)
        sig = cli.engine.parse_review_signature(stub.pr["body"])
        self.assertEqual(sig.get("Commit reviewed"), SHA_A)
        self.assertEqual(sig.get("Verdict"), "PASS")
        self.assertIsNone(cli.engine.review_signature_problem(stub.pr["body"], SHA_A))

        # boss_ok is the only live policy: with no Boss OK on this SHA the PR never merges
        self.assertEqual(stub.merge_calls, [])
        self.assertFalse(stub.pr["merged"])
        self.assertEqual(record["merge"]["attempts"], 0)


if __name__ == "__main__":
    unittest.main()
