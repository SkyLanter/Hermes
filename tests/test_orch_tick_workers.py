"""Orchestrator tick checks both workers on every tick and reports a worker up/down once."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH = ROOT / "orchestrator"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))
import hyper_wire  # noqa: E402


def status(nuc2="54.8% RAM, 15 jobs", nuc3="61.8% RAM, 17 jobs", queued=0):
    return json.dumps({"enabled": True, "queued": queued, "devices": {
        "nuc": "55.9% RAM, 0 jobs, head only, no dispatched jobs",
        "nuc2": nuc2, "nuc3": nuc3}})


class WorkerTickTest(unittest.TestCase):
    def test_worker_state_is_stable(self):
        self.assertEqual(hyper_wire.worker_state("54.8% RAM, 15 jobs"), "up")
        self.assertEqual(hyper_wire.worker_state("down"), "down")
        self.assertEqual(hyper_wire.worker_state("offline, 0 jobs"), "down")

    def test_worker_state_real_device_router_status_shapes(self):
        # Shapes quoted from the live C:/AI/shared/jobs/device-router-status.json on 2026-12-28
        # (reading only, no write): healthy workers are "<pct>% RAM, <n> jobs" strings.
        self.assertEqual(hyper_wire.worker_state("88.9% RAM, 39 jobs"), "up")
        self.assertEqual(hyper_wire.worker_state("77.9% RAM, 50 jobs"), "up")
        self.assertEqual(hyper_wire.worker_state("online 45% RAM"), "up")
        # The dispatcher writes "offline" when a worker has no live report.
        self.assertEqual(hyper_wire.worker_state("offline"), "down")
        self.assertEqual(hyper_wire.worker_snapshot({
            "nuc": "59.6% RAM, 0 jobs, head only, no dispatched jobs",
            "nuc2": "88.9% RAM, 39 jobs",
            "nuc3": "offline",
            "scar": "not used for dispatch (Dec 22 rule)"}),
            {"nuc2": "up", "nuc3": "down"})

    def test_worker_state_whole_word_negatives(self):
        # "0 failed" and "no errors" are healthy, not down
        self.assertEqual(hyper_wire.worker_state("0 failed jobs, no errors"), "up")
        self.assertEqual(hyper_wire.worker_state("0 errors, 3 jobs"), "up")
        self.assertEqual(hyper_wire.worker_state("ready, 0 failures"), "up")
        # "broken" and "token" must never borrow the "ok" inside them
        self.assertEqual(hyper_wire.worker_state("broken"), "down")
        self.assertEqual(hyper_wire.worker_state("token"), "down")
        # a real failure still reads down
        self.assertEqual(hyper_wire.worker_state("failed: 2 jobs"), "down")
        self.assertEqual(hyper_wire.worker_state("error: unreachable"), "down")

    def test_worker_state_zero_counts_no_up_word(self):
        # "0 failures" / "no failures" with no up word like "ready" must read up, not down.
        for text in ("0 failures", "no failures", "0 stopped jobs", "0 offline", "0 dead",
                     "0 unreachable", "zero errors", "0 fails", "none broken"):
            self.assertEqual(hyper_wire.worker_state(text), "up", text)
        # a real failure count still reads down
        for text in ("failures: 2", "2 failures", "stopped", "dead", "unreachable", "offline",
                     "fails: 3"):
            self.assertEqual(hyper_wire.worker_state(text), "down", text)

    def test_worker_state_down_word_followed_by_no_stays_down(self):
        # a following "no ..." is an explanation of the outage, not a zero count
        for text in ("offline, no heartbeat", "unreachable: no route to host",
                     "stopped - no response", "dead, no ping", "dead no ping",
                     "stopped no response", "offline, no heartbeat, no ping"):
            self.assertEqual(hyper_wire.worker_state(text), "down", text)
        # a trailing zero count still negates ("failures: 0" stays up)
        for text in ("failures: 0", "errors: 0", "0 failures", "no failures", "zero failures"):
            self.assertEqual(hyper_wire.worker_state(text), "up", text)

    def test_worker_state_dict_string_truthy_fields(self):
        for v in ("false", "False", "no", "NO", "0", "", "  ", "off", "down"):
            for key in ("up", "healthy", "ok"):
                self.assertEqual(hyper_wire.worker_state({key: v}), "down", (key, v))
        for v in ("true", "yes", "1", "up", "ok"):
            self.assertEqual(hyper_wire.worker_state({"up": v}), "up", v)
        # the string field wins over the token scan: "up": "false" must never classify as up
        self.assertEqual(hyper_wire.worker_state({"up": "false", "status": "up"}), "down")

    def test_worker_state_normalizes_non_string_values(self):
        self.assertEqual(hyper_wire.worker_state({"up": True}), "up")
        self.assertEqual(hyper_wire.worker_state({"up": False}), "down")
        self.assertEqual(hyper_wire.worker_state({"status": "offline"}), "down")
        self.assertEqual(hyper_wire.worker_state({"state": "down"}), "down")
        self.assertEqual(hyper_wire.worker_state({"ram": 54.8, "jobs": 15}), "up")
        self.assertEqual(hyper_wire.worker_state(54.8), "up")
        for v in ({"weird": {"nested": 1}}, 12, None, "", "0 failed jobs, no errors", "broken"):
            self.assertIn(hyper_wire.worker_state(v), ("up", "down"))
        self.assertEqual(hyper_wire.worker_state(None), "down")
        self.assertEqual(hyper_wire.worker_state(""), "down")
        # scalar value (dict) inside devices never crashes host_tick
        self.assertEqual(hyper_wire.worker_snapshot({"nuc2": {"ram": 54.8}, "nuc3": 12,
                                                     "nuc": "down", "scar": "down"}), {"nuc2": "up", "nuc3": "up"})
        # unrecognized free text no longer returns a 40-char snippet that churns the wake diff
        self.assertEqual(hyper_wire.worker_state({"a": "some long free text that used to churn"}), "down")

    def test_tick_filters_to_real_workers_and_ignores_other_devices(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            od = root / "orchestrator"
            (od / "plans").mkdir(parents=True)
            q = root / "queue"
            q.mkdir()
            sp = root / "device-router-status.json"
            now = [1000.0]
            base = {"enabled": True, "queued": 0, "devices": {
                "nuc": "55.9% RAM, 0 jobs, head only",
                "nuc2": "54.8% RAM, 15 jobs",
                "nuc3": "61.8% RAM, 17 jobs",
                "scar": "30.0% RAM, 1 jobs",
                "acer": "offline"}}
            sp.write_text(json.dumps(base), encoding="utf-8")
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], [])
            st = json.loads((od / "hyper-state.json").read_text(encoding="utf-8"))
            self.assertTrue(st["wake"]["initialized"])
            # non-worker entries (head, scar, acer) are never part of the workers wake snapshot
            self.assertEqual(sorted(hyper_wire.worker_snapshot(base["devices"])), ["nuc2", "nuc3"])
            self.assertEqual(hyper_wire.worker_snapshot(base["devices"]), {"nuc2": "up", "nuc3": "up"})
            # churn in head or non-worker entries, or dict/number values, never triggers a workers change
            churn = dict(base)
            churn["devices"] = {"nuc": "down", "nuc2": "58.2% RAM, 12 jobs",
                                "nuc3": "62.0% RAM, 19 jobs", "scar": "offline", "acer": "down"}
            sp.write_text(json.dumps(churn), encoding="utf-8")
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], [])
            # a real worker going down still fires exactly one workers change
            churn["devices"]["nuc3"] = "down"
            sp.write_text(json.dumps(churn), encoding="utf-8")
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], ["workers"])

    def test_tick_fires_when_worker_reports_negated_text(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            od = root / "orchestrator"
            (od / "plans").mkdir(parents=True)
            q = root / "queue"
            q.mkdir()
            sp = root / "device-router-status.json"
            now = [1000.0]
            sp.write_text(status(nuc2="0 failed jobs, no errors"), encoding="utf-8")
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], [])
            # "broken" must read as down, so the worker going broken is a real change
            sp.write_text(status(nuc2="broken"), encoding="utf-8")
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], ["workers"])
            # back to negated healthy text: one change back
            sp.write_text(status(nuc2="0 failed jobs, no errors"), encoding="utf-8")
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], ["workers"])

    def test_tick_reports_worker_down_then_back_once(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            od = root / "orchestrator"
            (od / "plans").mkdir(parents=True)
            q = root / "queue"
            q.mkdir()
            sp = root / "device-router-status.json"
            now = [1000.0]
            sp.write_text(status(), encoding="utf-8")
            r1 = hyper_wire.host_tick(root, q, now=now[0])
            self.assertEqual(r1["wake"], [])  # baseline tick, silent
            # RAM percent and job counts move every pass: never a wake change
            sp.write_text(status("58.2% RAM, 12 jobs", "70.0% RAM, 19 jobs", queued=3), encoding="utf-8")
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], [])
            # one worker goes down: detected on the very next tick, reported once
            sp.write_text(status(nuc3="down"), encoding="utf-8")
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], ["workers"])
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], [])
            # it comes back: one more change, then silent again
            sp.write_text(status(), encoding="utf-8")
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], ["workers"])
            now[0] += 8
            self.assertEqual(hyper_wire.host_tick(root, q, now=now[0])["wake"], [])


if __name__ == "__main__":
    unittest.main()
