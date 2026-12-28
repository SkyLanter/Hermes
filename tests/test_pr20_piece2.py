"""PR #20 piece 2/4 follow-up tests: dispatch as room opens, instant pickup, no avoid lock.

The behavior shipped earlier on main (PR #36 merged, head ec74bdfe, rebased from 6ea98e39).
These tests are written so each one fails if that behavior is reverted:
- advance with no explicit budget must take its slot count from the router status file
  (one piece per ready worker), hold the second piece while the first is in flight, and
  queue the next piece in the same tick room opens;
- fast_pickup must drain the inbox, remove the consumed file, and keep watching the
  wait window; watch_inbox must wake as soon as an instruction lands;
- a piece whose avoid_device/avoid list names the only ready worker must still be queued.
"""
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


def _status(root, devices=None):
    devices = devices or {"nuc2": "70% RAM, 0 jobs", "nuc": "50% RAM, head"}
    p = root / "device-router-status.json"
    p.write_text(json.dumps({"enabled": True, "devices": devices}), encoding="utf-8")


def _plan(n=3):
    return {"work_id": "W-P2", "goal": "g", "state": "running", "briefs": [
        {"stem": f"o-p2-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}", "queued": False,
         "done_means": "proof", "avoid_device": "nuc2", "avoid": ["nuc2", "nuc3"]} for i in range(1, n + 1)]}


def _mark_done(results, stem, device="nuc2"):
    d = results / f"20261226-job-{stem}"
    d.mkdir(parents=True, exist_ok=True)
    (d / "status.json").write_text(json.dumps({"state": "done", "device": device}), encoding="utf-8")
    (d / "result.md").write_text("Verdict: PASS\n", encoding="utf-8")


class NoAvoidLockTest(unittest.TestCase):
    def test_advance_queues_piece_whose_avoid_names_the_only_ready_worker(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            # nuc2 is the only ready worker and nuc is the head: the piece avoids nuc2 and nuc3.
            _status(root, {"nuc2": "70% RAM, 0 jobs", "nuc": "50% RAM, head"})
            plan = _plan(1)
            (root / "orchestrator" / "plans" / "W-P2.json").write_text(json.dumps(plan), encoding="utf-8")
            logs = []
            # No ctx budget: the slot count must come from the router status file.
            self.assertEqual(orc.advance(root, queue, results, logs.append), 1)
            self.assertEqual([p.stem for p in queue.glob("*.md")], ["o-p2-p1s1"])
            txt = (queue / "o-p2-p1s1.md").read_text(encoding="utf-8")
            self.assertNotIn("avoid_device", txt)
            self.assertFalse(any(line.startswith("avoid") for line in txt.splitlines()))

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
    def _setup(self, td, n=3):
        root = Path(td)
        (root / "orchestrator" / "plans").mkdir(parents=True)
        queue, results = root / "test-queue", root / "test-results"
        queue.mkdir()
        results.mkdir()
        _status(root)
        (root / "orchestrator" / "plans" / "W-P2.json").write_text(json.dumps(_plan(n)), encoding="utf-8")
        return root, queue, results

    def test_advance_dispatches_one_piece_at_a_time_as_room_opens(self):
        with tempfile.TemporaryDirectory() as td:
            root, queue, results = self._setup(td)
            logs = []
            # No ctx budget: room comes from the status file (one ready worker nuc2 = one slot).
            self.assertEqual(orc.advance(root, queue, results, logs.append), 1)
            self.assertEqual([p.stem for p in queue.glob("*.md")], ["o-p2-p1s1"])
            # While p1s1 is in flight the next piece must stay held even with another tick.
            self.assertEqual(orc.advance(root, queue, results, logs.append), 0)
            self.assertEqual([p.stem for p in queue.glob("*.md")], ["o-p2-p1s1"])
            # Room opens -> the next piece is queued in the same tick, one at a time.
            _mark_done(results, "o-p2-p1s1")
            self.assertEqual(orc.advance(root, queue, results, logs.append), 1)
            self.assertEqual(sorted(p.stem for p in queue.glob("*.md")), ["o-p2-p1s1", "o-p2-p1s2"])
            # And p1s3 still waits for p1s2.
            self.assertEqual(orc.advance(root, queue, results, logs.append), 0)

    def test_advance_with_two_ready_workers_opens_two_slots(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            _status(root, {"nuc2": "70% RAM, 0 jobs", "nuc3": "60% RAM, 0 jobs"})
            (root / "orchestrator" / "plans" / "W-P2.json").write_text(json.dumps(_plan(3)), encoding="utf-8")
            self.assertEqual(orc.advance(root, queue, results, lambda m: None), 2)
            self.assertEqual(sorted(p.stem for p in queue.glob("*.md")), ["o-p2-p1s1", "o-p2-p1s2"])


class InstantPickupTest(unittest.TestCase):
    def test_fast_pickup_drains_inbox_and_consumes_the_file(self):
        with tempfile.TemporaryDirectory() as td:
            od = Path(td)
            inbox = od / "inbox"
            inbox.mkdir()
            f = inbox / "W-1.json"
            f.write_text("{}", encoding="utf-8")
            calls = []

            def drain():
                calls.append("drain")
                f.unlink(missing_ok=True)

            self.assertEqual(hp.fast_pickup(od, drain, wait_s=0), 1)
            self.assertEqual(len(calls), 1)
            self.assertFalse(f.exists())

    def test_fast_pickup_watches_wait_window_and_drains_new_arrival(self):
        with tempfile.TemporaryDirectory() as td:
            od = Path(td)
            inbox = od / "inbox"
            inbox.mkdir()
            now = [0.0]
            drained = []
            sent = [False]

            def clock():
                return now[0]

            def sleep(s):
                now[0] += s
                if now[0] >= 1.0 and not sent[0]:
                    sent[0] = True
                    (inbox / "W-2.json").write_text("{}", encoding="utf-8")

            def drain():
                drained.append(sorted(p.name for p in inbox.glob("*.json")))
                for p in inbox.glob("*.json"):
                    p.unlink()

            self.assertEqual(hp.fast_pickup(od, drain, wait_s=3, poll_s=0.5, clock=clock, sleep=sleep), 1)
            self.assertEqual(drained, [["W-2.json"]])
            self.assertEqual(list(inbox.glob("*.json")), [])

    def test_watch_inbox_returns_true_as_soon_as_work_lands(self):
        with tempfile.TemporaryDirectory() as td:
            inbox = Path(td) / "inbox"
            inbox.mkdir()
            now = [0.0]

            def clock():
                return now[0]

            def sleep(s):
                now[0] += s
                if now[0] >= 0.5:
                    (inbox / "W-3.json").write_text("{}", encoding="utf-8")

            self.assertTrue(hp.watch_inbox(inbox, wait_s=3, poll_s=0.5, clock=clock, sleep=sleep))
            self.assertAlmostEqual(now[0], 0.5)

    def test_watch_inbox_returns_false_at_deadline_when_nothing_lands(self):
        with tempfile.TemporaryDirectory() as td:
            inbox = Path(td) / "inbox"
            inbox.mkdir()
            now = [0.0]

            def clock():
                return now[0]

            def sleep(s):
                now[0] += s

            self.assertFalse(hp.watch_inbox(inbox, wait_s=1, poll_s=0.5, clock=clock, sleep=sleep))
            self.assertAlmostEqual(now[0], 1.0)


if __name__ == "__main__":
    unittest.main()
