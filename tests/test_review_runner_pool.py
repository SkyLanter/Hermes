import json
import os
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "orchestrator"))
import review_runner as rr


class ReviewPool(unittest.TestCase):
    def setUp(self):
        self.rev = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, HERMES_REVIEW_SLOTS="4"))
        for key in ("HERMES_REVIEW_SLOT", "HERMES_REVIEW_SLOTS_DIR", "HERMES_REVIEW_SLOT_AT"):
            os.environ.pop(key, None)

    def test_capacity_and_release(self):
        for n in range(4):
            self.assertFalse(rr.pool_busy(self.rev, max_slots=4))
            self.assertEqual(rr.acquire_slot(self.rev, f"W-{n}", max_slots=4), n)
        self.assertTrue(rr.pool_busy(self.rev, 4))
        self.assertTrue(rr.busy(self.rev, 4))
        self.assertIsNone(rr.acquire_slot(self.rev, "extra", max_slots=4))
        rr.release_slot(self.rev, 2)
        self.assertFalse(rr.pool_busy(self.rev, 4))
        self.assertEqual(rr.free_slots(self.rev, 4), 1)
        self.assertEqual(rr.acquire_slot(self.rev, "extra", max_slots=4), 2)

    def test_stale_takeover_under_contention(self):
        rr.acquire_slot(self.rev, "old", now=time.time() - rr.REVIEW_BUSY_TIMEOUT_S - 1)
        with ThreadPoolExecutor(8) as workers:
            results = list(workers.map(lambda i: rr.acquire_slot(self.rev, str(i), max_slots=1), range(8)))
        self.assertEqual(results.count(0), 1)
        self.assertEqual(results.count(None), 7)
        self.assertEqual(rr.active_slots(self.rev)[0]["work_id"], str(results.index(0)))

    def test_completed_result_and_late_cleanup(self):
        out = self.rev / "old.json"
        rr.acquire_slot(self.rev, "old", out)
        out.touch()
        self.assertFalse(rr.pool_busy(self.rev, 1))
        self.assertEqual(rr.acquire_slot(self.rev, "new"), 0)
        rr.release_slot(self.rev, 0, expected_out=out)
        self.assertTrue(rr.pool_busy(self.rev, 1))

    def test_detached_cleanup(self):
        for use_env in (True, False):
            out = self.rev / f"review-{use_env}.json"
            with patch.object(rr.subprocess, "Popen") as spawn:
                rr.start(self.rev, {"work_id": "W"}, {}, out)
            env = spawn.call_args.kwargs["env"]
            self.assertEqual(env["HERMES_REVIEW_SLOT"], "0")
            self.assertEqual(env["HERMES_REVIEW_SLOTS_DIR"], str(self.rev / "slots"))
            lock = self.rev / "slots" / "slot-0.lock"
            self.assertEqual(json.loads(lock.read_text())["work_id"], "W")
            marker = out.with_suffix(".slot")
            self.assertEqual(json.loads(marker.read_text()), {"slot": 0})
            with patch.dict(os.environ, env if use_env else {}):
                # Missing review material yields an error verdict without invoking a CLI.
                result = rr.run(out.with_suffix(".plan"), out.with_suffix(".settings"), out)
            self.assertEqual(result["status"], "error")
            self.assertFalse(lock.exists())
            self.assertFalse(marker.exists())

    def test_full_pool_and_failed_spawn(self):
        os.environ["HERMES_REVIEW_SLOTS"] = "0"
        self.assertEqual(rr.slot_limit(), 1)
        out = self.rev / "W.json"
        rr.acquire_slot(self.rev, "other")
        with patch.object(rr.subprocess, "Popen", side_effect=OSError) as spawn:
            with self.assertRaisesRegex(RuntimeError, "review slot pool full: all 1 slots busy"):
                rr.start(self.rev, {"work_id": "W"}, {}, out)
            spawn.assert_not_called()
            rr.release_slot(self.rev, 0)
            with self.assertRaises(OSError):
                rr.start(self.rev, {"work_id": "W"}, {}, out)
        self.assertFalse(rr.pool_busy(self.rev))
        self.assertFalse(out.with_suffix(".slot").exists())

    def test_legacy_busy(self):
        (self.rev / "W.plan").touch()
        rr.acquire_slot(self.rev, "W", self.rev / "W.json")
        self.assertTrue(rr.busy(self.rev))
        self.assertFalse(rr.pool_busy(self.rev, max_slots=4))
