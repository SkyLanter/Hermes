"""Tests for the PR #20 review fixes: live host wiring and the wake change report.

Covers: hyper_proactive.dispatch_ready dispatches through hyper_active.dispatch_open,
orchestrator.advance calls hyper_wire.host_tick (wake changes, workflow relaunch through
real plan files), and restricted host names are refused.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "orchestrator"))
import hyper_active as h  # noqa: E402
import hyper_proactive as hp  # noqa: E402
import hyper_wire as hw  # noqa: E402


class HostWireTest(unittest.TestCase):
    def test_dispatch_ready_uses_dispatch_open(self):
        with tempfile.TemporaryDirectory() as d:
            q = Path(d)
            plan = {"work_id": "W-1", "briefs": [{"stem": "a-p1", "phase": 1}, {"stem": "b-p1", "phase": 1}]}
            wrote = []

            def writer(b, target):
                wrote.append(b["stem"])
                target.write_text("brief", encoding="utf-8")

            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            out = hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health)
            self.assertEqual(out, ["a-p1"])
            self.assertEqual(wrote, ["a-p1"])
            self.assertTrue(plan["briefs"][0]["queued"])
            self.assertFalse(plan["briefs"][1].get("queued"))
            out2 = hp.dispatch_ready(plan, {}, q, writer, slots=2, health=health)
            self.assertEqual(out2, ["b-p1"])
            # A restricted worker host is refused by dispatch_open: nothing is written.
            plan2 = {"work_id": "W-2", "briefs": [{"stem": "c-p1", "phase": 1}]}
            bad = {"ok": True, "workers": ["scar"], "why": "ok"}
            self.assertEqual(hp.dispatch_ready(plan2, {}, q, writer, slots=1, health=bad), [])
            self.assertFalse(plan2["briefs"][0].get("queued"))

    def test_host_tick_wake_and_relaunch(self):
        with tempfile.TemporaryDirectory() as d:
            root, od = Path(d), Path(d) / "orchestrator"
            (od / "plans").mkdir(parents=True)
            q = root / "queue"
            q.mkdir()
            pf = od / "plans" / "W-1.json"
            pf.write_text(json.dumps({"work_id": "W-1", "state": "blocked", "note": "worker timed out",
                                      "briefs": [], "count": 1}), encoding="utf-8")
            log = []
            r1 = hw.host_tick(root, q, log=log.append, now=100)
            self.assertEqual(r1["wake"], [])
            # Workflow adapter flips the blocked transient plan back to running on disk.
            self.assertEqual(json.loads(pf.read_text())["state"], "running")
            self.assertTrue((od / "hyper-state.json").exists())
            # Next tick: a real plan state change is reported at once.
            plan = json.loads(pf.read_text())
            plan["state"] = "done"
            pf.write_text(json.dumps(plan), encoding="utf-8")
            log2 = []
            r2 = hw.host_tick(root, q, log=log2.append, now=200)
            self.assertEqual(r2["wake"], ["plans"])
            self.assertIn("HYPER CHANGE plans", log2)

    def test_host_tick_providers_and_bad_entries(self):
        with tempfile.TemporaryDirectory() as d:
            root, od = Path(d), Path(d) / "orchestrator"
            od.mkdir(parents=True)
            q = root / "queue"
            q.mkdir()
            (od / "providers.json").write_text(json.dumps([
                {"name": "slow", "latency_ms": 900}, {"name": "fast", "latency_ms": 100},
                {"name": "broken", "latency_ms": None}, "junk"]), encoding="utf-8")
            r = hw.host_tick(root, q, now=100)
            self.assertEqual(r["provider_order"], ["fast", "slow"])
            self.assertIsNone(r["route_error"])

    def test_wake_restricted_label_and_transient_killed(self):
        self.assertTrue(h.wf.is_restricted_host("scar.local"))
        self.assertFalse(h.wf.is_restricted_host("nuc2"))
        self.assertEqual(h.dispatch_open([{"id": "A"}], [{"host": "192.168.1.5", "name": "scar"}],
                                         lambda w: 1, lambda host, i: None), [])
        self.assertEqual(h.dispatch_open([{"id": "A"}], [{"name": "nuc2"}],
                                         lambda w: 1, lambda host, i: None), [("nuc2", "A")])
        self.assertFalse(h.wf.relaunch_block_reason(
            {"work_id": "W-1", "state": "blocked", "note": "killed by Boss"}, {}, 100) is None)


if __name__ == "__main__":
    unittest.main()
