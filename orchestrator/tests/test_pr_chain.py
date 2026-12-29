"""Unit tests for the multi-PR parallel PR review chain (orchestrator/pr_chain.py).

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_pr_chain.py" -v

All gh/hermes/claude side effects come from a scripted fake adapter, so the
tests run offline and exercise the real chain engine, limiter and state file.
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
        return str(pr.get("mergeStateStatus") or "").upper() in ("DIRTY", "CONFLICTING", "CONFLICT")

    def checks_green(self, pr):
        for check in pr.get("statusCheckRollup") or []:
            if str(check.get("conclusion") or "").upper() not in ("SUCCESS", "NEUTRAL", "SKIPPED"):
                return False
        return True

    def boss_ok(self, pr, sha):
        return bool(pr.get("boss_ok", True))

    def run_review(self, reviewer, number, sha, pr):
        with self.lock:
            self.review_calls.append((reviewer, int(number), sha))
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
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += max(float(seconds), 0.0)


class PRChainTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.state_file = self.dir / "pr-chain.json"
        self.log_file = self.dir / "pr-chain.log"
        self.off_switch = self.dir / "pr_chain.OFF"

    def tearDown(self):
        self.tmp.cleanup()

    def make_chain(self, adapters, **kw):
        limiter = kw.pop("limiter", pc.RouterPlusLimiter(max_in_flight=20, max_per_min=300))
        return pc.PRChain(adapters, state_file=self.state_file, log_file=self.log_file,
                          off_switch=self.off_switch, limiter=limiter, **kw)

    def state(self):
        return json.loads(self.state_file.read_text(encoding="utf-8"))


class MultiPRTests(PRChainTestBase):
    def test_one_run_processes_several_prs(self):
        adapters = FakeAdapters([make_pr(n) for n in range(1, 6)])
        chain = self.make_chain(adapters)
        summary = chain.run()
        self.assertEqual(summary["processed"], 5)
        self.assertEqual(summary["merged"], 5)
        self.assertEqual(len(adapters.merged), 5)
        self.assertEqual(len(adapters.review_calls), 10)
        state = self.state()
        for n in range(1, 6):
            self.assertEqual(state["prs"][str(n)]["status"], "merged")

    def test_one_run_does_not_stop_after_first_fix(self):
        adapters = FakeAdapters([make_pr(1), make_pr(2), make_pr(3)])
        adapters.review_script[("deepseek", 1)] = {"verdict": "FIX", "findings": ["bug"]}
        chain = self.make_chain(adapters)
        chain.run()
        # PR 1 sent back, PR 2 and PR 3 still merged in the same run.
        self.assertEqual([m[0] for m in adapters.merged], [2, 3])
        self.assertEqual(adapters.fix_sent[0]["job_id"], "prfix-1")

    def test_merged_state_is_persisted(self):
        adapters = FakeAdapters([make_pr(1)])
        self.make_chain(adapters).run()
        state = self.state()
        self.assertEqual(state["prs"]["1"]["status"], "merged")
        self.assertEqual(state["prs"]["1"]["merged_sha"], SHA_A)


class ParallelReviewTests(PRChainTestBase):
    def test_both_reviewers_run_in_parallel_on_same_sha(self):
        adapters = FakeAdapters([make_pr(1, SHA_A)])
        adapters.review_barrier = threading.Barrier(2, timeout=5)
        chain = self.make_chain(adapters)
        chain.run()
        # Both reviewers had to arrive at the barrier together, else timeout error.
        self.assertEqual(len(adapters.review_calls), 2)
        self.assertEqual({c[0] for c in adapters.review_calls}, {"deepseek", "sonnet"})
        self.assertEqual({c[2] for c in adapters.review_calls}, {SHA_A})
        self.assertEqual(len(adapters.merged), 1)
        state = self.state()
        self.assertIsNone(state["prs"]["1"]["deepseek"]["error"])
        self.assertIsNone(state["prs"]["1"]["sonnet"]["error"])

    def test_head_move_during_review_discards_verdicts(self):
        adapters = FakeAdapters([make_pr(1, SHA_A)])

        def move_head(reviewer, number, sha):
            if reviewer == "deepseek":
                adapters.prs[1]["headRefOid"] = SHA_B

        adapters.on_review = move_head
        chain = self.make_chain(adapters)
        chain.run()
        self.assertEqual(adapters.merged, [])
        self.assertEqual(self.state()["prs"]["1"]["head_sha"], SHA_B)
        # Next run reviews the new SHA and merges it.
        adapters.on_review = None
        chain.run()
        self.assertEqual(adapters.merged, [(1, SHA_B)])

    def test_review_error_blocks_merge_and_retries(self):
        adapters = FakeAdapters([make_pr(1)])
        adapters.review_script[("deepseek", 1)] = {"error": "boom"}
        chain = self.make_chain(adapters)
        chain.run()
        self.assertEqual(adapters.merged, [])
        self.assertIn("boom", self.state()["prs"]["1"]["last_error"])
        adapters.review_script.pop(("deepseek", 1))
        chain.run()
        self.assertEqual(adapters.merged, [(1, SHA_A)])


class LimiterTests(unittest.TestCase):
    def test_max_in_flight_is_20(self):
        limiter = pc.RouterPlusLimiter(max_in_flight=20, max_per_min=100000)
        active = 0
        peak = 0
        lock = threading.Lock()

        def worker():
            nonlocal active, peak
            with limiter:
                with lock:
                    active += 1
                    peak = max(peak, active)
                time.sleep(0.02)
                with lock:
                    active -= 1

        threads = [threading.Thread(target=worker) for _ in range(60)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertLessEqual(peak, 20)
        self.assertGreaterEqual(peak, 2)
        self.assertLessEqual(limiter.peak_in_flight, 20)

    def test_rate_is_300_requests_per_minute(self):
        clock = FakeClock()
        limiter = pc.RouterPlusLimiter(max_in_flight=100, max_per_min=300,
                                       clock=clock, sleep=clock.sleep)
        stamps = []
        for _ in range(350):
            limiter.acquire()
            stamps.append(clock())
            limiter.release()
        self.assertEqual(limiter.total_requests, 350)
        self.assertGreaterEqual(clock(), 60.0)
        for t in stamps:
            in_window = sum(1 for s in stamps if t <= s < t + 60.0)
            self.assertLessEqual(in_window, 300)


class FixRuleTests(PRChainTestBase):
    def test_three_fix_rounds_then_needs_human(self):
        adapters = FakeAdapters([make_pr(7, SHA_A)])
        adapters.review_script[("deepseek", 7)] = {"verdict": "FIX", "findings": ["bad code"]}
        chain = self.make_chain(adapters)

        chain.run()
        self.assertEqual(adapters.fix_sent[-1]["job_id"], "prfix-7")
        self.assertEqual(adapters.fix_sent[-1]["round"], 1)

        adapters.fix_jobs["prfix-7"] = False
        adapters.prs[7]["headRefOid"] = SHA_B
        chain.run()
        self.assertEqual(adapters.fix_sent[-1]["job_id"], "prfix-7-r2")
        self.assertEqual(adapters.fix_sent[-1]["round"], 2)

        adapters.fix_jobs["prfix-7-r2"] = False
        adapters.prs[7]["headRefOid"] = SHA_C
        chain.run()
        self.assertEqual(adapters.fix_sent[-1]["job_id"], "prfix-7-r3")
        self.assertEqual(adapters.fix_sent[-1]["round"], 3)

        adapters.fix_jobs["prfix-7-r3"] = False
        adapters.prs[7]["headRefOid"] = SHA_D
        chain.run()
        self.assertEqual(len(adapters.fix_sent), 3)
        self.assertEqual(adapters.merged, [])
        self.assertEqual(self.state()["prs"]["7"]["status"], "needs-human")

    def test_fix_job_running_waits_without_review(self):
        adapters = FakeAdapters([make_pr(7, SHA_A)])
        adapters.fix_jobs["prfix-7"] = True
        self.state_file.write_text(json.dumps({
            "schema": pc.STATE_SCHEMA,
            "prs": {"7": {
                "number": 7, "status": "waiting-fix", "head_sha": SHA_A,
                "fix_rounds": 1, "fix_job_id": "prfix-7", "fix_sent_sha": SHA_A,
                "last_findings": ["bug"], "merged_sha": None, "last_error": None,
                "deepseek": {"sha": None, "verdict": None, "findings": [], "error": None},
                "sonnet": {"sha": None, "verdict": None, "findings": [], "error": None},
            }},
        }), encoding="utf-8")
        self.make_chain(adapters).run()
        self.assertEqual(adapters.review_calls, [])
        self.assertEqual(adapters.merged, [])
        self.assertEqual(self.state()["prs"]["7"]["status"], "waiting-fix")

    def test_stopped_fix_job_with_no_new_commit_resends_same_round(self):
        adapters = FakeAdapters([make_pr(7, SHA_A)])
        adapters.fix_jobs["prfix-7"] = False
        self.state_file.write_text(json.dumps({
            "schema": pc.STATE_SCHEMA,
            "prs": {"7": {
                "number": 7, "status": "waiting-fix", "head_sha": SHA_A,
                "fix_rounds": 1, "fix_job_id": "prfix-7", "fix_sent_sha": SHA_A,
                "last_findings": ["bug"], "merged_sha": None, "last_error": None,
                "deepseek": {"sha": None, "verdict": None, "findings": [], "error": None},
                "sonnet": {"sha": None, "verdict": None, "findings": [], "error": None},
            }},
        }), encoding="utf-8")
        self.make_chain(adapters).run()
        self.assertEqual(len(adapters.fix_sent), 1)
        self.assertEqual(adapters.fix_sent[0]["job_id"], "prfix-7")
        self.assertEqual(adapters.fix_sent[0]["round"], 1)


class ConflictAndGateTests(PRChainTestBase):
    def test_conflicting_pr_is_never_merged(self):
        adapters = FakeAdapters([make_pr(9, SHA_A, mergeable="CONFLICTING",
                                         mergeStateStatus="DIRTY")])
        chain = self.make_chain(adapters)
        chain.run()
        self.assertEqual(adapters.merged, [])
        self.assertEqual(adapters.fix_sent[0]["job_id"], "prfix-9")
        self.assertIn("conflict", " ".join(adapters.fix_sent[0]["findings"]).lower())
        # Exhaust the rounds: still never merged, ends needs-human.
        state = self.state()
        state["prs"]["9"]["fix_rounds"] = 3
        state["prs"]["9"]["fix_job_id"] = None
        self.state_file.write_text(json.dumps(state), encoding="utf-8")
        chain.run()
        self.assertEqual(adapters.merged, [])
        self.assertEqual(self.state()["prs"]["9"]["status"], "needs-human")

    def test_conflict_appearing_before_merge_blocks_merge(self):
        adapters = FakeAdapters([make_pr(9, SHA_A)])
        calls = {"n": 0}

        def flip(reviewer, number, sha):
            if reviewer == "sonnet":
                calls["n"] += 1
                adapters.prs[9]["mergeable"] = "CONFLICTING"
                adapters.prs[9]["mergeStateStatus"] = "DIRTY"

        adapters.on_review = flip
        self.make_chain(adapters).run()
        self.assertEqual(adapters.merged, [])
        self.assertEqual(adapters.fix_sent[0]["job_id"], "prfix-9")

    def test_both_pass_without_boss_ok_waits(self):
        adapters = FakeAdapters([make_pr(4, SHA_A, boss_ok=False)])
        self.make_chain(adapters).run()
        self.assertEqual(adapters.merged, [])
        self.assertEqual(self.state()["prs"]["4"]["status"], "waiting-boss")

    def test_failing_checks_send_fix_round(self):
        adapters = FakeAdapters([make_pr(5, SHA_A,
                                         statusCheckRollup=[{"name": "ci", "conclusion": "FAILURE"}])])
        self.make_chain(adapters).run()
        self.assertEqual(adapters.review_calls, [])
        self.assertEqual(adapters.merged, [])
        self.assertEqual(adapters.fix_sent[0]["job_id"], "prfix-5")

    def test_off_switch_skips_everything(self):
        self.off_switch.write_text("off", encoding="utf-8")
        adapters = FakeAdapters([make_pr(1)])
        summary = self.make_chain(adapters).run()
        self.assertEqual(summary["skipped"], "off")
        self.assertEqual(adapters.review_calls, [])
        self.assertEqual(adapters.merged, [])


class ParserTests(unittest.TestCase):
    def test_parse_pass_and_fix(self):
        self.assertEqual(pc.parse_review_output("ok\nREVIEW: PASS\n")["verdict"], "PASS")
        res = pc.parse_review_output("x\nREVIEW: FIX\n1. bug one\n2. bug two\n")
        self.assertEqual(res["verdict"], "FIX")
        self.assertEqual(res["findings"], ["1. bug one", "2. bug two"])
        self.assertIn("error", pc.parse_review_output("no verdict here"))


if __name__ == "__main__":
    unittest.main()
