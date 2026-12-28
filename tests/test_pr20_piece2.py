"""PR #20 piece 2/4 tests: dispatch as room opens, instant pickup, no avoid lock."""
import json, os, sys, tempfile, time, types, unittest
from pathlib import Path
SRC = Path(__file__).resolve().parents[1] / "orchestrator"
sys.path.insert(0, str(SRC))
import hyper_proactive as hp


def _load_orchestrator():
    added = []
    if "review_gate" not in sys.modules:
        g = types.ModuleType("review_gate")
        g.load_settings = lambda p: {}
        g.collect = lambda *a, **k: None
        g.sticky = lambda plan: False
        g.reason = lambda plan: ""
        g.tick = lambda plan, cfg, slot_busy=False, refuse=None, start_review=None: "done"
        g.filter_reports = lambda plan, reports, cfg, name: reports
        g.result_tag = lambda plan, cfg: "result"
        g.status_line = lambda plan: ""
        sys.modules["review_gate"] = g
        added.append("review_gate")
    if "review_runner" not in sys.modules:
        r = types.ModuleType("review_runner")
        r.busy = lambda d: False
        r.unsupported = lambda rv: ""
        r.launch = lambda od, pl, folders: None
        sys.modules["review_runner"] = r
        added.append("review_runner")
    was = sys.modules.pop("orchestrator", None)
    import orchestrator
    for n in added:
        sys.modules.pop(n, None)
    if was is None:
        sys.modules.pop("orchestrator", None)
    else:
        sys.modules["orchestrator"] = was
    return orchestrator


orc = _load_orchestrator()


def _status(root):
    p = root / "device-router-status.json"
    p.write_text(json.dumps({"enabled": True, "devices": {"nuc2": "70% RAM, 0 jobs", "nuc": "50% RAM, head"}}),
                 encoding="utf-8")


def _plan(n=3):
    return {"work_id": "W-P2", "goal": "g", "state": "running", "briefs": [
        {"stem": f"o-p2-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}", "queued": False,
         "done_means": "proof", "avoid_device": "nuc2", "avoid": ["nuc2", "nuc3"]} for i in range(1, n + 1)]}


class NoAvoidLockTest(unittest.TestCase):
    def test_dispatch_ready_ignores_avoid_marks(self):
        with tempfile.TemporaryDirectory() as td:
            q, plan = Path(td), _plan(2)
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            out = hp.dispatch_ready(plan, {}, q, lambda b, t: t.write_text(b["stem"]), slots=1, health=health)
            self.assertEqual(out, ["o-p2-p1s1"])  # avoid_device nuc2 did not hold the piece back
            out = hp.dispatch_ready(plan, {"o-p2-p1s1": True}, q, lambda b, t: t.write_text(b["stem"]),
                                    slots=1, health=health)
            self.assertEqual(out, ["o-p2-p1s2"])


class RoomOpensTest(unittest.TestCase):
    def test_advance_dispatches_one_piece_as_room_opens(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            _status(root)
            plan = _plan(3)
            (root / "orchestrator" / "plans" / "W-P2.json").write_text(json.dumps(plan), encoding="utf-8")
            logs = []
            # ctx=None: the one-slot limit must come from the router status file (only nuc2 is
            # a ready worker there), not from an explicit budget override.
            self.assertEqual(orc.advance(root, queue, results, logs.append, None), 1)
            self.assertEqual([p.stem for p in queue.glob("*.md")], ["o-p2-p1s1"])
            txt = (queue / "o-p2-p1s1.md").read_text(encoding="utf-8")
            self.assertNotIn("avoid_device", txt)
            # room opens -> next piece picked up at once, still one at a time
            d = results / "20261226-job-o-p2-p1s1"
            d.mkdir()
            (d / "status.json").write_text(json.dumps({"state": "done", "device": "nuc2"}), encoding="utf-8")
            (d / "result.md").write_text("Verdict: PASS\n", encoding="utf-8")
            self.assertEqual(orc.advance(root, queue, results, logs.append, None), 1)
            self.assertEqual(sorted(p.stem for p in queue.glob("*.md")), ["o-p2-p1s1", "o-p2-p1s2"])

    def test_advance_holds_when_no_ready_worker_in_status(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            (root / "device-router-status.json").write_text(json.dumps(
                {"enabled": True, "devices": {"nuc2": "70% RAM, no room", "nuc": "50% RAM, head"}}),
                encoding="utf-8")
            plan = _plan(2)
            (root / "orchestrator" / "plans" / "W-P2.json").write_text(json.dumps(plan), encoding="utf-8")
            self.assertEqual(orc.advance(root, queue, results, [].append, None), 0)
            self.assertEqual(list(queue.glob("*.md")), [])

    def test_fast_pickup_takes_queued_work_at_once(self):
        with tempfile.TemporaryDirectory() as td:
            od = Path(td)
            inbox = od / "inbox"
            inbox.mkdir()
            (inbox / "W-1.json").write_text("{}", encoding="utf-8")
            self.assertTrue(hp.inbox_ready(inbox))
            calls = []

            def drain():
                calls.append(1)
                for f in inbox.glob("*.json"):
                    f.unlink()

            self.assertEqual(hp.fast_pickup(od, drain, wait_s=0), 1)
            self.assertEqual(len(calls), 1)
            self.assertFalse((inbox / "W-1.json").exists())

    def test_fast_pickup_drains_arrival_during_wait_window(self):
        with tempfile.TemporaryDirectory() as td:
            od = Path(td)
            inbox = od / "inbox"
            inbox.mkdir()
            (inbox / "W-1.json").write_text("{}", encoding="utf-8")
            t, arrived, calls = [0.0], [False], []

            def clock():
                return t[0]

            def sleep(s):
                t[0] += s
                if not arrived[0]:
                    arrived[0] = True
                    (inbox / "W-2.json").write_text("{}", encoding="utf-8")

            def drain():
                calls.append(1)
                for f in inbox.glob("*.json"):
                    f.unlink()

            self.assertEqual(hp.fast_pickup(od, drain, wait_s=1.0, poll_s=0.5, clock=clock, sleep=sleep), 2)
            self.assertEqual(len(calls), 2)
            self.assertFalse(list(inbox.glob("*.json")))


if __name__ == "__main__":
    unittest.main()
