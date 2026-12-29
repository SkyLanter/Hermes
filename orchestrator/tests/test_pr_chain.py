"""Tests for the fast PR review chain (orchestrator/pr_chain.py + tick_parallel).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_pr_chain.py" -v

All reviewer, fixer, merge and PR data come from a thread-safe scripted fake adapter, so
the tests run offline and exercise the real state machine, the parallel review batch and
the RouterPlus limits.
"""
import contextlib
import copy
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
ORCH = HERE.parent
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import pr_review_loop as eng  # noqa: E402
import pr_chain  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40


def _pr(sha, number):
    return {
        "number": number, "title": "Test PR", "state": "OPEN", "isDraft": False,
        "headRefOid": sha, "merged": False, "checks": [{"name": "ci", "conclusion": "SUCCESS"}],
        "boss_ok": True, "boss_ok_sha": sha, "body": "",
        "mergeable": True, "mergeStateStatus": "CLEAN",
    }


class ThreadSafeFake:
    """Thread-safe scripted adapters with concurrency tracking."""

    def __init__(self, numbers=(12,), sha=SHA_A):
        self.lock = threading.Lock()
        self.prs = {n: _pr(sha, n) for n in numbers}
        self.review_q = {"deepseek": {}, "opus": {}}
        self.fix_q = {"deepseek": {}, "opus": {}}
        self.merge_q = {}
        self.calls = []
        self.report_calls = []
        self.active = 0
        self.max_active = 0
        self.hooks = {}  # (reviewer, number) -> callable(fake, number, sha)

    def script_review(self, reviewer, number, items):
        self.review_q[reviewer][number] = list(items)

    def script_fix(self, reviewer, number, items):
        self.fix_q[reviewer][number] = list(items)

    def pass_at(self, reviewer, number, sha=None):
        item = {"verdict": "pass"}
        if sha:
            item["sha"] = sha
        self.script_review(reviewer, number, [item])

    def fail_at(self, reviewer, number, sha=None, notes="fix these"):
        item = {"verdict": "fail", "detail": notes}
        if sha:
            item["sha"] = sha
        self.script_review(reviewer, number, [item])

    def push_to(self, new_sha):
        def _do(fake, number, sha):
            with fake.lock:
                fake.prs[number]["headRefOid"] = new_sha
                fake.prs[number]["boss_ok_sha"] = new_sha
            return {"pushed": True, "new_sha": new_sha}
        return _do

    def get_pr(self, number):
        with self.lock:
            pr = self.prs.get(number)
            return copy.deepcopy(pr) if pr else None

    def review(self, reviewer, number, sha, pr):
        with self.lock:
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            self.calls.append(("review", reviewer, number, sha))
            hook = self.hooks.get((reviewer, number))
        try:
            if hook:
                hook(self, number, sha)
            with self.lock:
                q = self.review_q[reviewer].setdefault(number, [])
                item = q.pop(0) if q else {"verdict": "error", "why": "no scripted review"}
            if isinstance(item, Exception):
                raise item
            if callable(item):
                item = item(self, number, sha)
            out = dict(item)
            out.setdefault("sha", sha)
            return out
        finally:
            with self.lock:
                self.active -= 1

    def fix(self, reviewer, number, sha, notes, pr):
        with self.lock:
            self.calls.append(("fix", reviewer, number, sha, notes))
            q = self.fix_q[reviewer].setdefault(number, [])
            item = q.pop(0) if q else {"pushed": False, "error": "no scripted fix"}
        if isinstance(item, Exception):
            raise item
        if callable(item):
            item = item(self, number, sha)
        if isinstance(item, dict) and item.get("pushed") and item.get("new_sha"):
            with self.lock:
                self.prs[number]["headRefOid"] = item["new_sha"]
                if item.get("approve", True):
                    self.prs[number]["boss_ok_sha"] = item["new_sha"]
        return dict(item)

    def merge(self, number, sha, pr):
        with self.lock:
            self.calls.append(("merge", number, sha))
            item = self.merge_q.pop(number, {"merged": True, "merge_sha": sha})
        if isinstance(item, Exception):
            raise item
        if item.get("merged"):
            with self.lock:
                self.prs[number].update(state="MERGED", merged=True,
                                        mergedAt="2026-12-28T00:00:00Z",
                                        headRefOid=item.get("merge_sha", sha))
        return dict(item)

    def report(self, payload):
        with self.lock:
            self.report_calls.append(dict(payload))

    def reviews(self, reviewer=None, number=None):
        with self.lock:
            return [c for c in self.calls if c[0] == "review"
                    and (reviewer is None or c[1] == reviewer)
                    and (number is None or c[2] == number)]

    def merges(self):
        with self.lock:
            return [c for c in self.calls if c[0] == "merge"]


class ChainTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "loop-state.json"
        self.fake = ThreadSafeFake(numbers=(12,))
        self.cfg = {"repo": "SkyLanter/Hermes", "priority_prs": [12]}
        self.now = [1000.0]

    def tearDown(self):
        self.tmp.cleanup()

    def make_loop(self, **cfg_over):
        cfg = dict(self.cfg)
        cfg.update(cfg_over)
        return eng.PrReviewLoop(self.state_path, self.fake, cfg, now=lambda: self.now[0])

    def drain(self, loop, numbers, **kw):
        return pr_chain.drain(loop, numbers, **kw)


class MultiPrDrainTests(ChainTestBase):
    def test_drain_merges_three_prs_in_one_run(self):
        numbers = [12, 13, 15]
        self.fake = ThreadSafeFake(numbers=numbers)
        for n in numbers:
            self.fake.pass_at("deepseek", n)
            self.fake.pass_at("opus", n)
        loop = self.make_loop(priority_prs=numbers)
        res = self.drain(loop, numbers)
        self.assertEqual(res["stop_reason"], "settled")
        self.assertEqual(len(res["prs"]), 3)
        for p in res["prs"]:
            self.assertEqual(p["stage"], "done")
            self.assertEqual(p["status"], "done")
        self.assertEqual(sorted(m[1] for m in self.fake.merges()), numbers)
        self.assertEqual(len(self.fake.report_calls), 3)
        # 3 PRs x (deepseek + opus) reviews + 3 merges, all in one drain call
        self.assertEqual(len(self.fake.reviews("deepseek")), 3)
        self.assertEqual(len(self.fake.reviews("opus")), 3)

    def test_reviews_for_different_prs_run_in_parallel(self):
        numbers = [12, 13, 15]
        self.fake = ThreadSafeFake(numbers=numbers)
        barrier = threading.Barrier(len(numbers), timeout=5)
        for n in numbers:
            self.fake.pass_at("deepseek", n)
            self.fake.pass_at("opus", n)
            self.fake.hooks[("deepseek", n)] = lambda fake, number, sha: barrier.wait()
        loop = self.make_loop(priority_prs=numbers)
        res = self.drain(loop, numbers)
        self.assertEqual(res["stop_reason"], "settled")
        self.assertEqual(self.fake.max_active, len(numbers))
        for p in res["prs"]:
            self.assertEqual(p["stage"], "done")

    def test_in_flight_cap_is_twenty(self):
        numbers = list(range(100, 125))  # 25 PRs
        self.fake = ThreadSafeFake(numbers=numbers)
        for n in numbers:
            self.fake.pass_at("deepseek", n)
            self.fake.pass_at("opus", n)
            self.fake.hooks[("deepseek", n)] = lambda fake, number, sha: time.sleep(0.05)
        loop = self.make_loop(priority_prs=numbers)
        res = self.drain(loop, numbers, max_workers=50)
        self.assertEqual(res["stop_reason"], "settled")
        self.assertLessEqual(self.fake.max_active, eng.ROUTERPLUS_MAX_IN_FLIGHT)
        self.assertGreaterEqual(self.fake.max_active, 2)
        self.assertEqual(len(self.fake.merges()), 25)

    def test_drain_stops_when_no_pr_moves(self):
        self.fake.pass_at("deepseek", 12)
        self.fake.pass_at("opus", 12)
        self.fake.prs[12]["boss_ok"] = False
        self.fake.prs[12]["boss_ok_sha"] = ""
        loop = self.make_loop()
        res = self.drain(loop, [12])
        self.assertEqual(res["stop_reason"], "settled")
        self.assertEqual(res["rounds"], 3)  # deepseek pass, opus pass, merge wait
        self.assertEqual(res["prs"][0]["stage"], "merge")
        self.assertEqual(res["prs"][0]["status"], "waiting")
        self.assertEqual(self.fake.merges(), [])

    def test_max_rounds_caps_the_run(self):
        self.fake.pass_at("deepseek", 12)
        self.fake.pass_at("opus", 12)
        loop = self.make_loop()
        res = self.drain(loop, [12], max_rounds=1)
        self.assertEqual(res["rounds"], 1)
        self.assertEqual(res["stop_reason"], "max_rounds")


class SameShaRuleTests(ChainTestBase):
    def test_stale_opus_verdict_is_discarded_then_fresh_pass_merges(self):
        self.fake.pass_at("deepseek", 12, SHA_A)
        self.fake.script_review("opus", 12, [
            {"verdict": "pass", "sha": SHA_B},  # stale: names another SHA
            {"verdict": "pass", "sha": SHA_A},
        ])
        loop = self.make_loop()
        res = self.drain(loop, [12])
        self.assertEqual(res["prs"][0]["stage"], "done")
        self.assertEqual(self.fake.merges(), [("merge", 12, SHA_A)])
        hist = [h["event"] for h in loop.state["prs"]["12"]["history"]]
        self.assertIn("stale_review", hist)
        self.assertEqual(loop.state["prs"]["12"]["opus"]["sha"], SHA_A)

    def test_head_change_during_review_restarts_both_reviews_on_new_sha(self):
        def move_head(fake, number, sha):
            with fake.lock:
                fake.prs[number]["headRefOid"] = SHA_B
                fake.prs[number]["boss_ok_sha"] = SHA_B

        self.fake.script_review("deepseek", 12, [
            {"verdict": "pass", "sha": SHA_A},  # pass for A, but head moved to B
            {"verdict": "pass", "sha": SHA_B},
        ])
        self.fake.script_review("opus", 12, [{"verdict": "pass", "sha": SHA_B}])
        self.fake.hooks[("deepseek", 12)] = move_head
        loop = self.make_loop()
        res = self.drain(loop, [12])
        self.assertEqual(res["prs"][0]["stage"], "done")
        self.assertEqual(self.fake.reviews("opus"), [("review", "opus", 12, SHA_B)])
        self.assertEqual(self.fake.merges(), [("merge", 12, SHA_B)])
        self.assertEqual(loop.state["prs"]["12"]["deepseek"]["sha"], SHA_B)

    def test_opus_never_runs_without_deepseek_pass_on_same_sha(self):
        self.fake.script_review("deepseek", 12, [{"verdict": "pass", "sha": SHA_B}])
        loop = self.make_loop()
        res = self.drain(loop, [12], max_rounds=2)
        self.assertEqual(self.fake.reviews("opus"), [])
        self.assertNotEqual(res["prs"][0]["stage"], "done")


class FixAndConflictRuleTests(ChainTestBase):
    def test_three_round_fix_rule_blocks_after_three_fixes(self):
        self.fake.script_review("deepseek", 12, [
            {"verdict": "fail", "detail": "r1"}, {"verdict": "fail", "detail": "r2"},
            {"verdict": "fail", "detail": "r3"}, {"verdict": "fail", "detail": "r4"},
        ])
        self.fake.script_fix("deepseek", 12, [
            self.fake.push_to(SHA_B), self.fake.push_to(SHA_C), self.fake.push_to(SHA_D),
        ])
        loop = self.make_loop()
        res = self.drain(loop, [12])
        self.assertEqual(res["prs"][0]["stage"], "blocked")
        self.assertIn("fix rounds cap (3)", res["prs"][0]["blocked_reason"])
        fixes = [c for c in self.fake.calls if c[0] == "fix"]
        self.assertEqual(len(fixes), 3)
        self.assertEqual(len(self.fake.reviews("deepseek")), 4)
        self.assertEqual(self.fake.merges(), [])

    def test_conflicting_pr_is_never_merged(self):
        self.fake.pass_at("deepseek", 12)
        self.fake.pass_at("opus", 12)
        self.fake.prs[12]["mergeable"] = False
        self.fake.prs[12]["mergeStateStatus"] = "DIRTY"
        loop = self.make_loop()
        res = self.drain(loop, [12])
        self.assertEqual(res["prs"][0]["stage"], "merge")
        self.assertEqual(res["prs"][0]["status"], "waiting")
        self.assertEqual(self.fake.merges(), [])
        self.assertEqual(res["prs"][0]["step"]["detail"], "merge conflict")


class RateLimitTests(unittest.TestCase):
    def test_rate_limiter_allows_burst_then_waits_for_window(self):
        state = {"t": 0.0, "sleeps": []}

        def clock():
            return state["t"]

        def sleep(s):
            state["sleeps"].append(s)
            state["t"] += s

        lim = eng.RateLimiter(max_per_min=3, window_s=60.0, clock=clock, sleep=sleep)
        for _ in range(3):
            lim.acquire()
        self.assertEqual(state["sleeps"], [])
        lim.acquire()  # 4th request in the same minute must wait for the window
        self.assertEqual(len(state["sleeps"]), 1)
        self.assertAlmostEqual(state["sleeps"][0], 60.0, places=3)
        lim.acquire()  # after the window, the old three expired
        self.assertEqual(len(state["sleeps"]), 1)

    def test_tick_parallel_uses_the_rate_limiter(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        state_path = Path(tmp.name) / "loop-state.json"
        fake = ThreadSafeFake(numbers=(12, 13))
        fake.pass_at("deepseek", 12)
        fake.pass_at("deepseek", 13)
        loop = eng.PrReviewLoop(state_path, fake, {"repo": "SkyLanter/Hermes", "priority_prs": [12, 13]})
        state = {"t": 0.0, "sleeps": []}

        def clock():
            return state["t"]

        def sleep(s):
            state["sleeps"].append(s)
            state["t"] += s

        lim = eng.RateLimiter(max_per_min=1, window_s=60.0, clock=clock, sleep=sleep)
        loop.tick_parallel([12, 13], max_workers=2, limiter=lim)
        self.assertEqual(len(state["sleeps"]), 1)
        self.assertAlmostEqual(state["sleeps"][0], 60.0, places=3)


class ChainCliTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "loop-state.json"
        self.fake = ThreadSafeFake(numbers=(12,))
        self.out = io.StringIO()

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, argv):
        patcher = mock.patch.object(pr_chain.cli, "LiveAdapters", lambda repo, cfg: self.fake)
        patcher.start()
        try:
            with contextlib.redirect_stdout(self.out):
                return pr_chain.main(argv)
        finally:
            patcher.stop()

    def test_drain_exit_0_and_merges(self):
        self.fake.pass_at("deepseek", 12)
        self.fake.pass_at("opus", 12)
        code = self.run_cli(["drain", "--repo", "SkyLanter/Hermes", "--state", str(self.state_path),
                             "--prs", "12"])
        self.assertEqual(code, 0)
        data = json.loads(self.out.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(data["blocked"], [])
        self.assertEqual(data["prs"][0]["stage"], "done")
        self.assertEqual(data["stop_reason"], "settled")

    def test_drain_exit_2_when_blocked(self):
        self.fake.script_review("deepseek", 12, [
            {"verdict": "fail", "detail": "r1"}, {"verdict": "fail", "detail": "r2"},
            {"verdict": "fail", "detail": "r3"}, {"verdict": "fail", "detail": "r4"},
        ])
        self.fake.script_fix("deepseek", 12, [
            self.fake.push_to(SHA_B), self.fake.push_to(SHA_C), self.fake.push_to(SHA_D),
        ])
        code = self.run_cli(["drain", "--repo", "SkyLanter/Hermes", "--state", str(self.state_path),
                             "--prs", "12"])
        self.assertEqual(code, 2)
        data = json.loads(self.out.getvalue())
        self.assertEqual(data["blocked"], [12])

    def test_drain_without_repo_exits_1(self):
        old = pr_chain.cli.default_config
        try:
            pr_chain.cli.default_config = lambda d: dict(eng.DEFAULT_CONFIG)
            code = self.run_cli(["drain", "--state", str(self.state_path), "--prs", "12"])
        finally:
            pr_chain.cli.default_config = old
        self.assertEqual(code, 1)
        self.assertIn("repo is required", json.loads(self.out.getvalue())["error"])


if __name__ == "__main__":
    unittest.main(verbosity=2)