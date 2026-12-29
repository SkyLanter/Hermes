"""Tests for parallel reviewer slots and immediate continuous start (pr_chain.py).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_pr_chain_slots.py" -v

All gh/hermes/claude side effects come from a scripted fake adapter, so the
tests run offline and exercise the real chain engine, slot pool and lock.
"""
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

import pr_chain as pc  # noqa: E402

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40
SHA_D = "d" * 40


def make_pr(number, sha=SHA_A, **kw):
    pr = {
        "number": number,
        "title": "PR %d" % number,
        "state": "OPEN",
        "isDraft": False,
        "headRefOid": sha,
        "mergeable": "MERGEABLE",
        "mergeStateStatus": "CLEAN",
        "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
        "body": "",
        "labels": [],
        "boss_ok": True,
    }
    pr.update(kw)
    return pr


class FakeAdapters:
    def __init__(self, prs):
        self.prs = {int(p["number"]): p for p in prs}
        self.lock = threading.RLock()
        self.review_calls = []
        self.fix_sent = []
        self.merged = []
        self.fix_jobs = {}
        self.review_script = {}
        self.review_barrier = None
        self.on_review = None
        self.active = 0
        self.peak_active = 0
        self.fallback_calls = []

    def list_open_prs(self):
        with self.lock:
            return [dict(p) for p in self.prs.values()]

    def get_pr(self, number):
        with self.lock:
            pr = self.prs.get(int(number))
            return dict(pr) if pr else None

    def head_sha(self, number):
        pr = self.get_pr(number)
        return pr.get("headRefOid") if pr else None

    def is_conflict(self, pr):
        if not isinstance(pr, dict):
            return False
        if pr.get("mergeable") is False:
            return True
        if str(pr.get("mergeable") or "").upper() == "CONFLICTING":
            return True
        return str(pr.get("mergeStateStatus") or "").upper() in (
            "DIRTY", "CONFLICTING", "CONFLICT")

    def checks_green(self, pr):
        for check in pr.get("statusCheckRollup") or []:
            if str(check.get("conclusion") or "").upper() not in (
                    "SUCCESS", "NEUTRAL", "SKIPPED"):
                return False
        return True

    def boss_ok(self, pr, sha):
        return bool(pr.get("boss_ok", True))

    def _review(self, reviewer, number, sha, pr, model=None):
        with self.lock:
            self.review_calls.append((reviewer, int(number), sha, model))
            self.active += 1
            if self.active > self.peak_active:
                self.peak_active = self.active
        try:
            if self.review_barrier is not None:
                self.review_barrier.wait(timeout=5)
            if self.on_review is not None:
                self.on_review(reviewer, int(number), sha)
            script = self.review_script.get((reviewer, int(number)))
            if script is None:
                return {"verdict": "PASS", "findings": []}
            if callable(script):
                return script(reviewer, int(number), sha)
            if isinstance(script, list):
                return script.pop(0)
            return script
        finally:
            with self.lock:
                self.active -= 1

    def run_review(self, reviewer, number, sha, pr):
        return self._review(reviewer, number, sha, pr)

    def run_review_with_model(self, reviewer, number, sha, pr, model):
        with self.lock:
            self.fallback_calls.append((reviewer, int(number), model))
        script = self.review_script.get((reviewer + "_fallback", int(number)))
        if script is None:
            return {"verdict": "PASS", "findings": []}
        return script

    def send_fix(self, number, sha, findings, round_no, job_id):
        with self.lock:
            self.fix_sent.append({"number": int(number), "sha": sha,
                                  "findings": list(findings), "round": round_no,
                                  "job_id": job_id})
            self.fix_jobs[job_id] = True
        return job_id

    def fix_job_running(self, job_id):
        return bool(self.fix_jobs.get(job_id, False))

    def merge(self, number, sha):
        with self.lock:
            pr = self.prs.get(int(number), {})
            if self.is_conflict(pr):
                return {"merged": False, "error": "conflict"}
            self.merged.append((int(number), sha))
        return {"merged": True, "merge_sha": sha}


class FakeClock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(float(seconds), 0.0)


class SlotPoolTest(unittest.TestCase):
    def test_multiple_slots_run_at_once(self):
        pool = pc.ReviewerSlotPool(slots=4)
        self.addCleanup(pool.shutdown)
        barrier = threading.Barrier(4)
        seen = []
        lock = threading.Lock()

        def task(slot_id):
            with lock:
                seen.append(slot_id)
            barrier.wait(timeout=5)
            return slot_id

        futs = [pool.submit(task) for _ in range(4)]
        results = [f.result(timeout=5) for f in futs]
        self.assertGreaterEqual(pool.peak_active, 4)
        self.assertEqual(len(set(results)), 4)
        self.assertEqual(len(set(seen)), 4)


class PRChainSlotsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "pr-chain.json"
        self.log = Path(self.tmp.name) / "pr-chain.log"

    def make_chain(self, adapters, **kw):
        kw.setdefault("slots", 4)
        chain = pc.PRChain(adapters, state_file=self.state, log_file=self.log, **kw)
        self.addCleanup(chain.close)
        return chain

    def test_parallel_reviews_use_independent_slots(self):
        adapters = FakeAdapters([make_pr(1), make_pr(2)])
        adapters.review_barrier = threading.Barrier(4)
        chain = self.make_chain(adapters, max_prs_parallel=2)
        chain.run()
        self.assertGreaterEqual(chain.slot_pool.peak_active, 4)
        slots = {slot for _, _, slot in chain.slot_usage}
        self.assertEqual(len(slots), 4)
        self.assertEqual(sorted(adapters.merged), [(1, SHA_A), (2, SHA_A)])

    def test_immediate_start_without_tick(self):
        adapters = FakeAdapters([])
        chain = self.make_chain(adapters, max_prs_parallel=2)
        started = threading.Event()

        def on_review(reviewer, number, sha):
            started.set()

        adapters.on_review = on_review
        stop = threading.Event()
        t = threading.Thread(target=chain.run_continuous,
                             kwargs={"poll_seconds": 0.05, "stop_event": stop},
                             daemon=True)
        t0 = time.monotonic()
        t.start()
        time.sleep(0.15)
        # PR becomes ready after the chain is already running.
        with adapters.lock:
            adapters.prs[7] = make_pr(7)
        ok = started.wait(timeout=2.0)
        elapsed = time.monotonic() - t0
        stop.set()
        t.join(timeout=5)
        self.assertTrue(ok, "review did not start")
        self.assertLess(elapsed, 1.5)
        self.assertIn((7, SHA_A), [(c[1], c[2]) for c in adapters.review_calls])

    def test_continuous_merges_ready_pr(self):
        adapters = FakeAdapters([make_pr(3)])
        chain = self.make_chain(adapters, max_prs_parallel=2)
        stop = threading.Event()
        orig_merge = adapters.merge

        def merge(number, sha):
            res = orig_merge(number, sha)
            stop.set()
            return res

        adapters.merge = merge
        chain.run_continuous(poll_seconds=0.05, stop_event=stop)
        self.assertEqual(adapters.merged, [(3, SHA_A)])

    def test_head_move_discards_both_verdicts(self):
        adapters = FakeAdapters([make_pr(4)])

        def on_review(reviewer, number, sha):
            with adapters.lock:
                adapters.prs[4]["headRefOid"] = SHA_B

        adapters.on_review = on_review
        chain = self.make_chain(adapters)
        chain.run()
        self.assertEqual(adapters.merged, [])
        state = json.loads(Path(chain.state_file).read_text(encoding="utf-8"))
        self.assertEqual(state["prs"]["4"]["head_sha"], SHA_B)

    def test_three_round_fix_rule(self):
        adapters = FakeAdapters([make_pr(5)])
        adapters.review_script[("deepseek", 5)] = {"verdict": "FIX", "findings": ["bug"]}
        chain = self.make_chain(adapters)
        chain.run()
        self.assertEqual(len(adapters.fix_sent), 1)
        self.assertEqual(adapters.fix_sent[0]["job_id"], "prfix-5")
        for sha in (SHA_B, SHA_C):
            adapters.fix_jobs[adapters.fix_sent[-1]["job_id"]] = False
            adapters.prs[5]["headRefOid"] = sha
            chain.run()
        self.assertEqual([f["job_id"] for f in adapters.fix_sent],
                         ["prfix-5", "prfix-5-r2", "prfix-5-r3"])
        adapters.fix_jobs[adapters.fix_sent[-1]["job_id"]] = False
        adapters.prs[5]["headRefOid"] = SHA_D
        chain.run()
        state = json.loads(Path(chain.state_file).read_text(encoding="utf-8"))
        self.assertEqual(state["prs"]["5"]["status"], "needs-human")
        self.assertEqual(len(adapters.fix_sent), 3)

    def test_conflict_never_merged(self):
        adapters = FakeAdapters([make_pr(6, mergeable="CONFLICTING",
                                         mergeStateStatus="DIRTY")])
        chain = self.make_chain(adapters)
        chain.run()
        self.assertEqual(adapters.merged, [])
        self.assertEqual(adapters.fix_sent[0]["job_id"], "prfix-6")
        self.assertIn("conflict", " ".join(adapters.fix_sent[0]["findings"]).lower())

    def test_sonnet_rate_limit_queues_until_reset(self):
        adapters = FakeAdapters([make_pr(8)])
        adapters.review_script[("sonnet", 8)] = {
            "error": "Claude usage limit reached; rate limit"}
        clock = FakeClock()
        chain = self.make_chain(adapters, limit_cooldown_s=3600, clock=clock)
        chain.run()
        self.assertEqual(adapters.merged, [])
        self.assertEqual(adapters.fix_sent, [])
        state = json.loads(Path(chain.state_file).read_text(encoding="utf-8"))
        rec = state["prs"]["8"]
        self.assertEqual(rec["status"], "waiting-limit")
        self.assertGreater(rec["limit_until"], clock.t)
        # Before reset: the continuous loop skips it.
        clock.t += 10
        chain.run_continuous(poll_seconds=0.01, max_iterations=1,
                             stop_event=threading.Event())
        self.assertEqual(
            len([c for c in adapters.review_calls if c[0] == "sonnet"]), 1)
        # After reset: retried and merged.
        clock.t += 3600
        adapters.review_script[("sonnet", 8)] = {"verdict": "PASS", "findings": []}
        chain.run()
        self.assertEqual(adapters.merged, [(8, SHA_A)])

    def test_sonnet_rate_limit_uses_fallback_model(self):
        adapters = FakeAdapters([make_pr(9)])
        adapters.review_script[("sonnet", 9)] = {"error": "rate limit"}
        chain = self.make_chain(adapters,
                                sonnet_fallback_model="claude-sonnet-fallback")
        chain.run()
        self.assertEqual(adapters.fallback_calls,
                         [("sonnet", 9, "claude-sonnet-fallback")])
        self.assertEqual(adapters.merged, [(9, SHA_A)])

    def test_singleton_lock_blocks_second_instance(self):
        path = Path(self.tmp.name) / "pr-chain.lock"
        clock = FakeClock()
        clock.t = time.time()
        a = pc.SingleInstanceLock(path, stale_after=60, clock=clock)
        b = pc.SingleInstanceLock(path, stale_after=60, clock=clock)
        self.assertTrue(a.acquire())
        self.assertFalse(b.acquire())
        clock.t += 61
        self.assertTrue(b.acquire())
        b.release()
        self.assertFalse(path.exists())

    def test_cli_has_continuous_and_slots(self):
        args = pc.build_parser().parse_args(
            ["--continuous", "--slots", "12", "--poll-seconds", "0.5"])
        self.assertTrue(args.continuous)
        self.assertEqual(args.slots, 12)
        self.assertEqual(args.poll_seconds, 0.5)

    def test_installer_registers_continuous_parallel_slots(self):
        repo = ORCH.parent
        text = (repo / "scripts" / "admin" / "pr-chain" /
                "install-pr-chain.ps1").read_text(encoding="utf-8")
        self.assertIn("--continuous", text)
        self.assertIn("--slots", text)
        self.assertIn("--poll-seconds", text)
        self.assertIn("--lock-file", text)
        self.assertIn("/SC MINUTE", text)


if __name__ == "__main__":
    unittest.main()
