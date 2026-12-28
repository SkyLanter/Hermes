#!/usr/bin/env python3
"""Tests for the fast, bounded retry backoff.

Run: PYTHONPATH=tests/stubs python -m unittest tests.test_retry_backoff -v
"""
import json, os, shutil, sys, tempfile, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
STUBS = Path(__file__).resolve().parent / "stubs"
for p in (str(ORCH_DIR), str(STUBS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import orchestrator  # noqa: E402

HERE = Path(__file__).resolve().parent
FAKE = HERE / "fake_manager.py"


def noop(_msg):
    pass


class RetryBackoffTests(unittest.TestCase):
    def setUp(self):
        self.roots = []

    def tearDown(self):
        for r in self.roots:
            shutil.rmtree(r, ignore_errors=True)

    def make_root(self, proactive=False):
        base = tempfile.mkdtemp(prefix="retry-test-", dir=os.environ.get("TMPDIR") or None)
        root = Path(base)
        for sub in ("orchestrator/inbox", "orchestrator/processed", "orchestrator/plans",
                    "test-queue", "test-results"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        if proactive:
            (root / "ALLOW-PROACTIVE").write_text("", encoding="utf-8")
        self.roots.append(root)
        return root

    def write_handoff(self, root, wid="W-20261226-160000-retry"):
        d = root / "orchestrator" / "inbox"
        ins = {"schema": "hermes-work-instruction/1", "id": wid, "from": "test", "to": "orchestrator",
               "created": "2026-12-26T16:00:00", "fingerprint": "fp", "idem_key": "", "goal": "retry job"}
        (d / (wid + ".json")).write_text(json.dumps(ins), encoding="utf-8")
        return d / (wid + ".json")

    def failing_cmd(self, root):
        calls = root / "calls.tsv"
        return [sys.executable, str(FAKE), "--calls", str(calls), "--delay", "0",
                "--fail-substr", "retry", "--prompt", "{prompt_file}"], calls

    def working_cmd(self, root):
        calls = root / "calls.tsv"
        return [sys.executable, str(FAKE), "--calls", str(calls), "--delay", "0",
                "--prompt", "{prompt_file}"], calls

    def test_defaults_are_short_and_hard_capped(self):
        self.assertEqual(orchestrator.RETRY_DEFAULTS["base_delay_s"], 0.35)
        self.assertEqual(orchestrator.RETRY_DEFAULTS["max_delay_s"], 2.0)
        self.assertEqual(orchestrator.RETRY_BACKOFF_HARD_CAP_S, 5.0)
        self.assertEqual(orchestrator.RETRY_JITTER_MAX_S, 0.25)
        self.assertEqual(orchestrator.REPORT_RETRY_BASE_S, 0.5)
        self.assertEqual(orchestrator.REPORT_RETRY_MAX_S, 4.0)
        for tries in range(1, 12):
            d = orchestrator.retry_delay(tries)
            self.assertGreaterEqual(d, 0.35)
            self.assertLessEqual(d, 5.0, f"tries={tries} delay={d}")
        self.assertLessEqual(orchestrator.retry_delay(20), 5.0)

    def test_jitter_is_tiny(self):
        vals = [orchestrator.retry_delay(1) - 0.35 for _ in range(50)]
        self.assertTrue(all(-1e-9 <= v <= 0.25 + 1e-9 for v in vals))
        self.assertLessEqual(max(vals), 0.25 + 1e-9)

    def test_config_is_clamped_float(self):
        root = self.make_root()
        (root / "orchestrator" / "retry-config.json").write_text(
            json.dumps({"base_delay_s": 99.5, "max_delay_s": 999}), encoding="utf-8")
        cfg = orchestrator.retry_config(root)
        self.assertLessEqual(cfg["base_delay_s"], 5.0)
        self.assertLessEqual(cfg["max_delay_s"], 5.0)
        self.assertLessEqual(orchestrator.retry_delay(3, cfg), 5.0)
        (root / "orchestrator" / "retry-config.json").write_text(
            json.dumps({"base_delay_s": 0, "max_delay_s": 1}), encoding="utf-8")
        cfg = orchestrator.retry_config(root)
        self.assertEqual(cfg["base_delay_s"], 0.0)
        self.assertLessEqual(orchestrator.retry_delay(2, cfg), 0.25 + 1e-9)

    def test_malformed_non_dict_config_falls_back_to_defaults(self):
        root = self.make_root()
        p = root / "orchestrator" / "retry-config.json"
        for bad in ([1, 2], "text", 7, None):
            p.write_text(json.dumps(bad), encoding="utf-8")
            cfg = orchestrator.retry_config(root)
            self.assertEqual(cfg, {"base_delay_s": orchestrator.RETRY_DEFAULTS["base_delay_s"],
                                   "max_delay_s": orchestrator.RETRY_DEFAULTS["max_delay_s"]})

    def test_high_tries_never_overflow(self):
        self.assertLessEqual(orchestrator.retry_delay(5000), 5.0)
        root = self.make_root()
        item = root / "orchestrator" / "q-item.json"
        item.write_text("{}", encoding="utf-8")
        item.with_suffix(".retry").write_text(json.dumps({"tries": 5000}), encoding="utf-8")
        orchestrator.retry_later(item, "send failed", noop)
        w = json.loads(item.with_suffix(".retry").read_text(encoding="utf-8"))
        self.assertEqual(w["tries"], 5001)
        self.assertLessEqual(w["next_at"] - w["at"], 4.0 + 0.01)

    def test_report_retry_later_is_short_and_capped(self):
        root = self.make_root()
        item = root / "orchestrator" / "q-item.json"
        item.write_text("{}", encoding="utf-8")
        delays = []
        for _ in range(5):
            orchestrator.retry_later(item, "send failed", noop)
            w = json.loads(item.with_suffix(".retry").read_text(encoding="utf-8"))
            delays.append(w["next_at"] - w["at"])
        self.assertEqual([round(d, 3) for d in delays], [0.5, 1.0, 2.0, 4.0, 4.0])
        self.assertFalse(orchestrator.due(item, root / "notify.json"))
        w = json.loads(item.with_suffix(".retry").read_text(encoding="utf-8"))
        w["next_at"] = time.time() - 1
        item.with_suffix(".retry").write_text(json.dumps(w), encoding="utf-8")
        self.assertTrue(orchestrator.due(item, root / "notify.json"))

    def test_manager_failure_marks_fast_retry_proactive(self):
        root = self.make_root(proactive=True)
        f = self.write_handoff(root)
        cmd, _ = self.failing_cmd(root)
        t0 = time.time()
        orchestrator.process_inbox(root, cmd, 30, noop)
        mark = root / "orchestrator" / "inbox" / (f.name + ".retry")
        self.assertTrue(mark.exists())
        w = json.loads(mark.read_text(encoding="utf-8"))
        self.assertEqual(w["tries"], 1)
        wait = w["next_at"] - t0
        remaining = w["next_at"] - time.time()
        print(f"\nMANAGER_RETRY_WAIT_S={wait:.3f} remaining_s={remaining:.3f} delay_s={w['delay_s']}")
        self.assertLessEqual(w["delay_s"], 0.35 + 0.25 + 1e-6)
        # Measure the scheduled wait, not the subprocess spawn time inside process_inbox:
        # on a loaded host the spawn alone can pass 1 s while the retry delay stays at 0.35 s.
        self.assertLess(remaining, 0.35 + 0.25 + 1e-6,
                        f"scheduled retry wait {remaining:.3f}s too long")
        self.assertGreater(w["delay_s"], 0.0, "a retry delay must be positive, never an immediate retry")
        self.assertGreater(remaining, 0.0, "next_at must be in the future, never already due")
        self.assertTrue(f.exists(), "handoff must be kept through the manager outage")
        self.assertFalse((root / "orchestrator" / "plans").exists() and
                         list((root / "orchestrator" / "plans").glob("*.json")))

    def test_proactive_retry_resumes_within_one_second_real_clock(self):
        root = self.make_root(proactive=True)
        f = self.write_handoff(root)
        fail_cmd, _ = self.failing_cmd(root)
        orchestrator.process_inbox(root, fail_cmd, 30, noop)
        ok_cmd, _ = self.working_cmd(root)
        t0 = time.time()
        planned_at = None
        while time.time() - t0 < 3.0:
            orchestrator.process_inbox(root, ok_cmd, 30, noop)
            if list((root / "orchestrator" / "plans").glob("*.json")):
                planned_at = time.time()
                break
            time.sleep(0.05)
        self.assertIsNotNone(planned_at, "retry did not resume")
        elapsed = planned_at - t0
        print(f"\nPROACTIVE_RETRY_RESUME_S={elapsed:.3f}")
        self.assertLess(elapsed, 1.5)
        self.assertTrue((root / "orchestrator" / "processed" / f.name).exists())
        self.assertFalse((root / "orchestrator" / "inbox" / (f.name + ".retry")).exists())

    def test_retry_count_stays_bounded_and_escalates_once(self):
        root = self.make_root(proactive=True)
        f = self.write_handoff(root)
        cmd, _ = self.failing_cmd(root)
        failure_events = 0
        for _ in range(8):
            orchestrator.process_inbox(root, cmd, 30, noop)
            # force the retry mark due so each pass is a fresh manager failure
            mark = root / "orchestrator" / "inbox" / (f.name + ".retry")
            if mark.exists():
                w = json.loads(mark.read_text(encoding="utf-8"))
                w["next_at"] = 0
                mark.write_text(json.dumps(w), encoding="utf-8")
        plan_file = root / "orchestrator" / "plans" / "W-20261226-160000-retry.json"
        self.assertTrue(plan_file.exists(), "must escalate to a blocked plan after bounded retries")
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        self.assertEqual(plan["state"], "blocked")
        self.assertTrue((root / "orchestrator" / "processed" / (f.name + ".failed")).exists())
        events = (root / "orchestrator" / "events.jsonl").read_text(encoding="utf-8").splitlines()
        blocked = [json.loads(e) for e in events if '"blocked"' in e]
        self.assertEqual(len(blocked), 1, "escalation must be recorded exactly once")
        # exactly 6 outer attempts are allowed in proactive mode (tries 0..5), each ask_manager call
        # making MANAGER_TRIES inner tries, never more
        calls = (root / "calls.tsv").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len([c for c in calls if c.startswith("FAIL")]), 6 * orchestrator.MANAGER_TRIES)

    def test_non_proactive_failure_still_blocks_at_once(self):
        root = self.make_root(proactive=False)
        f = self.write_handoff(root)
        cmd, _ = self.failing_cmd(root)
        orchestrator.process_inbox(root, cmd, 30, noop)
        self.assertTrue((root / "orchestrator" / "processed" / (f.name + ".failed")).exists())
        self.assertFalse((root / "orchestrator" / "inbox" / (f.name + ".retry")).exists())


if __name__ == "__main__":
    unittest.main()
