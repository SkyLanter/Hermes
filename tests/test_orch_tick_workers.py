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
