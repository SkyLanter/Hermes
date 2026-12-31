#!/usr/bin/env python3
"""End-to-end checks for the zero-human-step pipeline (orchestrator/full_pipeline.py).

Run: python -m unittest tests.test_full_pipeline_e2e -v

Offline and deterministic: a fake clock, temp dirs, scripted adapters for the
engine, and a fake command runner behind the real adapters and CLI.
"""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
sys.path.insert(0, str(ORCH_DIR))

import full_pipeline as fp  # noqa: E402
import full_pipeline_cli as cli  # noqa: E402
import pr_review_loop_cli  # noqa: E402
import reviewers  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40
MERGE_SHA = "e" * 40
DS, SN = fp.DEEPSEEK, fp.SONNET
HANDOFF = {"id": "job1", "goal": "add the widget"}
HAPPY = ["planned", "dispatched", "worker_running", "pr_opened", "deepseek_review",
         "sonnet_review", "merge", "done"]


class Crash(BaseException):
    """Stands in for a killed process: the engine must not catch it."""


class Fake(fp.Adapters):
    """Scripted adapters. Queues are consumed first, then the default is the good outcome."""

    def __init__(self):
        self.now = 1000.0
        self.head = SHA_A
        self.next_heads = [SHA_B, SHA_C, SHA_D]
        self.boss_ok = True
        self.boss_sha = None
        self.draft = False
        self.checks = [{"name": "ci", "conclusion": "SUCCESS"}]
        self.merged = False
        self.plans, self.keys, self.reviewed, self.fixes, self.merges = [], {}, [], [], []
        self.dispatches, self.reports, self.alerts = [], [], []
        self.worker_q, self.review_q, self.fix_q, self.merge_q = [], {DS: [], SN: []}, [], []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def plan(self, handoff):
        self.plans.append(handoff)
        return {"goal": handoff["goal"]}

    def dispatch(self, plan):
        self.dispatches.append(plan["dispatch_key"])
        return self.keys.setdefault(plan["dispatch_key"], f"W-{len(self.keys) + 1}")

    def worker_status(self, work_id):
        return self.worker_q.pop(0) if self.worker_q else {"state": "done", "result": "Verdict: PASS"}

    def ensure_pr(self, work_id):
        return {"number": 7, "headRefOid": self.head, "url": "https://example.invalid/pull/7"}

    def get_pr(self, number):
        return {"number": number, "state": "MERGED" if self.merged else "OPEN", "isDraft": self.draft,
                "headRefOid": self.head, "merged": self.merged,
                "merge_commit": MERGE_SHA if self.merged else "", "checks": self.checks,
                "boss_ok": self.boss_ok, "boss_ok_sha": self.boss_sha or self.head}

    def review(self, reviewer, sha, diff):
        self.reviewed.append((reviewer, sha))
        item = self.review_q[reviewer].pop(0) if self.review_q[reviewer] else "PASS"
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, dict):
            return item
        return {"verdict": item, "valid": item in ("PASS", "FAIL"), "reviewed_sha": sha,
                "findings": "1. broken" if item == "FAIL" else "none"}

    def fix(self, reviewer, findings, sha):
        self.fixes.append((reviewer, sha))
        if self.fix_q:
            item = self.fix_q.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item
        self.head = self.next_heads.pop(0)
        return self.head

    def merge(self, pr, sha):
        self.merges.append(sha)
        if self.merge_q:
            item = self.merge_q.pop(0)
            if isinstance(item, BaseException):
                raise item
            self.merged = True
            return item
        self.merged = True
        return MERGE_SHA

    def report(self, event, rec):
        self.reports.append((event, rec["stage"]))

    def alert(self, rec, reason):
        self.alerts.append(reason)


class EngineBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state.json"
        self.fake = Fake()

    def make(self, **config):
        return fp.FullPipeline(self.state, self.fake, dict(HANDOFF), config)

    def run_pipe(self, pipe=None, steps=200):
        return (pipe or self.make()).run_until_done(steps, sleep=self.fake.sleep, poll_s=60)

    def step_to(self, stage, pipe):
        for _ in range(100):
            if pipe.tick()["stage"] == stage:
                return
        self.fail(f"never reached {stage}")

    def saved(self):
        return json.loads(self.state.read_text(encoding="utf-8"))

    def stages(self):
        return [h["to"] for h in self.saved()["history"]]


class ChainTests(EngineBase):
    def test_happy_path_exact_stage_order_and_same_sha(self):
        result = self.run_pipe()
        self.assertEqual(result["stage"], "done")
        self.assertEqual(self.stages(), HAPPY)
        self.assertEqual(self.fake.reviewed, [(DS, SHA_A), (SN, SHA_A)])
        self.assertEqual(self.fake.merges, [SHA_A])
        self.assertEqual(result["merged_sha"], MERGE_SHA)
        self.assertEqual([stage for _, stage in self.fake.reports], HAPPY)
        self.assertEqual(len(self.saved()["report_lines"]), len(HAPPY))

    def test_deepseek_fail_is_fixed_then_both_pass_on_new_sha(self):
        self.fake.review_q[DS] = ["FAIL"]
        self.assertEqual(self.run_pipe()["stage"], "done")
        self.assertEqual(self.fake.fixes, [(DS, SHA_A)])
        self.assertEqual(self.fake.reviewed, [(DS, SHA_A), (DS, SHA_B), (SN, SHA_B)])
        self.assertEqual(self.fake.merges, [SHA_B])
        self.assertIn("deepseek_fix", self.stages())

    def test_sonnet_fail_reruns_both_reviewers_from_deepseek(self):
        self.fake.review_q[SN] = ["FAIL"]
        self.assertEqual(self.run_pipe()["stage"], "done")
        self.assertEqual(self.fake.fixes, [(SN, SHA_A)])
        self.assertEqual(self.fake.reviewed, [(DS, SHA_A), (SN, SHA_A), (DS, SHA_B), (SN, SHA_B)])
        self.assertEqual(self.fake.merges, [SHA_B])

    def test_pass_naming_an_old_sha_is_rejected(self):
        self.fake.head = SHA_B
        self.fake.review_q[DS] = [{"verdict": "PASS", "valid": True, "reviewed_sha": SHA_A}]
        pipe = self.make()
        self.step_to("deepseek_review", pipe)
        result = pipe.tick()
        self.assertEqual(result["stage"], "deepseek_review")
        self.assertIn("stale verdict", result["step"]["detail"])
        self.assertEqual(self.run_pipe(pipe)["stage"], "done")
        self.assertEqual(self.fake.reviewed, [(DS, SHA_B), (DS, SHA_B), (SN, SHA_B)])

    def test_new_commit_voids_an_earlier_pass(self):
        pipe = self.make()
        self.step_to("sonnet_review", pipe)
        self.fake.head = SHA_B
        self.assertEqual(self.run_pipe(pipe)["stage"], "done")
        self.assertEqual(self.fake.reviewed, [(DS, SHA_A), (DS, SHA_B), (SN, SHA_B)])
        self.assertEqual(self.fake.merges, [SHA_B])

    def test_merge_stage_with_passes_for_another_sha_goes_back_to_review(self):
        pipe = self.make()
        self.step_to("merge", pipe)
        rec = self.saved()
        rec["head_sha"] = self.fake.head = SHA_B
        self.state.write_text(json.dumps(rec), encoding="utf-8")
        result = pipe.tick()
        self.assertEqual(result["stage"], "deepseek_review")
        self.assertEqual(self.fake.merges, [])


class WorkerTests(EngineBase):
    def test_blocked_then_crashed_worker_is_replanned_and_succeeds(self):
        self.fake.worker_q = [{"state": "blocked", "result": "disk full"}, {"state": "crashed"}]
        result = self.run_pipe()
        self.assertEqual(result["stage"], "done")
        self.assertEqual(result["worker_attempts"], 3)
        self.assertEqual(self.fake.dispatches, ["job1-a1", "job1-a2", "job1-a3"])
        self.assertIn("disk full", self.fake.plans[1]["previous_failure"])

    def test_over_the_retry_limit_blocks_with_reason_report_and_alert(self):
        self.fake.worker_q = [{"state": "failed", "result": "boom"}] * 3
        result = self.run_pipe()
        self.assertEqual(result["stage"], "blocked")
        self.assertIn("limit 3", result["blocked_reason"])
        self.assertIn("boom", result["blocked_reason"])
        self.assertIn(("blocked", "blocked"), self.fake.reports)
        self.assertEqual(len(self.fake.alerts), 1)
        self.make().tick()
        self.assertEqual(len(self.fake.alerts), 1)

    def test_worker_timeout_is_retried_then_blocked(self):
        self.fake.worker_q = [{"state": "running"}] * 50
        result = self.run_pipe(self.make(worker_timeout_s=100))
        self.assertEqual(result["stage"], "blocked")
        self.assertIn("timeout", result["blocked_reason"])
        self.assertEqual(len(self.fake.dispatches), 3)

    def test_cooldown_holds_the_replan(self):
        self.fake.worker_q = [{"state": "failed"}]
        pipe = self.make(worker_cooldown_s=500)
        self.step_to("worker_running", pipe)
        self.assertEqual(pipe.tick()["stage"], "handoff")
        self.assertEqual(pipe.tick()["wait_reason"], "worker retry cooldown")
        self.assertEqual(len(self.fake.plans), 1)
        self.fake.now += 501
        self.assertEqual(pipe.tick()["stage"], "planned")


class FixTests(EngineBase):
    def test_fix_rounds_exhausted_blocks_without_merge(self):
        self.fake.review_q[DS] = ["FAIL"] * 3
        result = self.run_pipe(self.make(max_fix_rounds=2))
        self.assertEqual(result["stage"], "blocked")
        self.assertIn("fix rounds exhausted", result["blocked_reason"])
        self.assertEqual(len(self.fake.fixes), 2)
        self.assertEqual(self.fake.merges, [])

    def test_fix_that_pushes_nothing_is_bounded(self):
        self.fake.review_q[DS] = ["FAIL"]
        self.fake.fix_q = [{}, {}, {}, {}]
        result = self.run_pipe(self.make(max_fix_rounds=2))
        self.assertEqual(result["stage"], "blocked")
        self.assertEqual(result["fix_rounds"], 2)
        self.assertEqual(len(self.fake.fixes), 2)
        self.assertEqual(self.fake.merges, [])

    def test_fix_adapter_error_retries_the_same_round(self):
        self.fake.review_q[DS] = ["FAIL"]
        self.fake.fix_q = [RuntimeError("plan file unreadable")]
        result = self.run_pipe()
        self.assertEqual(result["stage"], "done")
        self.assertEqual(result["fix_rounds"], 1)
        self.assertEqual(len(self.fake.fixes), 2)

    def test_worker_timeout_cancels_the_old_job(self):
        cancelled = []
        self.fake.cancel = cancelled.append
        self.fake.worker_q = [{"state": "running", "result": ""}] * 8
        pipe = self.make()
        result = pipe.run_until_done(60, sleep=self.fake.sleep, poll_s=1000)
        self.assertEqual(result["stage"], "done")
        self.assertEqual(cancelled[0], "W-1")

    def test_asynchronous_fix_counts_one_round(self):
        self.fake.review_q[DS] = ["FAIL"]
        self.fake.fix_q = [{"pending": True}, {"pending": True}]
        result = self.run_pipe()
        self.assertEqual(result["stage"], "done")
        self.assertEqual(result["fix_rounds"], 1)
        self.assertEqual(len(self.fake.fixes), 3)


class BadDataTests(EngineBase):
    def test_get_pr_without_a_head_sha_is_bounded(self):
        pipe = self.make()
        self.step_to("deepseek_review", pipe)
        self.fake.get_pr = lambda number: {"state": "OPEN"}
        result = self.run_pipe(pipe)
        self.assertEqual(result["stage"], "blocked")
        self.assertIn("get_pr failed 5 times", result["blocked_reason"])

    def test_worker_that_never_yields_a_pr_is_redispatched_then_blocked(self):
        self.fake.ensure_pr = lambda work_id: {}
        result = self.run_pipe()
        self.assertEqual(result["stage"], "blocked")
        self.assertIn("without a usable PR", result["blocked_reason"])
        self.assertEqual(len(self.fake.dispatches), 3)


class ReviewerErrorTests(EngineBase):
    def test_error_and_invalid_are_retried_never_passed(self):
        self.fake.review_q[DS] = ["ERROR", "INVALID"]
        self.assertEqual(self.run_pipe()["stage"], "done")
        self.assertEqual(self.fake.reviewed, [(DS, SHA_A)] * 3 + [(SN, SHA_A)])

    def test_unreachable_or_malformed_reviewer_blocks_without_merge(self):
        unbacked = {"verdict": "PASS", "valid": False, "reviewed_sha": SHA_A}
        self.fake.review_q[SN] = [RuntimeError("unreachable"), "ERROR", unbacked]
        result = self.run_pipe()
        self.assertEqual(result["stage"], "blocked")
        self.assertIn(SN, result["blocked_reason"])
        self.assertEqual(self.fake.merges, [])


class MergePolicyTests(EngineBase):
    def test_boss_ok_policy_waits_for_boss_then_merges(self):
        self.fake.boss_ok = False
        pipe = self.make()
        result = self.run_pipe(pipe)
        self.assertEqual((result["stage"], result["wait_reason"]), ("merge", fp.WAIT_BOSS))
        self.assertEqual(self.fake.merges, [])
        self.fake.boss_ok = True
        self.assertEqual(self.run_pipe(pipe)["stage"], "done")

    def test_boss_ok_for_an_old_sha_does_not_count(self):
        self.fake.boss_sha = SHA_D
        self.assertEqual(self.run_pipe()["wait_reason"], fp.WAIT_BOSS)
        self.assertEqual(self.fake.merges, [])

    def test_auto_without_boss_authorization_blocks(self):
        for value in (False, "yes", 1):
            with self.subTest(value=value):
                self.fake = Fake()
                if self.state.exists():
                    self.state.unlink()
                result = self.run_pipe(self.make(merge_policy="auto", boss_authorized=value))
                self.assertEqual(result["stage"], "blocked")
                self.assertIn("authorization", result["blocked_reason"])
                self.assertEqual(self.fake.merges, [])

    def test_auto_with_boss_authorization_merges(self):
        self.fake.boss_ok = False
        result = self.run_pipe(self.make(merge_policy="auto", boss_authorized=True))
        self.assertEqual(result["stage"], "done")
        self.assertEqual(self.fake.merges, [SHA_A])

    def test_unknown_policy_is_refused(self):
        with self.assertRaises(ValueError):
            self.make(merge_policy="yolo")

    def test_draft_and_pending_checks_wait(self):
        self.fake.draft = True
        pipe = self.make()
        self.assertEqual(self.run_pipe(pipe, 20)["wait_reason"], "PR is draft")
        self.fake.draft = False
        self.fake.checks = [{"name": "ci", "conclusion": "PENDING"}]
        self.assertEqual(self.run_pipe(pipe, 3)["wait_reason"], "checks not green")
        self.assertEqual(self.fake.merges, [])

    def test_failed_check_is_sent_back_for_a_fix(self):
        self.fake.checks = [{"name": "ci", "conclusion": "FAILURE"}]
        pipe = self.make()
        self.step_to("sonnet_fix", pipe)
        self.fake.checks = [{"name": "ci", "conclusion": "SUCCESS"}]
        self.assertEqual(self.run_pipe(pipe)["stage"], "done")
        self.assertEqual(self.fake.fixes, [("ci-checks", SHA_A)])
        self.assertEqual(self.fake.merges, [SHA_B])

    def test_merge_error_is_retried(self):
        self.fake.merge_q = [RuntimeError("502")]
        self.assertEqual(self.run_pipe()["stage"], "done")
        self.assertEqual(self.fake.merges, [SHA_A, SHA_A])

    def test_merged_sha_mismatch_blocks(self):
        self.fake.merge_q = [SHA_D]
        result = self.run_pipe()
        self.assertEqual(result["stage"], "blocked")
        self.assertIn("mismatch", result["blocked_reason"])


class DurabilityTests(EngineBase):
    def test_resume_after_dispatch_does_not_repeat_plan_or_dispatch(self):
        self.step_to("dispatched", self.make())
        self.assertEqual(self.run_pipe()["stage"], "done")
        self.assertEqual(len(self.fake.plans), 1)
        self.assertEqual(self.fake.dispatches, ["job1-a1"])

    def test_resume_after_deepseek_pass_does_not_review_it_again(self):
        self.step_to("sonnet_review", self.make())
        self.assertEqual(self.run_pipe()["stage"], "done")
        self.assertEqual(self.fake.reviewed, [(DS, SHA_A), (SN, SHA_A)])

    def test_crash_during_dispatch_resends_the_same_key(self):
        original = self.fake.dispatch

        def dies(plan):
            original(plan)
            raise Crash()

        self.fake.dispatch = dies
        pipe = self.make()
        pipe.tick()
        with self.assertRaises(Crash):
            pipe.tick()
        self.fake.dispatch = original
        result = self.run_pipe()
        self.assertEqual(result["stage"], "done")
        self.assertEqual(self.fake.dispatches, ["job1-a1", "job1-a1"])
        self.assertEqual(result["work_id"], "W-1")

    def test_fresh_lock_is_busy_and_stale_lock_is_taken_over(self):
        lock = Path(str(self.state) + ".lock")
        lock.write_text(json.dumps({"pid": 1, "at": self.fake.now}), encoding="utf-8")
        pipe = self.make()
        self.assertEqual(pipe.tick()["step"]["event"], "busy")
        self.assertEqual(self.fake.plans, [])
        self.fake.now += fp.DEFAULT_CONFIG["lock_stale_s"] + 1
        self.assertEqual(pipe.tick()["stage"], "planned")

    def test_overlapping_tick_does_not_duplicate_a_review(self):
        seen = []

        def overlapping(reviewer, sha, diff):
            seen.append(self.make().tick()["step"]["event"])
            return {"verdict": "PASS", "valid": True, "reviewed_sha": sha}

        self.fake.review = overlapping
        self.assertEqual(self.run_pipe()["stage"], "done")
        self.assertEqual(seen, ["busy", "busy"])

    def test_ticks_after_done_do_nothing(self):
        self.run_pipe()
        calls = (len(self.fake.plans), len(self.fake.reviewed), len(self.fake.merges), len(self.fake.reports))
        self.make().tick()
        self.make().tick()
        self.assertEqual((len(self.fake.plans), len(self.fake.reviewed), len(self.fake.merges),
                          len(self.fake.reports)), calls)

    def test_state_of_another_handoff_is_refused(self):
        self.make().tick()
        with self.assertRaises(fp.StateError):
            fp.FullPipeline(self.state, self.fake, {"id": "job2", "goal": "other"})

    def test_step_cap(self):
        self.assertTrue(self.make().run_until_done(2)["step_cap"])


class Done:
    def __init__(self, stdout="", returncode=0):
        self.stdout = stdout.encode("utf-8")
        self.stderr = b""
        self.returncode = returncode


class World:
    """Fake handoff.py, git, gh, hermes and claude behind the real adapter code."""

    def __init__(self, orch_root):
        self.orch_root = Path(orch_root)
        self.head = SHA_A
        self.boss_ok = True
        self.pr_open = False
        self.merged = False
        self.verdicts = {"hermes": [], "claude": []}
        self.calls = []
        self.jobs = {}

    def __call__(self, argv, input=None, capture_output=True, timeout=None, cwd=None):
        argv = [str(a) for a in argv]
        self.calls.append(argv)
        if len(argv) > 1 and argv[1].endswith("handoff.py"):
            return self.handoff(argv)
        if argv[0] == "git":
            return Done("" if "fetch" in argv else "diff --git a/x b/x\n+1\n")
        if argv[0] == "gh":
            return self.gh(argv)
        if argv[1] == "chat":
            prompt = Path(argv[argv.index("--query-file") + 1]).read_text(encoding="utf-8")
            return self.verdict("hermes", prompt)
        return self.verdict("claude", input.decode("utf-8"))

    def handoff(self, argv):
        key = next(a.split("=", 1)[1] for a in argv if a.startswith("--idem-key="))
        if key not in self.jobs:
            self.jobs[key] = f"W-{len(self.jobs) + 1}"
            plans = self.orch_root / "orchestrator" / "plans"
            plans.mkdir(parents=True, exist_ok=True)
            (plans / f"{self.jobs[key]}.json").write_text(json.dumps({"state": "done"}), encoding="utf-8")
            if "-fix" in key:
                self.head = SHA_B
        return Done(json.dumps({"ok": True, "id": self.jobs[key]}))

    def gh(self, argv):
        action = argv[2]
        if action == "list":
            rows = [{"number": 7, "headRefOid": self.head, "url": "u"}] if self.pr_open else []
            return Done(json.dumps(rows))
        if action == "create":
            self.pr_open = True
            return Done("")
        if action == "merge":
            self.merged = argv[argv.index("--match-head-commit") + 1] == self.head
            return Done("", 0 if self.merged else 1)
        comments = [{"author": {"login": "someone-else"}, "body": f"Boss-OK: {self.head}"}]
        if self.boss_ok:
            comments.append({"author": {"login": "SkyLanter"}, "body": f"Boss-OK: {self.head}"})
        return Done(json.dumps({
            "number": 7, "state": "MERGED" if self.merged else "OPEN", "isDraft": False,
            "headRefOid": self.head, "mergedAt": "2026-12-27T00:00:00Z" if self.merged else None,
            "mergeCommit": {"oid": MERGE_SHA} if self.merged else None, "body": "",
            "author": {"login": "bot"}, "comments": comments,
            "statusCheckRollup": [{"name": "ci", "status": "COMPLETED", "conclusion": "SUCCESS"}]}))

    def verdict(self, who, prompt):
        sha = re.search(r"^HEAD SHA: ([0-9a-f]{40})$", prompt, re.M).group(1)
        word = self.verdicts[who].pop(0) if self.verdicts[who] else "PASS"
        findings = "none" if word == "PASS" else "1. broken"
        return Done(f"REVIEWED-SHA: {sha}\nVERDICT: {word}\nFINDINGS: {findings}\n")


class CliBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.handoff = self.tmp / "handoff.json"
        self.handoff.write_text(json.dumps(HANDOFF), encoding="utf-8")
        self.world = World(self.tmp / "orch")

    def args(self, *extra):
        return ["--handoff", str(self.handoff), "--state", str(self.tmp / "state.json"),
                "--repo-path", str(self.tmp), "--orch-root", str(self.tmp / "orch"),
                "--poll-seconds", "0", *extra]

    def run_cli(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(argv, runner=self.world, which=lambda name: "C:/fake/bin/" + name,
                            exists=lambda p: True, sleep=lambda s: None, clock=lambda: 1000.0)
        text = out.getvalue()
        return code, json.loads(text) if text.strip().startswith("{") else {}

    def count(self, *words):
        return sum(1 for argv in self.world.calls if all(w in argv for w in words))


class CliTests(CliBase):
    def test_full_chain_through_real_adapters(self):
        code, out = self.run_cli(self.args())
        self.assertEqual((code, out["stage"], out["merged_sha"]), (0, "done", MERGE_SHA))
        self.assertEqual(self.count("gh", "create"), 1)
        self.assertEqual(self.count("gh", "merge", SHA_A), 1)
        self.assertTrue((self.tmp / "state.json.reports.jsonl").exists())

    def test_fail_dispatches_a_fix_job_and_rereviews_the_new_sha(self):
        self.world.verdicts["claude"] = ["FAIL"]
        code, out = self.run_cli(self.args())
        self.assertEqual((code, out["head_sha"]), (0, SHA_B))
        self.assertEqual(sorted(self.world.jobs), ["job1-a1", f"job1-fix1-{SHA_A[:12]}"])
        self.assertEqual(self.count("chat"), 2)
        self.assertEqual(self.count("claude-sonnet-5-6"), 2)

    def test_without_boss_ok_exit_3_even_if_someone_else_wrote_one(self):
        self.world.boss_ok = False
        code, out = self.run_cli(self.args())
        self.assertEqual((code, out["stage"]), (3, "merge"))
        self.assertEqual(self.count("gh", "merge"), 0)

    def test_auto_needs_the_authorized_flag(self):
        self.world.boss_ok = False
        code, out = self.run_cli(self.args("--merge-policy", "auto"))
        self.assertEqual((code, out["stage"]), (2, "blocked"))
        self.assertEqual(self.count("gh", "merge"), 0)
        self.assertTrue((self.tmp / "state.json.alerts.jsonl").exists())

    def test_auto_with_the_authorized_flag_merges(self):
        self.world.boss_ok = False
        code, _ = self.run_cli(self.args("--merge-policy", "auto", "--auto-authorized"))
        self.assertEqual(code, 0)

    def test_usage_and_input_errors_exit_1(self):
        self.assertEqual(self.run_cli(self.args("--merge-policy", "yolo"))[0], 1)
        self.assertEqual(self.run_cli([])[0], 1)
        self.handoff.write_text("[]", encoding="utf-8")
        self.assertEqual(self.run_cli(self.args())[0], 1)

    def test_step_cap_exits_4(self):
        self.assertEqual(self.run_cli(self.args("--max-steps", "2"))[0], 4)

    @unittest.skipUnless(os.name == "nt", "handoff.py locks with msvcrt")
    def test_dispatch_through_the_real_handoff_script(self):
        adapters = cli.LiveAdapters("SkyLanter/Hermes", self.tmp, self.tmp / "orch", self.tmp / "s.json",
                                    runner=subprocess.run, kick=False)
        adapters.set_context({"id": "job1"})
        plan = dict(adapters.plan(dict(HANDOFF)), dispatch_key="job1-a1")
        work_id = adapters.dispatch(plan)
        self.assertEqual(adapters.dispatch(plan), work_id)
        self.assertEqual(adapters.worker_status(work_id)["state"], "running")


class SonnetReviewerTests(unittest.TestCase):
    def test_same_read_only_claude_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            world = World(tmp)
            res = reviewers.run_sonnet_review(tmp, SHA_A, "diff --git a/x b/x\n+1\n", runner=world,
                                              exists=lambda p: True)
        argv = world.calls[0]
        self.assertEqual((res["reviewer"], res["verdict"], res["reviewed_sha"]), ("sonnet-5.6", "PASS", SHA_A))
        self.assertEqual(argv[1:], ["-p", "--model", "claude-sonnet-5-6", "--permission-mode", "plan",
                                    "--tools", "", "--strict-mcp-config", "--setting-sources", "user",
                                    "--no-session-persistence"])

    def test_refuses_non_sonnet_models(self):
        res = reviewers.run_sonnet_review(".", SHA_A, "x", model="claude-opus-5-6")
        self.assertEqual(res["verdict"], "ERROR")
        self.assertIn("not a Sonnet model", res["error"])

    def test_shipped_reviewer_json_fills_both_loop_slots(self):
        slots = pr_review_loop_cli.default_config(ORCH_DIR)["reviewers"]
        self.assertEqual(slots["deepseek"]["name"], "deepseek-1214")
        self.assertEqual((slots["opus"]["name"], slots["opus"]["model"]), ("sonnet-5.6", "claude-sonnet-5-6"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
