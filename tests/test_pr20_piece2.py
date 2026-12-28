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
    def test_brief_text_drops_avoid_hints(self):
        plan = {"work_id": "W-P2", "goal": "g", "context": "", "boss_words": "", "priority": "normal"}
        b = {"stem": "o-p2-p1s1", "kind": "coding", "phase": 1, "piece": "p", "done_means": "d",
             "avoid_device": "nuc2", "avoid": ["nuc2"]}
        text = orc.brief_text(plan, b, [])
        self.assertNotIn("avoid_device", text)
        self.assertFalse(any(line.startswith("avoid") for line in text.splitlines()))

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
            self.assertEqual(orc.advance(root, queue, results, logs.append, {"budget": 1}), 1)
            self.assertEqual([p.stem for p in queue.glob("*.md")], ["o-p2-p1s1"])
            txt = (queue / "o-p2-p1s1.md").read_text(encoding="utf-8")
            self.assertNotIn("avoid_device", txt)
            # room opens -> next piece picked up at once, still one at a time
            d = results / "20261226-job-o-p2-p1s1"
            d.mkdir()
            (d / "status.json").write_text(json.dumps({"state": "done", "device": "nuc2"}), encoding="utf-8")
            (d / "result.md").write_text("Verdict: PASS\n", encoding="utf-8")
            self.assertEqual(orc.advance(root, queue, results, logs.append, {"budget": 1}), 1)
            self.assertEqual(sorted(p.stem for p in queue.glob("*.md")), ["o-p2-p1s1", "o-p2-p1s2"])

    def test_fast_pickup_takes_queued_work_at_once(self):
        with tempfile.TemporaryDirectory() as td:
            od = Path(td)
            (od / "inbox").mkdir()
            (od / "inbox" / "W-1.json").write_text("{}", encoding="utf-8")
            self.assertTrue(hp.inbox_ready(od / "inbox"))
            self.assertEqual(hp.fast_pickup(od, lambda: None, wait_s=0), 1)


if __name__ == "__main__":
    unittest.main()
