#!/usr/bin/env python3
"""supersede_older age tests for device-router/dispatcher.py (PR #6 Opus FAIL fix).

Run from the repo root:
    python device-router/tests/test_supersede_age.py
"""
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
spec = importlib.util.spec_from_file_location("disp_sup", str(ROOT / "device-router" / "dispatcher.py"))
disp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(disp)


class FakeD:
    supersede_older = disp.D.supersede_older

    def __init__(self, jobs):
        self.jobs = jobs
        self.cancelled = []

    def cancel_job(self, c, j, state, reason, notify=True):
        self.cancelled.append((j["id"], state))
        j["state"] = state
        return True


def job(jid, title, state, queued_at, game="lava-gems"):
    return {"id": jid, "title": title, "state": state, "queued_at": queued_at, "game": game,
            "history": [], "attempts": []}


class TestSupersedeAge(unittest.TestCase):
    def test_older_retry_does_not_cancel_newer_job(self):
        old_retry = job("20261226-000001-lava-gems-retry", "lava gems (retry)", "queued", 100)
        newer = job("20261226-000002-lava-gems", "lava gems", "queued", 200)
        d = FakeD({old_retry["id"]: old_retry, newer["id"]: newer})
        d.supersede_older({}, old_retry)
        self.assertEqual(d.cancelled, [], "a newer job must never be superseded by an older retry")
        self.assertEqual(newer["state"], "queued")

    def test_newer_retry_cancels_older_job(self):
        older = job("20261226-000001-lava-gems", "lava gems", "queued", 100)
        new_retry = job("20261226-000003-lava-gems-retry", "lava gems (retry)", "queued", 300)
        d = FakeD({older["id"]: older, new_retry["id"]: new_retry})
        d.supersede_older({}, new_retry)
        self.assertEqual(d.cancelled, [(older["id"], "superseded")])
        self.assertEqual(older["state"], "superseded")

    def test_equal_age_is_not_superseded(self):
        a = job("20261226-000001-lava-gems", "lava gems", "queued", 100)
        b = job("20261226-000001b-lava-gems-retry", "lava gems (retry)", "queued", 100)
        d = FakeD({a["id"]: a, b["id"]: b})
        d.supersede_older({}, b)
        self.assertEqual(d.cancelled, [])

    def test_older_running_job_is_superseded_by_newer_retry(self):
        older = job("20261226-000001-lava-gems", "lava gems", "running", 100)
        new_retry = job("20261226-000003-lava-gems-retry", "lava gems (retry)", "queued", 300)
        d = FakeD({older["id"]: older, new_retry["id"]: new_retry})
        d.supersede_older({}, new_retry)
        self.assertEqual(d.cancelled, [(older["id"], "superseded")])

    def test_is_strictly_older_helper(self):
        self.assertTrue(disp.is_strictly_older({"queued_at": 100}, {"queued_at": 200}))
        self.assertFalse(disp.is_strictly_older({"queued_at": 200}, {"queued_at": 100}))
        self.assertFalse(disp.is_strictly_older({"queued_at": 100}, {"queued_at": 100}))
        self.assertFalse(disp.is_strictly_older({}, {}))

    def test_missing_queued_at_is_not_superseded(self):
        a = job("20261226-000001-lava-gems", "lava gems", "queued", 0)
        b = job("20261226-000001b-lava-gems-retry", "lava gems (retry)", "queued", 0)
        d = FakeD({a["id"]: a, b["id"]: b})
        d.supersede_older({}, b)
        self.assertEqual(d.cancelled, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
