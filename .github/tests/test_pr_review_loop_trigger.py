#!/usr/bin/env python3
"""Tests for the PR review loop workflow trigger (.github/scripts/pr_review_loop_trigger.py).

Covers:
  * a new PR opened/synchronized against main is added to the loop PR list automatically
    (event PR plus the engine priority list) with DeepSeek then Opus reviewer order;
  * drafts and non-main bases are skipped, workflow_dispatch works;
  * config priority_prs / merge_policy are honored;
  * `run` defers (exit 3) when the engine CLI or reviewer CLIs are absent, and runs the
    engine tick with the right argv when they are present;
  * when orchestrator/pr_review_loop.py is present (engine PR merged), the trigger record
    drives the REAL engine through DeepSeek FAIL -> fix -> re-review -> Opus PASS -> merge
    on the same head SHA.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / ".github" / "scripts"
sys.path.insert(0, str(SCRIPTS))

import pr_review_loop_trigger as trig  # noqa: E402

SHA1 = "a1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0"
SHA2 = "b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0a1"


def pr_event(action="opened", number=99, head_sha=SHA1, base="main", draft=False, title="New feature"):
    return {
        "action": action,
        "pull_request": {
            "number": number,
            "draft": draft,
            "title": title,
            "html_url": f"https://github.com/SkyLanter/Hermes/pull/{number}",
            "base": {"ref": base},
            "head": {"sha": head_sha},
        },
    }


class EmitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def emit(self, event, extra=None, env=None):
        ev = self.dir / "event.json"
        ev.write_text(json.dumps(event), encoding="utf-8")
        out = self.dir / "trigger.json"
        argv = ["emit", "--event", str(ev), "--repo", "SkyLanter/Hermes", "--out", str(out)]
        argv += extra or []
        old = os.environ.copy()
        os.environ.pop("PR_REVIEW_LOOP_STATE", None)
        os.environ.pop("PR_REVIEW_LOOP_CONFIG", None)
        os.environ["GITHUB_EVENT_NAME"] = "pull_request" if "pull_request" in event else "workflow_dispatch"
        if env:
            os.environ.update(env)
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = trig.main(argv)
        finally:
            os.environ.clear()
            os.environ.update(old)
        return code, json.loads(out.read_text(encoding="utf-8"))

    def test_opened_new_pr_is_added_to_loop(self):
        code, rec = self.emit(pr_event(action="opened", number=99))
        self.assertEqual(code, 0)
        self.assertEqual(rec["schema"], "hermes-pr-review-loop-trigger/1")
        self.assertEqual(rec["repo"], "SkyLanter/Hermes")
        self.assertEqual(rec["action"], "opened")
        self.assertEqual(rec["pr"]["number"], 99)
        self.assertEqual(rec["pr"]["head_sha"], SHA1)
        self.assertEqual(rec["reviewers"], ["deepseek", "opus"])
        for n in (12, 13, 15, 20, 24, 25, 26, 27, 28, 99):
            self.assertIn(n, rec["prs"])
        self.assertEqual(rec["prs"], sorted(rec["prs"]))
        self.assertFalse(rec.get("skip", False))
        self.assertEqual(rec["engine"]["cli"], "orchestrator/pr_review_loop_cli.py")
        self.assertEqual(rec["engine"]["contract"], "docs/PR-REVIEW-LOOP.md")
        argv = rec["tick"]["argv"]
        self.assertIn("tick", argv)
        self.assertEqual(argv[argv.index("--repo") + 1], "SkyLanter/Hermes")
        self.assertIn("99", argv[argv.index("--prs") + 1].split(","))

    def test_synchronize_carries_new_head_sha(self):
        code, rec = self.emit(pr_event(action="synchronize", number=99, head_sha=SHA2))
        self.assertEqual(code, 0)
        self.assertEqual(rec["action"], "synchronize")
        self.assertEqual(rec["pr"]["head_sha"], SHA2)
        self.assertIn(99, rec["prs"])

    def test_reopened_and_ready_for_review_trigger(self):
        for action in ("reopened", "ready_for_review"):
            code, rec = self.emit(pr_event(action=action, number=99))
            self.assertEqual(code, 0)
            self.assertFalse(rec.get("skip", False), action)
            self.assertIn(99, rec["prs"])

    def test_draft_is_skipped(self):
        code, rec = self.emit(pr_event(draft=True, number=99))
        self.assertEqual(code, 0)
        self.assertTrue(rec["skip"])
        self.assertEqual(rec["skip_reason"], "draft")
        self.assertEqual(rec["prs"], [])

    def test_non_main_base_is_skipped(self):
        code, rec = self.emit(pr_event(base="feature", number=99))
        self.assertEqual(code, 0)
        self.assertTrue(rec["skip"])
        self.assertTrue(rec["skip_reason"].startswith("base_not_main"))

    def test_workflow_dispatch_with_pr_input(self):
        event = {"inputs": {"pr": "77"}}
        code, rec = self.emit(event)
        self.assertEqual(code, 0)
        self.assertEqual(rec["action"], "workflow_dispatch")
        self.assertEqual(rec["pr"]["number"], 77)
        self.assertIn(77, rec["prs"])
        self.assertIn("77", rec["tick"]["argv"][rec["tick"]["argv"].index("--prs") + 1].split(","))

    def test_config_priority_and_merge_policy(self):
        cfg = self.dir / "cfg.json"
        cfg.write_text(json.dumps({"priority_prs": [1, 2], "merge_policy": "auto"}), encoding="utf-8")
        code, rec = self.emit(pr_event(number=99), extra=["--config", str(cfg)])
        self.assertEqual(code, 0)
        self.assertEqual(rec["prs"], [1, 2, 99])
        self.assertEqual(rec["merge_policy"], "auto")

    def test_config_env_is_used_on_emit(self):
        cfg = self.dir / "cfg.json"
        cfg.write_text(json.dumps({"priority_prs": [4, 5], "merge_policy": "auto"}), encoding="utf-8")
        code, rec = self.emit(pr_event(number=99), env={"PR_REVIEW_LOOP_CONFIG": str(cfg)})
        self.assertEqual(code, 0)
        self.assertEqual(rec["prs"], [4, 5, 99])
        self.assertEqual(rec["merge_policy"], "auto")
        self.assertNotIn("config_warning", rec)
        argv = rec["tick"]["argv"]
        self.assertEqual(argv[argv.index("--config") + 1], str(cfg))

    def test_unreadable_config_records_warning_and_defaults(self):
        code, rec = self.emit(pr_event(number=99), env={"PR_REVIEW_LOOP_CONFIG": str(self.dir / "missing.json")})
        self.assertEqual(code, 0)
        self.assertTrue(rec["config_warning"].startswith("config_not_found:"))
        self.assertEqual(rec["merge_policy"], "boss_ok")
        self.assertIn(99, rec["prs"])
        bad = self.dir / "bad.json"
        bad.write_text("{not json", encoding="utf-8")
        code, rec = self.emit(pr_event(number=99), extra=["--config", str(bad)])
        self.assertEqual(code, 0)
        self.assertTrue(rec["config_warning"].startswith("config_unreadable:"))

    def test_dispatch_record_marks_pr_fields_unverified(self):
        code, rec = self.emit({"inputs": {"pr": "77"}})
        self.assertEqual(code, 0)
        self.assertIs(rec["pr"]["verified"], False)
        self.assertEqual(rec["pr"]["base"], "")
        self.assertIsNone(rec["pr"]["draft"])

    def test_state_env_is_used_in_tick_argv(self):
        code, rec = self.emit(pr_event(number=99), env={"PR_REVIEW_LOOP_STATE": "D:/state/loop.json"})
        self.assertEqual(code, 0)
        argv = rec["tick"]["argv"]
        self.assertEqual(argv[argv.index("--state") + 1], "D:/state/loop.json")


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.trigger = {
            "schema": "hermes-pr-review-loop-trigger/1",
            "repo": "SkyLanter/Hermes",
            "action": "opened",
            "pr": {"number": 99, "head_sha": SHA1},
            "prs": [12, 99],
            "reviewers": ["deepseek", "opus"],
            "tick": {"prs": [12, 99], "state": str(self.dir / "state.json"), "config": ""},
        }
        self.trig_path = self.dir / "trigger.json"
        self.trig_path.write_text(json.dumps(self.trigger), encoding="utf-8")

    def run_cmd(self, repo_root, path_env=None):
        out = self.dir / "result.json"
        argv = ["run", "--trigger", str(self.trig_path), "--out", str(out), "--repo-root", str(repo_root)]
        old_path = os.environ.get("PATH", "")
        old_state = os.environ.pop("PR_REVIEW_LOOP_STATE", None)
        old_cfg = os.environ.pop("PR_REVIEW_LOOP_CONFIG", None)
        if path_env is not None:
            os.environ["PATH"] = path_env
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                code = trig.main(argv)
        finally:
            os.environ["PATH"] = old_path
            if old_state is not None:
                os.environ["PR_REVIEW_LOOP_STATE"] = old_state
            if old_cfg is not None:
                os.environ["PR_REVIEW_LOOP_CONFIG"] = old_cfg
        return code, json.loads(out.read_text(encoding="utf-8"))

    def test_deferred_when_engine_cli_missing(self):
        code, res = self.run_cmd(self.dir)
        self.assertEqual(code, 3)
        self.assertEqual(res["status"], "deferred")
        self.assertEqual(res["reason"], "engine_cli_missing")
        self.assertFalse(res["ran"])

    def test_deferred_when_reviewer_clis_missing(self):
        root = self.dir / "repo"
        (root / "orchestrator").mkdir(parents=True)
        (root / "orchestrator" / "pr_review_loop_cli.py").write_text("print('{}')\n", encoding="utf-8")
        empty_bin = self.dir / "emptybin"
        empty_bin.mkdir()
        code, res = self.run_cmd(root, path_env=str(empty_bin))
        self.assertEqual(code, 3)
        self.assertEqual(res["status"], "deferred")
        self.assertTrue(res["reason"].endswith("_missing:hermes") or "_missing" in res["reason"], res)
        self.assertFalse(res["ran"])

    def test_runs_engine_tick_with_event_pr_in_argv(self):
        root = self.dir / "repo"
        (root / "orchestrator").mkdir(parents=True)
        fake_engine = (
            "import json, sys\n"
            "print(json.dumps({'ok': True, 'argv': sys.argv[1:], 'prs': []}))\n"
        )
        (root / "orchestrator" / "pr_review_loop_cli.py").write_text(fake_engine, encoding="utf-8")
        bin_dir = self.dir / "bin"
        bin_dir.mkdir()
        for name in ("gh", "hermes", "claude"):
            stub = bin_dir / name
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
            for ext in (".cmd", ".exe"):
                (bin_dir / (name + ext)).write_text("@echo off\r\n", encoding="utf-8")
        code, res = self.run_cmd(root, path_env=str(bin_dir))
        self.assertEqual(code, 0)
        self.assertTrue(res["ran"])
        self.assertEqual(res["exit_code"], 0)
        prs_arg = res["tick"]["argv"][res["tick"]["argv"].index("--prs") + 1]
        self.assertEqual(prs_arg, "12,99")

    def _make_fake_tree(self, bin_dir):
        root = self.dir / "repo"
        (root / "orchestrator").mkdir(parents=True)
        fake_engine = (
            "import json, sys\n"
            "print(json.dumps({'ok': True, 'argv': sys.argv[1:], 'prs': []}))\n"
        )
        (root / "orchestrator" / "pr_review_loop_cli.py").write_text(fake_engine, encoding="utf-8")
        bin_dir.mkdir()
        for name in ("gh", "hermes", "claude"):
            stub = bin_dir / name
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
            for ext in (".cmd", ".exe"):
                (bin_dir / (name + ext)).write_text("@echo off\r\n", encoding="utf-8")
        return root

    def _dispatch_trigger(self):
        self.trigger.update(event="workflow_dispatch",
                            pr={"number": 77, "head_sha": "", "base": "", "draft": None, "verified": False})
        self.trig_path.write_text(json.dumps(self.trigger), encoding="utf-8")

    def test_host_config_priority_wins_over_emit_snapshot(self):
        root = self._make_fake_tree(self.dir / "bin")
        cfg = self.dir / "host-cfg.json"
        cfg.write_text(json.dumps({"priority_prs": [4, 5], "merge_policy": "auto"}), encoding="utf-8")
        # Trigger record as if emit ran where the config was unreadable: default list + event PR.
        self.trigger["tick"]["config"] = str(cfg)
        self.trigger["config_warning"] = "config_not_found:" + str(cfg)
        self.trig_path.write_text(json.dumps(self.trigger), encoding="utf-8")
        code, res = self.run_cmd(root, path_env=str(self.dir / "bin"))
        self.assertEqual(code, 0)
        self.assertTrue(res["ran"])
        prs_arg = res["tick"]["argv"][res["tick"]["argv"].index("--prs") + 1]
        self.assertEqual(prs_arg, "4,5,99")

    def test_unreadable_host_config_keeps_trigger_prs_and_warns(self):
        root = self._make_fake_tree(self.dir / "bin")
        self.trigger["tick"]["config"] = str(self.dir / "nope.json")
        self.trig_path.write_text(json.dumps(self.trigger), encoding="utf-8")
        code, res = self.run_cmd(root, path_env=str(self.dir / "bin"))
        self.assertEqual(code, 0)
        self.assertTrue(res["ran"])
        self.assertTrue(res["config_warning"].startswith("config_not_found:"))
        prs_arg = res["tick"]["argv"][res["tick"]["argv"].index("--prs") + 1]
        self.assertEqual(prs_arg, "12,99")

    def test_dispatch_ineligible_pr_is_skipped_before_tick(self):
        self._dispatch_trigger()
        old = trig._gh_pr_view
        self.addCleanup(setattr, trig, "_gh_pr_view", old)
        cases = [
            ({"state": "OPEN", "isDraft": True, "baseRefName": "main", "headRefOid": SHA1}, "draft"),
            ({"state": "OPEN", "isDraft": False, "baseRefName": "feature", "headRefOid": SHA1}, "base_not_main:feature"),
            ({"state": "CLOSED", "isDraft": False, "baseRefName": "main", "headRefOid": SHA1}, "pr_not_open:CLOSED"),
            (None, "pr_lookup_failed"),
        ]
        for info, reason in cases:
            trig._gh_pr_view = lambda repo, number, _info=info: _info
            code, res = self.run_cmd(self.dir)
            self.assertEqual(code, 0, reason)
            self.assertEqual(res["status"], "skipped", reason)
            self.assertEqual(res["reason"], reason)
            self.assertFalse(res["ran"], reason)

    def test_dispatch_eligible_pr_is_verified_then_runs(self):
        root = self._make_fake_tree(self.dir / "bin")
        self._dispatch_trigger()
        old = trig._gh_pr_view
        self.addCleanup(setattr, trig, "_gh_pr_view", old)
        trig._gh_pr_view = lambda repo, number: {"number": number, "state": "OPEN", "isDraft": False,
                                                  "baseRefName": "main", "headRefOid": SHA2,
                                                  "title": "t", "url": "u"}
        code, res = self.run_cmd(root, path_env=str(self.dir / "bin"))
        self.assertEqual(code, 0)
        self.assertTrue(res["ran"])
        self.assertEqual(res["pr"], 77)

    def test_skip_trigger_is_noop(self):
        self.trigger.update(skip=True, skip_reason="draft", prs=[])
        self.trig_path.write_text(json.dumps(self.trigger), encoding="utf-8")
        code, res = self.run_cmd(self.dir)
        self.assertEqual(code, 0)
        self.assertEqual(res["status"], "skipped")
        self.assertFalse(res["ran"])


@unittest.skipUnless(
    (REPO / "orchestrator" / "pr_review_loop.py").is_file(),
    "loop engine (orchestrator/pr_review_loop.py) is not merged into this tree yet",
)
class RealEngineIntegrationTests(unittest.TestCase):
    """Trigger record -> real engine tick: DeepSeek FAIL, fix, re-review, Opus PASS, merge."""

    def _load_engine(self):
        orch = str(REPO / "orchestrator")
        if orch not in sys.path:
            sys.path.insert(0, orch)
        spec = importlib.util.spec_from_file_location("pr_review_loop_real", REPO / "orchestrator" / "pr_review_loop.py")
        mod = importlib.util.module_from_spec(spec)
        sys.modules["pr_review_loop_real"] = mod
        spec.loader.exec_module(mod)
        return mod

    def test_new_pr_routed_through_both_reviewers_then_merged(self):
        engine = self._load_engine()
        events = []

        class FakeAdapters:
            def __init__(self):
                self.head = SHA1
                self.merged = False

            def get_pr(self, number):
                return {
                    "number": number, "title": "new feature", "state": "OPEN", "isDraft": False,
                    "headRefOid": self.head, "merged": self.merged, "mergedAt": None,
                    "checks": [{"name": "ci", "conclusion": "SUCCESS"}],
                    "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                    "boss_ok": True, "boss_ok_sha": self.head,
                    "mergeable": True, "mergeStateStatus": "CLEAN",
                }

            def _sig(self, reviewer, sha):
                return {"reviewer": reviewer, "model": engine.review_chain.REVIEWER_MODELS[reviewer],
                        "commit": sha, "date": "2026-12-28 00:30 PT", "verdict": "PASS",
                        "signed_off": reviewer}

            def review(self, reviewer, number, sha, pr):
                events.append(("review", reviewer, sha))
                if reviewer == "deepseek-1214" and sha == SHA1:
                    return {"verdict": "fail", "sha": sha, "detail": "fix the bug", "why": "fix the bug"}
                return {"verdict": "pass", "sha": sha, "signature": self._sig(reviewer, sha),
                        "detail": "ok", "why": ""}

            def fix(self, reviewer, number, sha, notes, pr):
                events.append(("fix", reviewer, sha))
                self.head = SHA2
                return {"pushed": True, "new_sha": SHA2, "error": ""}

            def merge(self, number, sha, pr):
                events.append(("merge", number, sha))
                self.merged = True
                return {"merged": True, "merge_sha": sha}

            def report(self, payload):
                events.append(("report", payload["event"], payload["number"]))

        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "state.json"
            adapters = FakeAdapters()
            loop = engine.PrReviewLoop(
                state_path,
                adapters,
                {"repo": "SkyLanter/Hermes", "merge_policy": "boss_ok", "require_checks": True},
            )
            # The trigger record lists PR 99 automatically; run it through the engine.
            trigger = trig.build_trigger(pr_event(number=99), "SkyLanter/Hermes", list(trig.DEFAULT_PRIORITY), "auto")
            self.assertIn(99, trigger["prs"])
            target = [99]
            for _ in range(10):
                res = loop.tick(target)
                summary = res["prs"][0]
                if summary["stage"] == "done":
                    break
            self.assertEqual(summary["stage"], "done")
            self.assertEqual(summary["status"], "done")
            # DeepSeek 1214 reviewed SHA1 (fail), fix pushed SHA2, DeepSeek 1214 re-reviewed SHA2,
            # then Sonnet 5.6 on the same SHA2.
            reviews = [e for e in events if e[0] == "review"]
            self.assertEqual(reviews, [("review", "deepseek-1214", SHA1), ("review", "deepseek-1214", SHA2),
                                       ("review", "sonnet-5.6", SHA2)])
            fixes = [e for e in events if e[0] == "fix"]
            self.assertEqual(fixes, [("fix", "deepseek-1214", SHA1)])
            merges = [e for e in events if e[0] == "merge"]
            self.assertEqual(merges, [("merge", 99, SHA2)])
            # Merge happened after the Sonnet 5.6 pass on the same head SHA, with Boss OK.
            idx_sonnet = events.index(("review", "sonnet-5.6", SHA2))
            idx_merge = events.index(("merge", 99, SHA2))
            self.assertLess(idx_sonnet, idx_merge)

    def test_boss_ok_policy_waits_before_merge(self):
        engine = self._load_engine()

        class NoBossOkAdapters:
            def get_pr(self, number):
                return {
                    "number": number, "title": "t", "state": "OPEN", "isDraft": False,
                    "headRefOid": SHA1, "merged": False, "mergedAt": None,
                    "checks": [{"name": "ci", "conclusion": "SUCCESS"}],
                    "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN",
                    "boss_ok": False, "boss_ok_sha": "",
                }

            def review(self, reviewer, number, sha, pr):
                sig = {"reviewer": reviewer, "model": engine.review_chain.REVIEWER_MODELS[reviewer],
                       "commit": sha, "date": "2026-12-28 00:30 PT", "verdict": "PASS",
                       "signed_off": reviewer}
                return {"verdict": "pass", "sha": sha, "signature": sig, "detail": "ok", "why": ""}

            def fix(self, reviewer, number, sha, notes, pr):
                return {"pushed": False, "new_sha": sha, "error": "unused"}

            def merge(self, number, sha, pr):
                raise AssertionError("merge must not be called without Boss OK")

            def report(self, payload):
                pass

        with tempfile.TemporaryDirectory() as tmp:
            loop = engine.PrReviewLoop(
                Path(tmp) / "state.json", NoBossOkAdapters(),
                {"repo": "SkyLanter/Hermes", "merge_policy": "boss_ok", "require_checks": True},
            )
            summary = None
            for _ in range(6):
                summary = loop.tick([99])["prs"][0]
                if summary["stage"] == "merge" and summary["status"] == "waiting":
                    break
            self.assertEqual(summary["stage"], "merge")
            self.assertEqual(summary["status"], "waiting")


if __name__ == "__main__":
    unittest.main()
