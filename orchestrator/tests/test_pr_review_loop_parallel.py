"""Tests for parallel reviewer slots and immediate review start (orchestrator/pr_review_loop.py).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_pr_review_loop_parallel.py" -v

All reviewer, fixer, merge and PR data come from a thread-safe scripted fake adapter, so the
tests run offline and exercise the real engine, state file, slot pool and watcher.
"""
import copy
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORCH = HERE.parent
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import pr_review_loop as eng  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40
SHA_E = "e" * 40


def _pr(sha, number=12, draft=False, mergeable=True):
    return {
        "number": number, "title": "Test PR", "state": "OPEN", "isDraft": draft,
        "headRefOid": sha, "merged": False, "checks": [{"name": "ci", "conclusion": "SUCCESS"}],
        "boss_ok": True, "boss_ok_sha": sha, "body": "",
        "mergeable": mergeable, "mergeStateStatus": "CLEAN" if mergeable else "DIRTY",
    }


class ThreadSafeFakeAdapters:
    """Scripted adapters safe for concurrent slots. Queue items are dicts, Exceptions or callables."""

    def __init__(self, prs, review_delay=0.0):
        self.prs = {n: p for n, p in prs.items()}
        self.review_q = {"deepseek": [], "opus": []}
        self.fix_q = {"deepseek": [], "opus": []}
        self.merge_q = []
        self.calls = []
        self.report_calls = []
        self.review_delay = review_delay
        self.lock = threading.Lock()
        self.active_reviews = 0
        self.peak_reviews = 0
        self.review_windows = []  # (number, reviewer, started, ended)

    def pass_at(self, reviewer, sha=None, number=None):
        item = {"verdict": "pass"}
        if sha:
            item["sha"] = sha
        if number is not None:
            item["number"] = number
        self.review_q[reviewer].append(item)

    def fail_at(self, reviewer, sha=None, notes="fix these", number=None):
        item = {"verdict": "fail", "detail": notes}
        if sha:
            item["sha"] = sha
        if number is not None:
            item["number"] = number
        self.review_q[reviewer].append(item)

    def limit_at(self, reviewer, number=None):
        item = {"verdict": "limit", "why": "usage limit reached"}
        if number is not None:
            item["number"] = number
        self.review_q[reviewer].append(item)

    def push_to(self, new_sha, approve=True):
        def _do(fake, number, sha):
            fake.prs[number]["headRefOid"] = new_sha
            if approve:
                fake.prs[number]["boss_ok_sha"] = new_sha
            return {"pushed": True, "new_sha": new_sha}
        return _do

    def _take(self, queue, number):
        with self.lock:
            for i, item in enumerate(queue):
                if isinstance(item, dict) and item.get("number") not in (None, number):
                    continue
                return queue.pop(i)
            return None

    def get_pr(self, number):
        with self.lock:
            pr = self.prs.get(number)
            return copy.deepcopy(pr) if pr else None

    def review(self, reviewer, number, sha, pr):
        started = time.time()
        with self.lock:
            self.calls.append(("review", reviewer, number, sha))
            self.active_reviews += 1
            self.peak_reviews = max(self.peak_reviews, self.active_reviews)
        try:
            if self.review_delay:
                time.sleep(self.review_delay)
            item = self._take(self.review_q[reviewer], number)
            if item is None:
                item = {"verdict": "error", "why": "no scripted review"}
            if isinstance(item, Exception):
                raise item
            if callable(item):
                item = item(self, number, sha)
            out = dict(item)
            out.setdefault("sha", sha)
            return out
        finally:
            with self.lock:
                self.active_reviews -= 1
                self.review_windows.append((number, reviewer, started, time.time()))

    def fix(self, reviewer, number, sha, notes, pr):
        with self.lock:
            self.calls.append(("fix", reviewer, number, sha, notes))
        item = self._take(self.fix_q[reviewer], number)
        if item is None:
            item = {"pushed": False, "error": "no scripted fix"}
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
        item = self._take(self.merge_q, number) if self.merge_q else None
        if item is None:
            item = {"merged": True, "merge_sha": sha}
        if isinstance(item, Exception):
            raise item
        if item.get("merged"):
            with self.lock:
                self.prs[number].update(state="MERGED", merged=True, mergedAt="2026-12-28T00:00:00Z",
                                        headRefOid=item.get("merge_sha", sha))
        return dict(item)

    def report(self, payload):
        with self.lock:
            self.report_calls.append(dict(payload))


class ParallelBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state_path = Path(self.tmp.name) / "loop-state.json"

    def tearDown(self):
        self.tmp.cleanup()

    def pool(self, fake, slots=4, cfg=None):
        return eng.ParallelReviewPool(self.state_path, fake, cfg or {}, slots=slots)


class ParallelSlotsTests(ParallelBase):
    def test_four_reviews_run_at_the_same_time(self):
        fake = ThreadSafeFakeAdapters({n: _pr(SHA_A, n) for n in (12, 13, 14, 15)}, review_delay=0.4)
        for _ in range(4):
            fake.pass_at("deepseek")
        pool = self.pool(fake, slots=4)
        t0 = time.time()
        res = pool.run([12, 13, 14, 15])
        elapsed = time.time() - t0
        self.assertEqual(res["slots"], 4)
        self.assertEqual(res["peak_active"], 4)
        self.assertEqual(fake.peak_reviews, 4)
        self.assertEqual(sorted(s for _, s, _, _ in pool.slot_log), [0, 1, 2, 3])
        # 4 x 0.4 s of review work finished in about one review time, not four in a row
        # (sequential would be 1.6 s; the generous bound keeps the test stable on a busy host).
        self.assertLess(elapsed, 1.5)
        self.assertEqual([p["stage"] for p in res["prs"]], ["opus_review"] * 4)
        # All four review windows overlap in time (max concurrent from the recorded windows).
        events = []
        for _, _, started, ended in fake.review_windows:
            events.append((started, 1))
            events.append((ended, -1))
        events.sort(key=lambda e: (e[0], e[1]))
        cur = peak = 0
        for _, delta in events:
            cur += delta
            peak = max(peak, cur)
        self.assertEqual(peak, 4)

    def test_slots_cap_concurrency(self):
        fake = ThreadSafeFakeAdapters({n: _pr(SHA_A, n) for n in (12, 13, 14, 15)}, review_delay=0.25)
        for _ in range(4):
            fake.pass_at("deepseek")
        pool = self.pool(fake, slots=2)
        res = pool.run([12, 13, 14, 15])
        self.assertEqual(res["slots"], 2)
        self.assertEqual(res["peak_active"], 2)
        self.assertEqual(fake.peak_reviews, 2)
        self.assertEqual(len(res["prs"]), 4)

    def test_parallel_state_keeps_every_pr(self):
        fake = ThreadSafeFakeAdapters({n: _pr(SHA_A, n) for n in (12, 13, 14, 15)}, review_delay=0.1)
        for _ in range(4):
            fake.pass_at("deepseek")
        self.pool(fake, slots=4).run([12, 13, 14, 15])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(state["prs"].keys()), ["12", "13", "14", "15"])
        for key in ("12", "13", "14", "15"):
            self.assertEqual(state["prs"][key]["stage"], "opus_review")
            self.assertEqual(state["prs"][key]["deepseek"]["verdict"], "pass")

    def test_two_pools_same_state_keep_every_record(self):
        fake = ThreadSafeFakeAdapters({n: _pr(SHA_A, n) for n in (12, 13, 14, 15)}, review_delay=0.15)
        for _ in range(4):
            fake.pass_at("deepseek")
        errors = []

        def run_pool(nums):
            try:
                eng.ParallelReviewPool(self.state_path, fake, {}, slots=2).run(nums)
            except Exception as exc:  # pragma: no cover - failure path
                errors.append(exc)

        threads = [threading.Thread(target=run_pool, args=([12, 13],)),
                   threading.Thread(target=run_pool, args=([14, 15],))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(state["prs"].keys()), ["12", "13", "14", "15"])
        for key in ("12", "13", "14", "15"):
            self.assertEqual(state["prs"][key]["stage"], "opus_review")

    def test_both_reviews_same_head_sha_then_merge(self):
        fake = ThreadSafeFakeAdapters({12: _pr(SHA_A, 12)})
        fake.pass_at("deepseek")
        fake.pass_at("opus")
        pool = self.pool(fake, slots=4)
        for _ in range(3):  # deepseek review, opus review, merge
            res = pool.run([12])
        self.assertEqual(res["prs"][0]["stage"], "done")
        self.assertEqual(res["prs"][0]["status"], "done")
        reviews = [c for c in fake.calls if c[0] == "review"]
        self.assertEqual([(c[1], c[3]) for c in reviews], [("deepseek", SHA_A), ("opus", SHA_A)])
        merges = [c for c in fake.calls if c[0] == "merge"]
        self.assertEqual(merges, [("merge", 12, SHA_A)])

    def test_same_sha_rule_discards_opus_when_head_moves(self):
        fake = ThreadSafeFakeAdapters({12: _pr(SHA_A, 12)})
        fake.pass_at("deepseek", sha=SHA_A)

        def move_head(fake_, number, sha):
            fake_.prs[number]["headRefOid"] = SHA_B
            fake_.prs[number]["boss_ok_sha"] = SHA_B
            return {"verdict": "pass", "sha": SHA_B}

        fake.review_q["deepseek"].append(move_head)
        fake.pass_at("opus", sha=SHA_B)
        loop = eng.PrReviewLoop(self.state_path, fake, {})
        loop.tick([12])  # deepseek pass on SHA_A -> opus_review
        fake.prs[12]["headRefOid"] = SHA_B  # head moves before opus runs
        fake.prs[12]["boss_ok_sha"] = SHA_B
        res = loop.tick([12])  # must reroute to deepseek on SHA_B, never review SHA_A with opus
        self.assertEqual(res["prs"][0]["stage"], "opus_review")
        self.assertEqual(res["prs"][0]["head_sha"], SHA_B)
        opus_calls = [c for c in fake.calls if c[0] == "review" and c[1] == "opus"]
        self.assertEqual(opus_calls, [])
        loop.tick([12])  # opus pass on SHA_B
        res = loop.tick([12])  # merge on SHA_B
        self.assertEqual(res["prs"][0]["stage"], "done")
        self.assertEqual(res["prs"][0]["merge"]["merged_sha"], SHA_B)

    def test_three_round_fix_rule_in_parallel(self):
        fake = ThreadSafeFakeAdapters({12: _pr(SHA_A, 12)})
        fake.fail_at("deepseek")
        fake.fix_q["deepseek"] = [fake.push_to(SHA_B), fake.push_to(SHA_C), fake.push_to(SHA_D)]
        fake.fail_at("deepseek")
        fake.fail_at("deepseek")
        fake.fail_at("deepseek")
        loop = eng.PrReviewLoop(self.state_path, fake, {})
        for _ in range(7):  # fail, fix, fail, fix, fail, fix, fail -> cap
            res = loop.tick_parallel([12], slots=4)
        self.assertEqual(res["prs"][0]["status"], "blocked")
        self.assertIn("fix rounds cap (3)", res["prs"][0]["blocked_reason"])
        fixes = [c for c in fake.calls if c[0] == "fix"]
        self.assertEqual(len(fixes), 3)

    def test_conflict_rule_never_merges_in_parallel(self):
        fake = ThreadSafeFakeAdapters({12: _pr(SHA_A, 12, mergeable=False)})
        fake.pass_at("deepseek")
        fake.pass_at("opus")
        loop = eng.PrReviewLoop(self.state_path, fake, {})
        res = loop.tick_parallel([12], slots=4)  # deepseek pass
        self.assertEqual(res["prs"][0]["stage"], "opus_review")
        res = loop.tick_parallel([12], slots=4)  # opus pass
        self.assertEqual(res["prs"][0]["stage"], "merge")
        res = loop.tick_parallel([12], slots=4)  # merge gate: conflict
        self.assertEqual(res["prs"][0]["status"], "waiting")
        self.assertEqual(res["prs"][0]["step"]["detail"], "merge conflict")
        self.assertEqual([c for c in fake.calls if c[0] == "merge"], [])

    def test_limit_waits_for_reset_without_burning_attempts(self):
        clock = [1000.0]
        fake = ThreadSafeFakeAdapters({12: _pr(SHA_A, 12)})
        fake.pass_at("deepseek")
        fake.limit_at("opus")
        fake.pass_at("opus")
        loop = eng.PrReviewLoop(self.state_path, fake, {"limit_cooldown_s": 18000}, now=lambda: clock[0])
        loop.tick([12])  # deepseek pass
        res = loop.tick([12])  # opus limit
        self.assertEqual(res["prs"][0]["status"], "waiting_limit")
        self.assertEqual(res["prs"][0]["opus"]["attempts"], 0)
        self.assertEqual(res["prs"][0]["stage"], "opus_review")
        calls_before = len(fake.calls)
        clock[0] += 60
        res = loop.tick([12])  # still inside cooldown: no review call, not blocked
        self.assertEqual(res["prs"][0]["step"]["event"], "limit_wait")
        self.assertEqual(len(fake.calls), calls_before)
        clock[0] += 18000  # cooldown over: retry and pass
        res = loop.tick([12])
        self.assertEqual(res["prs"][0]["stage"], "merge")
        self.assertEqual(res["prs"][0]["opus"]["verdict"], "pass")
        res = loop.tick([12])
        self.assertEqual(res["prs"][0]["stage"], "done")


class ImmediateStartTests(ParallelBase):
    def test_ready_pr_picked_up_immediately(self):
        fake = ThreadSafeFakeAdapters({12: _pr(SHA_A, 12, draft=True)}, review_delay=0.05)
        fake.pass_at("deepseek")
        fake.pass_at("opus")
        ready_at = {}

        def make_ready():
            time.sleep(0.25)
            with fake.lock:
                fake.prs[12]["isDraft"] = False
            ready_at["t"] = time.time()

        watcher = eng.ReviewWatcher(self.state_path, fake, {}, numbers=[12], poll_seconds=0.05, slots=4)
        t = threading.Thread(target=make_ready)
        t.start()
        watcher.run(max_seconds=5.0)
        t.join()
        self.assertEqual(len(fake.review_windows), 2)
        first_start = min(w[2] for w in fake.review_windows)
        delay = first_start - ready_at["t"]
        self.assertGreaterEqual(delay, -0.01)
        self.assertLess(delay, 1.0)  # started within a poll or two, not at a 5-minute tick
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["prs"]["12"]["stage"], "done")

    def test_watcher_skips_draft_and_conflicting_prs(self):
        fake = ThreadSafeFakeAdapters({12: _pr(SHA_A, 12, draft=True),
                                       13: _pr(SHA_A, 13, mergeable=False),
                                       14: _pr(SHA_A, 14)})
        fake.pass_at("deepseek", number=14)
        fake.pass_at("opus", number=14)
        watcher = eng.ReviewWatcher(self.state_path, fake, {}, numbers=[12, 13, 14],
                                    poll_seconds=0.05, slots=4)
        watcher.run(max_seconds=1.0)
        reviewed = {c[2] for c in fake.calls if c[0] == "review"}
        self.assertEqual(reviewed, {14})
        self.assertEqual(fake.prs[12]["isDraft"], True)

    def test_watcher_starts_several_ready_prs_at_once(self):
        fake = ThreadSafeFakeAdapters({n: _pr(SHA_A, n) for n in (12, 13, 14, 15)}, review_delay=0.2)
        for _ in range(4):
            fake.pass_at("deepseek")
            fake.pass_at("opus")
        watcher = eng.ReviewWatcher(self.state_path, fake, {}, numbers=[12, 13, 14, 15],
                                    poll_seconds=0.05, slots=4)
        watcher.run(max_seconds=5.0)
        self.assertEqual(fake.peak_reviews, 4)
        self.assertEqual(sorted({n for n, _ in watcher.started}), [12, 13, 14, 15])
        state = json.loads(self.state_path.read_text(encoding="utf-8"))
        self.assertEqual([state["prs"][str(n)]["stage"] for n in (12, 13, 14, 15)], ["done"] * 4)


class CliParallelTests(ParallelBase):
    def test_cli_tick_slots_and_watch_subcommand(self):
        import contextlib
        import io
        from unittest import mock
        import pr_review_loop_cli as cli
        fake = ThreadSafeFakeAdapters({12: _pr(SHA_A, 12)})
        fake.pass_at("deepseek")
        out = io.StringIO()
        with mock.patch.object(cli, "LiveAdapters", lambda repo, cfg: fake):
            with contextlib.redirect_stdout(out):
                code = cli.main(["tick", "--repo", "SkyLanter/Hermes", "--state", str(self.state_path),
                                 "--prs", "12", "--slots", "4"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["slots"], 4)
        self.assertEqual(data["peak_active"], 1)
        self.assertEqual(data["prs"][0]["stage"], "opus_review")

        fake.pass_at("opus")
        out2 = io.StringIO()
        with mock.patch.object(cli, "LiveAdapters", lambda repo, cfg: fake):
            with contextlib.redirect_stdout(out2):
                code = cli.main(["watch", "--repo", "SkyLanter/Hermes", "--state", str(self.state_path),
                                 "--prs", "12", "--slots", "4", "--poll-seconds", "0.05",
                                 "--max-seconds", "1.0"])
        self.assertEqual(code, 0)
        data2 = json.loads(out2.getvalue())
        self.assertEqual(data2["prs"][0]["stage"], "done")

    def test_cli_review_limit_falls_back_to_configured_reviewer(self):
        from unittest import mock
        import pr_review_loop_cli as cli
        cfg = {"reviewers": {"opus": {"provider": "claude-cli", "model": "claude-sonnet-5-6", "cli": "claude"},
                             "opus_fallback": {"provider": "codex-cli", "model": "sol-6.2", "cli": "codex"}},
               "limit_fallback_reviewer": "opus_fallback"}
        adapters = cli.LiveAdapters("SkyLanter/Hermes", cfg)
        seen = []

        class P:
            def __init__(self, rc, out, err=""):
                self.returncode, self.stdout, self.stderr = rc, out, err

        def fake_run(argv, timeout, cwd=None, stdin_text=None, env=None):
            seen.append(argv)
            if len(seen) == 1:
                return P(1, "", "You have hit your usage limit. Try again in 5 hours.")
            return P(0, "looks good\nREVIEW: PASS\n")

        with mock.patch.object(cli, "_gh", lambda args, timeout=90: "diff --git a/x b/x\n"), \
             mock.patch.object(cli, "_run", fake_run), \
             mock.patch.object(adapters, "get_pr", lambda number: {"headRefOid": SHA_A}), \
             mock.patch.dict(sys.modules, {"review_runner": mock.Mock(command=lambda s, f: (["x"], None))}):
            res = adapters.review("opus", 12, SHA_A, {"title": "t", "body": ""})
        self.assertEqual(res["verdict"], "pass")
        self.assertTrue(res.get("fallback"))
        self.assertEqual(res.get("fallback_from"), "opus")
        self.assertEqual(len(seen), 2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
