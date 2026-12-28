"""PR #20 piece 2/4 follow-up tests: dispatch as room opens, instant pickup, no avoid lock.

The behavior shipped earlier on main (PR #36 merged, head ec74bdfe, rebased from 6ea98e39).
These tests are written so each one fails if that behavior is reverted:
- advance with no explicit budget must take its slot count from the router status file
  (one piece per ready worker), hold the second piece while the first is in flight, and
  queue the next piece in the same tick room opens;
- the orchestrator run loop (both the normal loop and the proactive loop) must wake from
  watch_inbox and drain a handoff that arrives during the wait, and process_inbox must move
  the consumed file to processed/; fast_pickup and watch_inbox are also tested directly;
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
    devices = devices or {"nuc2": "70% RAM, 13 jobs", "nuc": "50% RAM, head"}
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
            # No ctx budget: room comes from the status file (one ready worker nuc2 with 13 of
            # 14 jobs = one free slot; real free-slot accounting, PR #85).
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
            _status(root, {"nuc2": "70% RAM, 13 jobs", "nuc3": "60% RAM, 13 jobs"})
            (root / "orchestrator" / "plans" / "W-P2.json").write_text(json.dumps(_plan(3)), encoding="utf-8")
            # Each worker has 13 of 14 jobs -> one free slot each, 2 slots in total.
            self.assertEqual(orc.advance(root, queue, results, lambda m: None), 2)
            self.assertEqual(sorted(p.stem for p in queue.glob("*.md")), ["o-p2-p1s1", "o-p2-p1s2"])


class InstantPickupTest(unittest.TestCase):
    def test_fast_pickup_drains_waiting_inbox(self):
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


class RunLoopWiringTest(unittest.TestCase):
    """Drives orc.main() with the real run loops and real process_inbox.

    watch_inbox lands a valid handoff during its wait window, so deleting the
    `not hyper_proactive.watch_inbox(...)` call from either loop makes the handoff
    stay in inbox/ and the test fails.
    """

    HANDOFF = {"id": "w1", "to": "orchestrator", "goal": "do a thing"}

    def _prep(self, td, proactive=False):
        root = Path(td)
        for d in ("inbox", "processed", "plans"):
            (root / "orchestrator" / d).mkdir(parents=True)
        if proactive:
            vault = root / "vault"
            vault.mkdir()
            (root / "ALLOW-PROACTIVE").write_text(str(vault), encoding="utf-8")
        return root

    def _run_main(self, root, proactive, watch_factory):
        od = root / "orchestrator"

        class L:
            def close(self):
                pass

        saved = (orc.advance, orc.write_summary, orc.send_reports, orc.acquire_lock,
                 orc.acquire_lock_wait, orc.release_lock, orc.ask_manager, hp.watch_inbox,
                 sys.argv, sys.modules.get("orchestrator_brain"), sys.modules.get("orchestrator"))
        asked = []
        watch_calls = []

        def fake_ask(root_, ins, recent, cmd, timeout):
            asked.append(ins.get("id"))
            return {"reason": "one", "already_done": False, "subagents": [
                {"piece": "p", "done_means": "x", "kind": "coding", "phase": 1, "needs": []}]}

        def fake_watch(inbox, *a, **k):
            watch_calls.append(str(inbox))
            return watch_factory(inbox)

        orc.advance = lambda *a, **k: 0
        orc.write_summary = lambda *a, **k: None
        orc.send_reports = lambda *a, **k: None
        orc.acquire_lock = lambda *a, **k: L()
        orc.acquire_lock_wait = lambda *a, **k: L()
        orc.release_lock = lambda *a, **k: None
        orc.ask_manager = fake_ask
        hp.watch_inbox = fake_watch
        sys.argv = ["orchestrator.py", "--root", str(root)]
        if proactive:
            fake_brain = types.ModuleType("orchestrator_brain")
            fake_brain.observe = lambda *a, **k: {"budget": 0}
            fake_brain.fresh_budget = lambda *a, **k: 0
            fake_brain.think = lambda *a, **k: ([], "idle")
            fake_brain.apply_round = lambda *a, **k: {"budget": 0}
            sys.modules["orchestrator_brain"] = fake_brain
        else:
            sys.modules.pop("orchestrator_brain", None)
        sys.modules["orchestrator"] = orc  # proactive main() looks itself up as sys.modules[__name__]
        try:
            rc = orc.main()
        finally:
            (orc.advance, orc.write_summary, orc.send_reports, orc.acquire_lock,
             orc.acquire_lock_wait, orc.release_lock, orc.ask_manager, hp.watch_inbox,
             sys.argv, brain_saved, orch_saved) = saved
            if orch_saved is None:
                sys.modules.pop("orchestrator", None)
            else:
                sys.modules["orchestrator"] = orch_saved
            if brain_saved is None:
                sys.modules.pop("orchestrator_brain", None)
            else:
                sys.modules["orchestrator_brain"] = brain_saved
        return rc, asked, watch_calls

    def _check(self, proactive):
        with tempfile.TemporaryDirectory() as td:
            root = self._prep(td, proactive=proactive)
            inbox = root / "orchestrator" / "inbox"
            processed = root / "orchestrator" / "processed"
            state = {"sent": False}

            def watch_factory(inbox_path):
                if not state["sent"]:
                    state["sent"] = True
                    (inbox / "W-1.json").write_text(json.dumps(self.HANDOFF), encoding="utf-8")
                    return True
                return False

            rc, asked, watch_calls = self._run_main(root, proactive, watch_factory)
            self.assertEqual(rc, 0)
            self.assertEqual(asked, ["w1"])
            # The handoff that landed during the wait window was processed by the same run.
            self.assertFalse((inbox / "W-1.json").exists())
            self.assertTrue((processed / "W-1.json").exists())
            self.assertTrue(watch_calls)

    def test_normal_run_loop_drains_handoff_that_lands_during_wait(self):
        self._check(proactive=False)

    def test_proactive_run_loop_drains_handoff_that_lands_during_wait(self):
        self._check(proactive=True)


if __name__ == "__main__":
    unittest.main()
