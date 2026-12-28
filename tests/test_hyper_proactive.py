#!/usr/bin/env python3
"""Tests for hyper proactive round 2, orchestrator side (PR #25).

Covers fast pickup, dispatch-as-room-opens (never pile briefs), auto-relaunch of
failed pieces, worker preflight before dispatch, and one report line per merged PR.

Run: python -m unittest discover -s tests -v
"""
import json, os, sys, tempfile, threading, time, types, unittest
from pathlib import Path

SRC = Path(os.environ.get("ORCH_SRC_DIR", str(Path(__file__).resolve().parents[1] / "orchestrator")))
sys.path.insert(0, str(SRC))
import hyper_proactive as hp


def _load_orchestrator():
    """orchestrator.py imports the live review_gate module, which is not in this repo copy.
    Stub it only while importing, then restore sys.modules so other tests get the real ones."""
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
    was_orchestrator = sys.modules.pop("orchestrator", None)
    import orchestrator
    for name in added:
        sys.modules.pop(name, None)
    # leave other test modules free to import orchestrator again with their own stubs
    if was_orchestrator is None:
        sys.modules.pop("orchestrator", None)
    else:
        sys.modules["orchestrator"] = was_orchestrator
    return orchestrator


orc = _load_orchestrator()


class FakeClock:
    def __init__(self):
        self.t = 0.0
        self.on_sleep = None

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s
        if self.on_sleep:
            self.on_sleep(self.t)


def write_status(path, devices, enabled=True):
    path.write_text(json.dumps({"at": "2026-12-26 15:00:00", "enabled": enabled, "devices": devices}), encoding="utf-8")


class FastPickupTest(unittest.TestCase):
    def test_fast_pickup_takes_a_new_handoff_within_two_seconds(self):
        with tempfile.TemporaryDirectory() as td:
            od = Path(td)
            inbox = od / "inbox"
            inbox.mkdir()
            (inbox / "first.json").write_text("{}", encoding="utf-8")
            clock, seen = FakeClock(), []

            def drain():
                for f in list(inbox.glob("*.json")):
                    seen.append(round(clock(), 1))
                    f.unlink()

            def arrive(t):
                if t >= 0.5 and not (inbox / "second.json").exists() and len(seen) == 1:
                    (inbox / "second.json").write_text("{}", encoding="utf-8")

            clock.on_sleep = arrive
            passes = hp.fast_pickup(od, drain, wait_s=hp.FAST_PICKUP_S, poll_s=0.2, clock=clock, sleep=clock.sleep)
            self.assertEqual(passes, 2)
            self.assertEqual(seen[0], 0.0)
            self.assertLessEqual(seen[1] - 0.5, 0.2)  # taken on the next poll, not after the whole window
            self.assertLessEqual(seen[1], hp.FAST_PICKUP_S)
            self.assertEqual(list(inbox.glob("*.json")), [])

    def test_watch_inbox_real_time_arrival(self):
        with tempfile.TemporaryDirectory() as td:
            inbox = Path(td) / "inbox"
            inbox.mkdir()
            threading.Timer(0.15, lambda: (inbox / "late.json").write_text("{}", encoding="utf-8")).start()
            t0 = time.monotonic()
            self.assertTrue(hp.watch_inbox(inbox, wait_s=1.5, poll_s=0.05))
            self.assertLess(time.monotonic() - t0, 1.0)
            (inbox / "late.json").unlink()
            self.assertFalse(hp.watch_inbox(inbox, wait_s=0.0, poll_s=0.05))

    def test_retry_marked_handoff_is_not_picked_early(self):
        with tempfile.TemporaryDirectory() as td:
            inbox = Path(td)
            (inbox / "a.json").write_text("{}", encoding="utf-8")
            (inbox / "a.json.retry").write_text(json.dumps({"next_at": time.time() + 60}), encoding="utf-8")
            self.assertFalse(hp.inbox_ready(inbox))


class PreflightTest(unittest.TestCase):
    def test_fresh_status_with_ready_worker(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "device-router-status.json"
            write_status(p, {"nuc": "66.3% RAM, 0 jobs, head only", "scar": "not used for dispatch (Dec 22 rule)",
                             "nuc2": "76.3% RAM, 8 jobs", "nuc3": "74.5% RAM, 23 jobs"})
            now = p.stat().st_mtime + 1
            r = hp.worker_preflight(p, now=now)
            self.assertTrue(r["ok"], r)
            self.assertEqual(sorted(r["workers"]), ["nuc2", "nuc3"])

    def test_stale_missing_offline_and_disabled_status_block(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "device-router-status.json"
            self.assertFalse(hp.worker_preflight(p)["ok"])
            write_status(p, {"nuc2": "76.3% RAM, 8 jobs"})
            self.assertFalse(hp.worker_preflight(p, now=p.stat().st_mtime + hp.HEALTH_MAX_AGE_S + 5)["ok"])
            write_status(p, {"nuc2": "offline", "scar": "not used for dispatch", "nuc": "66% RAM, 0 jobs"})
            self.assertFalse(hp.worker_preflight(p)["ok"])
            write_status(p, {"nuc2": "76.3% RAM, 8 jobs"}, enabled=False)
            self.assertFalse(hp.worker_preflight(p)["ok"])

    def test_preflight_is_fast(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "device-router-status.json"
            write_status(p, {"nuc2": "76.3% RAM, 8 jobs"})
            t0 = time.monotonic()
            for _ in range(20):
                hp.worker_preflight(p)
            self.assertLess(time.monotonic() - t0, 1.0)

    def test_preflight_reports_real_free_slots_per_worker(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "device-router-status.json"
            write_status(p, {
                "nuc": "54.2% RAM, 0 jobs, head only, no dispatched jobs",
                "scar": "not used for dispatch (Dec 22 rule)",
                "nuc2": "50.9% RAM, 12 jobs",
                "nuc3": "44.6% RAM, 12 jobs",
                "nuc4": "93.5% RAM, 3 jobs",     # at or above the 92% RAM gate: no room, not ready
                "nuc5": "44.0% RAM, 20 jobs",    # over the hard 14 job cap: ready but 0 free slots
                "nuc6": "44.0% RAM",             # no job count: old one-slot default
            })
            now = p.stat().st_mtime + 1
            r = hp.worker_preflight(p, now=now)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["free_slots"]["nuc2"], 2)
            self.assertEqual(r["free_slots"]["nuc3"], 2)
            self.assertEqual(r["free_slots"]["nuc5"], 0)
            self.assertEqual(r["free_slots"]["nuc6"], 1)
            self.assertNotIn("nuc", r["free_slots"])
            self.assertNotIn("scar", r["free_slots"])
            self.assertNotIn("nuc4", r["workers"])
            self.assertNotIn("nuc4", r["free_slots"])
            self.assertEqual(hp.device_load("50.9% RAM, 12 jobs"), (50.9, 12))
            self.assertEqual(hp.device_load("not used for dispatch"), (None, None))
            self.assertEqual(hp.free_slots_for("76.3% RAM, 8 jobs"), 6)
            self.assertEqual(hp.free_slots_for("93.5% RAM, 0 jobs"), 0)


class DispatchTest(unittest.TestCase):
    def _plan(self, n=3):
        return {"work_id": "W-1", "goal": "test goal", "state": "running", "briefs": [
            {"stem": f"o-x-p1s{i}", "phase": 1, "kind": "coding", "piece": f"piece {i}", "queued": False}
            for i in range(1, n + 1)]}

    def test_dispatch_one_at_a_time_as_room_opens(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            plan, passed = self._plan(), {}
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}

            def writer(b, target):
                target.write_text("brief " + b["stem"], encoding="utf-8")

            q1 = hp.dispatch_ready(plan, passed, q, writer, slots=1, health=health)
            self.assertEqual(q1, ["o-x-p1s1"])
            self.assertEqual(len(list(q.glob("*.md"))), 1)
            self.assertEqual(hp.dispatch_ready(plan, passed, q, writer, slots=0, health=health), [])
            passed["o-x-p1s1"] = True  # a slot opens
            q2 = hp.dispatch_ready(plan, passed, q, writer, slots=1, health=health)
            self.assertEqual(q2, ["o-x-p1s2"])
            self.assertEqual(len(list(q.glob("*.md"))), 2)
            passed["o-x-p1s2"] = True
            self.assertEqual(hp.dispatch_ready(plan, passed, q, writer, slots=1, health=health), ["o-x-p1s3"])
            self.assertEqual(len(list(q.glob("*.md"))), 3)

    def test_later_phase_waits_and_not_before_backoff_is_respected(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            plan = self._plan(0)
            plan["briefs"] = [
                {"stem": "a", "phase": 1, "kind": "coding", "piece": "p1", "queued": False, "not_before": time.time() + 60},
                {"stem": "b", "phase": 1, "kind": "coding", "piece": "p2", "queued": False},
                {"stem": "c", "phase": 2, "kind": "coding", "piece": "p3", "queued": False}]
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            out = hp.dispatch_ready(plan, {}, q, lambda b, t: t.write_text("x"), slots=5, health=health)
            self.assertEqual(out, ["b"])
            hp.dispatch_ready(plan, {"b": True}, q, lambda b, t: t.write_text("x"), slots=5, health=health)
            self.assertFalse((q / "c.md").exists())  # phase 2 never jumps ahead of an open phase 1 piece
            self.assertEqual(hp.dispatch_ready(plan, {"b": True, "a": True}, q, lambda b, t: t.write_text("x"),
                                               slots=5, health=health), ["c"])

    def test_dispatch_fills_every_real_free_slot_not_one_per_worker(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            plan = self._plan(6)
            health = {"ok": True, "workers": ["nuc2", "nuc3"], "why": "ok",
                      "free_slots": {"nuc2": 2, "nuc3": 2}}

            def writer(b, target):
                target.write_text("brief " + b["stem"], encoding="utf-8")

            out = hp.dispatch_ready(plan, {}, q, writer, health=health)
            self.assertEqual(out, ["o-x-p1s1", "o-x-p1s2", "o-x-p1s3", "o-x-p1s4"])  # 2 + 2 free slots
            self.assertEqual(hp.dispatch_ready(plan, {}, q, writer, health=health), [])
            passed = {"o-x-p1s1": True, "o-x-p1s2": True}  # two pieces finish, two slots open
            self.assertEqual(hp.dispatch_ready(plan, passed, q, writer, health=health),
                             ["o-x-p1s5", "o-x-p1s6"])

    def test_calling_dispatch_ready_twice_before_a_dispatcher_tick_never_exceeds_free_slots(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            plan = self._plan(6)
            health = {"ok": True, "workers": ["nuc2", "nuc3"], "why": "ok",
                      "free_slots": {"nuc2": 1, "nuc3": 1}}
            writer = lambda b, target: target.write_text("brief " + b["stem"], encoding="utf-8")
            first = hp.dispatch_ready(plan, {}, q, writer, health=health)
            second = hp.dispatch_ready(plan, {}, q, writer, health=health)
            self.assertEqual(first, ["o-x-p1s1", "o-x-p1s2"])
            self.assertEqual(second, [])  # no dispatcher tick yet: same 2 free slots, both reserved
            self.assertEqual(len(list(q.glob("*.md"))), 2)

            # A second plan shares the same queue folder and the same free slots: it must see the
            # 2 briefs already queued (not launched yet) and add nothing.
            plan2 = {"work_id": "W-2", "goal": "g", "state": "running", "briefs": [
                {"stem": f"o-y-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}", "queued": False}
                for i in range(1, 5)]}
            self.assertEqual(hp.dispatch_ready(plan2, {}, q, writer, health=health), [])
            self.assertEqual(len(list(q.glob("*.md"))), 2)

            # One queued brief is launched by the dispatcher (intake removes its queue file) and
            # finishes: its pass opens exactly one slot for the next piece.
            (q / "o-x-p1s1.md").unlink()
            passed = {"o-x-p1s1": True}
            self.assertEqual(hp.dispatch_ready(plan, passed, q, writer, health=health), ["o-x-p1s3"])
            self.assertEqual(len(list(q.glob("*.md"))), 2)

    def test_stale_orphaned_queue_file_does_not_hold_a_worker_slot(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            orphan = q / "o-old-orphan-p1s9.md"
            orphan.write_text("orphaned brief the dispatcher never picked up", encoding="utf-8")
            old = time.time() - 3600
            os.utime(orphan, (old, old))
            plan = self._plan(2)
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            writer = lambda b, target: target.write_text("brief " + b["stem"], encoding="utf-8")
            out = hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health)
            self.assertEqual(out, ["o-x-p1s1"])  # stale orphan file did not consume the only slot
            self.assertEqual(len(list(q.glob("*.md"))), 2)

    def test_stale_queue_file_for_live_piece_is_rewritten_and_dispatched(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            target = q / "o-x-p1s1.md"
            target.write_text("stale old brief intake passed over", encoding="utf-8")
            old = time.time() - hp.QUEUE_SETTLE_S - 60
            os.utime(target, (old, old))
            plan = self._plan(2)
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            calls = []

            def writer(b, t):
                # a real write_brief resets the mtime to now
                calls.append(b["stem"])
                t.write_text("brief " + b["stem"], encoding="utf-8")

            out = hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health)
            self.assertEqual(out, ["o-x-p1s1"])
            self.assertEqual(calls, ["o-x-p1s1"])
            self.assertEqual(target.read_text(encoding="utf-8"), "brief o-x-p1s1")
            self.assertTrue(plan["briefs"][0]["queued"])
            self.assertFalse((q / "o-x-p1s2.md").exists())  # room was decremented: one slot only

    def test_fresh_in_flight_queue_file_early_returns_without_rewrite(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            target = q / "o-x-p1s1.md"
            target.write_text("existing live brief", encoding="utf-8")
            plan = self._plan(1)
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            calls = []

            def writer(b, t):
                calls.append(b["stem"])
                t.write_text("brief " + b["stem"], encoding="utf-8")

            out = hp.dispatch_ready(plan, {}, q, writer, slots=2, health=health)
            self.assertEqual(out, [])  # p1 already in flight: early return, no new queue entry
            self.assertEqual(calls, [])
            self.assertEqual(target.read_text(encoding="utf-8"), "existing live brief")
            self.assertTrue(plan["briefs"][0]["queued"])
            self.assertEqual(list(q.glob("*.md")), [target])

    def test_settle_threshold_derives_from_shared_constant(self):
        import importlib.util, inspect
        repo = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("settle_const", str(repo / "device-router" / "queue_settle.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertEqual(hp.QUEUE_SETTLE_S, mod.QUEUE_SETTLE_S)
        self.assertIn("from queue_settle import QUEUE_SETTLE_S",
                      (repo / "device-router" / "dispatcher.py").read_text(encoding="utf-8"))
        dtext = (repo / "device-router" / "dispatcher.py").read_text(encoding="utf-8")
        self.assertIn("time.time() - f.stat().st_mtime < QUEUE_SETTLE_S", dtext)
        self.assertNotRegex(inspect.getsource(hp), r"QUEUE_SETTLE_S\s*=\s*3\.0")
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            f = q / "o-x-p1s1.md"
            f.write_text("waiting", encoding="utf-8")
            plan = self._plan(1)
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            mtime = time.time()
            os.utime(f, (mtime, mtime))
            inside = mtime + hp.QUEUE_SETTLE_S - 0.5
            self.assertEqual(hp.dispatch_ready(plan, {}, q, lambda b, t: t.write_text("x"),
                                               slots=1, health=health, now=inside), [])
            self.assertEqual(f.read_text(encoding="utf-8"), "waiting")
            os.utime(f, (mtime, mtime))
            outside = mtime + hp.QUEUE_SETTLE_S + 0.5
            self.assertEqual(hp.dispatch_ready(plan, {}, q, lambda b, t: t.write_text("x"),
                                               slots=1, health=health, now=outside), ["o-x-p1s1"])
            self.assertEqual(f.read_text(encoding="utf-8"), "x")

    def test_missing_queue_settle_file_falls_back_instead_of_breaking_import(self):
        import importlib.util, shutil
        repo = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as td:
            orch = Path(td) / "orchestrator"
            orch.mkdir()
            mod_path = orch / "hyper_proactive.py"
            shutil.copy(repo / "orchestrator" / "hyper_proactive.py", mod_path)
            spec = importlib.util.spec_from_file_location("hp_no_settle", str(mod_path))
            mod = importlib.util.module_from_spec(spec)
            with self.assertLogs("hp_no_settle", level="WARNING") as logs:
                spec.loader.exec_module(mod)  # must not raise FileNotFoundError
            self.assertEqual(mod.QUEUE_SETTLE_S, 3.0)
            self.assertTrue(any("queue_settle.py missing" in r.getMessage() for r in logs.records))
            dr = Path(td) / "device-router"
            dr.mkdir()
            shutil.copy(repo / "device-router" / "queue_settle.py", dr / "queue_settle.py")
            spec2 = importlib.util.spec_from_file_location("hp_with_settle", str(mod_path))
            mod2 = importlib.util.module_from_spec(spec2)
            spec2.loader.exec_module(mod2)
            self.assertEqual(mod2.QUEUE_SETTLE_S, hp.QUEUE_SETTLE_S)

    def test_live_queue_file_from_another_plan_still_reserves_a_slot(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            other = q / "o-y-p1s1.md"
            other.write_text("live brief from another plan, waiting for the dispatcher tick", encoding="utf-8")
            plan = self._plan(1)
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            writer = lambda b, target: target.write_text("brief " + b["stem"], encoding="utf-8")
            # Fresh queue file from another plan is queued work: it holds the single slot.
            self.assertEqual(hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health), [])
            self.assertFalse((q / "o-x-p1s1.md").exists())
            # Once the file is older than the dispatcher settle window it is a stale orphan and frees the slot.
            old = time.time() - hp.QUEUE_SETTLE_S - 60
            os.utime(other, (old, old))
            self.assertEqual(hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health), ["o-x-p1s1"])

    def test_retired_and_exhausted_stems_never_hold_a_slot(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            # Queue files left behind for a retired retry stem and an exhausted piece, both still fresh.
            (q / "o-r-p1s1.md").write_text("retired retry stem", encoding="utf-8")
            (q / "o-e-p1s1.md").write_text("exhausted piece", encoding="utf-8")
            plan = {"work_id": "W-R", "goal": "g", "state": "running", "briefs": [
                {"stem": "o-r-p1s2", "phase": 1, "kind": "coding", "piece": "p", "queued": True,
                 "retry_history": [{"from": "o-r-p1s1", "stem": "o-r-p1s2"}]},
                {"stem": "o-e-p1s1", "phase": 1, "kind": "coding", "piece": "p", "queued": True,
                 "relaunch_exhausted": True},
                {"stem": "o-n-p1s1", "phase": 1, "kind": "coding", "piece": "p", "queued": False}]}
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            writer = lambda b, target: target.write_text("brief " + b["stem"], encoding="utf-8")
            self.assertEqual(hp.dispatch_ready(plan, {}, q, writer, slots=2, health=health), ["o-n-p1s1"])

    def test_plan_side_retired_stem_does_not_hold_a_slot(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            plan = {"work_id": "W-T", "goal": "g", "state": "running", "briefs": [
                {"stem": "o-t-p1s1", "phase": 1, "kind": "coding", "piece": "p", "queued": True,
                 "retry_history": [{"from": "o-t-p1s1", "stem": "o-t-p1s3"}]},
                {"stem": "o-t-p1s2", "phase": 1, "kind": "coding", "piece": "p", "queued": False}]}
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            writer = lambda b, target: target.write_text("brief " + b["stem"], encoding="utf-8")
            # o-t-p1s1 was queued before its retry retired it, so its queued flag must not hold the slot.
            self.assertEqual(hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health), ["o-t-p1s2"])

    def test_old_queue_file_matching_live_queued_brief_in_another_plan_keeps_its_slot(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            plans = root / "orchestrator" / "plans"
            plans.mkdir(parents=True)
            q = root / "queue"
            q.mkdir()
            other_plan = {"work_id": "W-OTHER", "goal": "g", "state": "running", "briefs": [
                {"stem": "o-y-p1s1", "phase": 1, "kind": "coding", "piece": "p", "queued": True}]}
            (plans / "W-OTHER.json").write_text(json.dumps(other_plan), encoding="utf-8")
            other = q / "o-y-p1s1.md"
            other.write_text("live brief from another plan waiting for intake", encoding="utf-8")
            old = time.time() - hp.QUEUE_SETTLE_S - 3600
            os.utime(other, (old, old))
            plan = self._plan(1)
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            calls = []

            def writer(b, target):
                calls.append(b["stem"])
                target.write_text("brief " + b["stem"], encoding="utf-8")

            # Live brief marked queued: an old file is still waiting for dispatcher intake (the
            # dispatcher only intakes files older than the settle window), so it holds the slot.
            self.assertEqual(hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health), [])
            self.assertEqual(calls, [])
            # Once the other plan no longer marks it queued it is a leftover: the old file is
            # stale, holds no slot, and the ready piece takes the slot.
            other_plan["briefs"][0]["queued"] = False
            (plans / "W-OTHER.json").write_text(json.dumps(other_plan), encoding="utf-8")
            self.assertEqual(hp.dispatch_ready(plan, {}, q, writer, slots=1, health=health), ["o-x-p1s1"])
            self.assertEqual(calls, ["o-x-p1s1"])
            self.assertEqual((q / "o-x-p1s1.md").read_text(encoding="utf-8"), "brief o-x-p1s1")
            # A genuinely orphaned old file (no plan holds its stem) never holds a slot either.
            plan2 = self._plan(1)
            plan2["briefs"][0]["stem"] = "o-x-p1s2"
            orphan = q / "o-gone-p1s1.md"
            orphan.write_text("orphan", encoding="utf-8")
            os.utime(orphan, (old, old))
            other.unlink()
            (q / "o-x-p1s1.md").unlink()
            self.assertEqual(hp.dispatch_ready(plan2, {}, q, writer, slots=1, health=health), ["o-x-p1s2"])

    def test_live_queued_files_older_than_settle_window_still_hold_slots(self):
        # Sonnet 5.6 finding: the dispatcher only intakes files at least QUEUE_SETTLE_S old, so
        # an old file for a live queued brief is usually waiting for intake, not a stale orphan.
        # 2 free slots, 2 live files queued 8 s ago: the next tick must queue nothing more and
        # must never rewrite the waiting files (that would reset their age and delay intake).
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            now = time.time()
            for i in (1, 2):
                f = q / f"o-x-p1s{i}.md"
                f.write_text(f"waiting brief {i}", encoding="utf-8")
                os.utime(f, (now - 8, now - 8))
            plan = self._plan(4)
            for b in plan["briefs"][:2]:
                b["queued"] = True
            health = {"ok": True, "workers": ["nuc2"], "why": "ok", "free_slots": {"nuc2": 2}, "queued": 0}
            calls = []

            def writer(b, target):
                calls.append(b["stem"])
                target.write_text("brief " + b["stem"], encoding="utf-8")

            out = hp.dispatch_ready(plan, {}, q, writer, health=health, now=now + 0.1)
            self.assertEqual(out, [])
            self.assertEqual(calls, [])
            self.assertEqual((q / "o-x-p1s1.md").read_text(encoding="utf-8"), "waiting brief 1")
            self.assertEqual((q / "o-x-p1s2.md").read_text(encoding="utf-8"), "waiting brief 2")
            self.assertAlmostEqual((q / "o-x-p1s1.md").stat().st_mtime, now - 8, delta=0.01)
            self.assertEqual(sorted(p.stem for p in q.glob("*.md")), ["o-x-p1s1", "o-x-p1s2"])

    def test_live_layout_queue_outside_root_uses_plans_dir(self):
        # DeepSeek finding: in live mode the queue (C:\AI\shared\jobs\queue) is outside the
        # orchestrator root (C:\AI\orchestrator-home), so queue.parent/orchestrator/plans misses
        # the live plans and a fresh orphan file would hold a slot. advance passes plans_dir.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "orchestrator-home"
            plans = root / "orchestrator" / "plans"
            plans.mkdir(parents=True)
            q = Path(td) / "shared" / "jobs" / "queue"
            q.mkdir(parents=True)
            other_plan = {"work_id": "W-OTHER", "goal": "g", "state": "running", "briefs": [
                {"stem": "o-y-p1s1", "phase": 1, "kind": "coding", "piece": "p", "queued": True}]}
            (plans / "W-OTHER.json").write_text(json.dumps(other_plan), encoding="utf-8")
            other = q / "o-y-p1s1.md"
            other.write_text("live waiting", encoding="utf-8")
            old = time.time() - 3600
            os.utime(other, (old, old))
            health = {"ok": True, "workers": ["nuc2"], "why": "ok"}
            writer = lambda b, target: target.write_text("brief " + b["stem"], encoding="utf-8")
            # Without plans_dir the wrong default resolves next to the queue and the live file
            # is misread as an orphan, so a second piece is over-queued.
            self.assertEqual(hp.dispatch_ready(self._plan(1), {}, q, writer, slots=1, health=health),
                             ["o-x-p1s1"])
            # With the live plans dir the waiting file holds the only slot: nothing is queued.
            self.assertEqual(hp.dispatch_ready(self._plan(1), {}, q, writer, slots=1, health=health,
                                               plans_dir=plans), [])

    def test_two_plan_advance_with_numeric_budget_never_double_subtracts(self):
        # Sonnet 5.6 finding: live advance passes a numeric budget. 6 free slots, budget 6, two
        # plans of 4 ready briefs: the first advance queues 4 (budget -> 2), the second plan must
        # queue the remaining 2 (budget 2, 6 - 4 waiting files = 2 free room), not 0.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            write_status(root / "device-router-status.json", {"nuc2": "70% RAM, 8 jobs"})
            for k in (1, 2):
                plan = {"work_id": f"W-{k}", "goal": "g", "state": "running", "briefs": [
                    {"stem": f"o-w{k}-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}",
                     "done_means": "proof", "queued": False} for i in range(1, 5)]}
                (root / "orchestrator" / "plans" / f"W-{k}.json").write_text(json.dumps(plan), encoding="utf-8")
            first = orc.advance(root, queue, results, lambda s: None, {"budget": 6})
            self.assertEqual(first, 6)
            self.assertEqual(len(list(queue.glob("*.md"))), 6)
            second = orc.advance(root, queue, results, lambda s: None, {"budget": 6})
            self.assertEqual(second, 0)
            self.assertEqual(len(list(queue.glob("*.md"))), 6)

    def test_running_queued_briefs_with_numeric_budget_are_not_subtracted_twice(self):
        # DeepSeek 1214 regression: the live planner path passes a numeric budget. Status shows
        # 8 running jobs (6 free slots), 8 briefs already queued and running (no queue file),
        # 4 more ready, budget 6: all 4 must be queued, the 8 running ones never subtracted.
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            briefs = [{"stem": f"o-x-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}",
                       "queued": i <= 8} for i in range(1, 13)]
            plan = {"work_id": "W-RUNB", "goal": "g", "state": "running", "briefs": briefs}
            health = {"ok": True, "workers": ["nuc2"], "why": "ok", "free_slots": {"nuc2": 6}, "queued": 0}
            writer = lambda b, target: target.write_text("brief " + b["stem"], encoding="utf-8")
            out = hp.dispatch_ready(plan, {}, q, writer, slots=6, health=health)
            self.assertEqual(out, ["o-x-p1s9", "o-x-p1s10", "o-x-p1s11", "o-x-p1s12"])

    def test_advance_live_layout_queue_outside_root_reserves_live_other_plan_file(self):
        # End to end: root/orchestrator/plans holds another plan with a live queued brief whose
        # queue file sits in a queue folder outside root. advance must pass plans_dir so that
        # old waiting file reserves one of the 2 free slots and only 1 of 2 ready pieces queues.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "orchestrator-home"
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue = Path(td) / "shared" / "jobs" / "queue"
            queue.mkdir(parents=True)
            results = Path(td) / "shared" / "jobs" / "results"
            results.mkdir(parents=True)
            write_status(queue.parent / "device-router-status.json", {"nuc2": "70% RAM, 12 jobs"})
            other = {"work_id": "W-OTHER", "goal": "g", "state": "running", "briefs": [
                {"stem": "o-y-p1s1", "phase": 1, "kind": "coding", "piece": "p", "done_means": "proof",
                 "queued": True}]}
            (root / "orchestrator" / "plans" / "W-OTHER.json").write_text(json.dumps(other), encoding="utf-8")
            f = queue / "o-y-p1s1.md"
            f.write_text("live waiting brief", encoding="utf-8")
            old = time.time() - 3600
            os.utime(f, (old, old))
            plan = {"work_id": "W-1", "goal": "g", "state": "running", "briefs": [
                {"stem": f"o-x-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}",
                 "done_means": "proof", "queued": False} for i in range(1, 3)]}
            (root / "orchestrator" / "plans" / "W-1.json").write_text(json.dumps(plan), encoding="utf-8")
            self.assertEqual(orc.advance(root, queue, results, lambda s: None, {"budget": None}), 1)
            self.assertEqual(sorted(p.stem for p in queue.glob("*.md")), ["o-x-p1s1", "o-y-p1s1"])

    def test_running_queued_briefs_are_not_subtracted_twice_from_free_slots(self):
        # Sonnet 5.6 regression: nuc2 reports 8 running jobs (room_limit 14 - 8 = 6), 8 briefs are
        # marked queued with no queue file (already launched and inside those 8 jobs), and 4 more
        # pieces are ready. All 4 must be queued; the 8 running briefs must not be subtracted again.
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            briefs = []
            for i in range(1, 13):
                briefs.append({"stem": f"o-x-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}",
                               "queued": i <= 8})
            plan = {"work_id": "W-RUN", "goal": "g", "state": "running", "briefs": briefs}
            health = {"ok": True, "workers": ["nuc2"], "why": "ok", "free_slots": {"nuc2": 6}, "queued": 0}
            writer = lambda b, target: target.write_text("brief " + b["stem"], encoding="utf-8")
            out = hp.dispatch_ready(plan, {}, q, writer, health=health)
            self.assertEqual(out, ["o-x-p1s9", "o-x-p1s10", "o-x-p1s11", "o-x-p1s12"])
            # A dispatcher job already taken in but not launched (status queued) still reserves.
            q2 = Path(td) / "q2"
            q2.mkdir()
            plan2 = {"work_id": "W-RUN2", "goal": "g", "state": "running", "briefs": [
                {"stem": f"o-z-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}", "queued": False}
                for i in range(1, 4)]}
            health2 = {"ok": True, "workers": ["nuc2"], "why": "ok", "free_slots": {"nuc2": 2}, "queued": 1}
            self.assertEqual(hp.dispatch_ready(plan2, {}, q2, writer, health=health2), ["o-z-p1s1"])
            self.assertEqual(sorted(p.stem for p in q2.glob("*.md")), ["o-z-p1s1"])

    def test_advance_twice_before_dispatcher_tick_stays_within_real_free_slots(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            # 2 free slots on nuc2 (14 cap - 12 running); the status file stays stale until a
            # dispatcher tick, so every advance call inside the window sees the same 2 slots.
            write_status(root / "device-router-status.json", {"nuc2": "70% RAM, 12 jobs"})
            for k in (1, 2):
                plan = {"work_id": f"W-{k}", "goal": "g", "state": "running", "briefs": [
                    {"stem": f"o-w{k}-p1s{i}", "phase": 1, "kind": "coding", "piece": f"p{i}",
                     "done_means": "proof", "queued": False} for i in range(1, 5)]}
                (root / "orchestrator" / "plans" / f"W-{k}.json").write_text(json.dumps(plan), encoding="utf-8")
            first = orc.advance(root, queue, results, lambda s: None, {"budget": None})
            second = orc.advance(root, queue, results, lambda s: None, {"budget": None})
            self.assertEqual(first, 2)
            self.assertEqual(second, 0)
            self.assertEqual(len(list(queue.glob("*.md"))), 2)  # never more than the 2 real free slots

    def test_dispatch_sends_nothing_when_every_slot_is_full(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            plan = self._plan(3)
            health = {"ok": True, "workers": ["nuc2"], "why": "ok", "free_slots": {"nuc2": 0}}
            self.assertEqual(hp.dispatch_ready(plan, {}, q, lambda b, t: t.write_text("x"), health=health), [])
            self.assertEqual(list(q.glob("*.md")), [])

    def test_no_dispatch_when_preflight_fails(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            plan = self._plan(2)
            out = hp.dispatch_ready(plan, {}, q, lambda b, t: t.write_text("x"), slots=5,
                                    health={"ok": False, "workers": [], "why": "router status stale 300s"})
            self.assertEqual(out, [])
            self.assertEqual(list(q.glob("*.md")), [])
            self.assertFalse(any(b["queued"] for b in plan["briefs"]))

    def test_orchestrator_advance_queues_only_room_and_blocks_on_stale_health(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            write_status(root / "device-router-status.json", {"nuc2": "70% RAM, 2 jobs"})
            plan = self._plan(2)
            plan["briefs"] = [{"stem": b["stem"], "phase": 1, "kind": "coding", "piece": b["piece"],
                               "done_means": "proof", "queued": False} for b in plan["briefs"]]
            (root / "orchestrator" / "plans" / "W-1.json").write_text(json.dumps(plan), encoding="utf-8")
            logs = []
            self.assertEqual(orc.advance(root, queue, results, logs.append, {"budget": 1}), 1)
            self.assertEqual(sorted(p.stem for p in queue.glob("*.md")), ["o-x-p1s1"])
            # first piece finishes -> room opens -> next brief queued at once
            d = results / ("20261226-job-o-x-p1s1")
            d.mkdir()
            (d / "status.json").write_text(json.dumps({"state": "done", "device": "nuc2"}), encoding="utf-8")
            (d / "result.md").write_text("Verdict: PASS\n", encoding="utf-8")
            self.assertEqual(orc.advance(root, queue, results, logs.append, {"budget": 1}), 1)
            self.assertEqual(sorted(p.stem for p in queue.glob("*.md")), ["o-x-p1s1", "o-x-p1s2"])
            # stale router status holds all dispatch
            plan2 = self._plan(1)
            plan2["work_id"] = "W-2"
            plan2["briefs"][0]["stem"] = "o-y-p1s1"
            plan2["briefs"][0]["done_means"] = "proof"
            (root / "orchestrator" / "plans" / "W-2.json").write_text(json.dumps(plan2), encoding="utf-8")
            st = root / "device-router-status.json"
            os.utime(st, (time.time() - 3600, time.time() - 3600))
            self.assertEqual(orc.advance(root, queue, results, logs.append, {"budget": 5}), 0)
            self.assertFalse((queue / "o-y-p1s1.md").exists())
            self.assertTrue(any("PREFLIGHT not ok" in line for line in logs))


class RelaunchTest(unittest.TestCase):
    def test_failed_piece_relaunches_with_fresh_stem_then_gives_up(self):
        plan = {"work_id": "W-3", "goal": "test goal", "state": "running", "briefs": [
            {"stem": "o-z-p1s1", "phase": 1, "kind": "coding", "piece": "p", "queued": True}]}
        b = plan["briefs"][0]
        self.assertEqual(hp.plan_relaunches(plan, {"o-z-p1s1": "failed"}, max_relaunches=3), {})
        self.assertEqual((b["stem"], b["relaunches"], b["queued"]), ("o-z-p1s1-r1", 1, False))
        self.assertEqual(b["relaunch_of"], "o-z-p1s1")
        self.assertIn("failed", b["review_notes"])
        for stop_state in ("cancelled", "superseded", "parked"):
            hp.plan_relaunches(plan, {"o-z-p1s1-r1": stop_state}, max_relaunches=3)
            self.assertEqual((b["stem"], b["relaunches"]), ("o-z-p1s1-r1", 1), stop_state)
        hp.plan_relaunches(plan, {"o-z-p1s1-r1": "failed"}, max_relaunches=3)
        self.assertEqual((b["stem"], b["relaunches"]), ("o-z-p1s1-r2", 2))
        hp.plan_relaunches(plan, {"o-z-p1s1-r2": "failed"}, max_relaunches=3)
        self.assertEqual((b["stem"], b["relaunches"]), ("o-z-p1s1-r3", 3))
        stuck = hp.plan_relaunches(plan, {"o-z-p1s1-r3": "failed"}, max_relaunches=3)
        self.assertEqual(stuck, {"o-z-p1s1-r3": "failed"})
        self.assertTrue(b["relaunch_exhausted"])

    def test_orchestrator_advance_auto_relaunches_failed_piece(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            write_status(root / "device-router-status.json", {"nuc2": "70% RAM, 2 jobs"})
            plan = {"work_id": "W-4", "goal": "test goal", "state": "running", "briefs": [
                {"stem": "o-f-p1s1", "phase": 1, "kind": "coding", "piece": "p", "done_means": "d", "queued": True}]}
            (root / "orchestrator" / "plans" / "W-4.json").write_text(json.dumps(plan), encoding="utf-8")
            d = results / "20261226-job-o-f-p1s1"
            d.mkdir()
            (d / "status.json").write_text(json.dumps({"state": "failed", "device": "nuc2"}), encoding="utf-8")
            logs = []
            # unified auto-requeue: a glitch-failed piece is retried under a retry stem with backoff
            self.assertEqual(orc.advance(root, queue, results, logs.append, {"budget": 1}), 0)
            saved = json.loads((root / "orchestrator" / "plans" / "W-4.json").read_text(encoding="utf-8"))
            b = saved["briefs"][0]
            self.assertEqual(saved["state"], "running")
            self.assertEqual((b["stem"], b["retry_count"], b["queued"]), ("o-f-p1s1r1", 1, False))
            self.assertFalse((queue / "o-f-p1s1r1.md").exists())
            self.assertTrue(any("RETRY scheduled" in line for line in logs))


    def test_orchestrator_blocks_after_three_relaunches(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "orchestrator" / "plans").mkdir(parents=True)
            queue, results = root / "test-queue", root / "test-results"
            queue.mkdir()
            results.mkdir()
            write_status(root / "device-router-status.json", {"nuc2": "70% RAM, 2 jobs"})
            plan = {"work_id": "W-5", "goal": "g", "state": "running", "briefs": [
                {"stem": "o-e-p1s1r3", "phase": 1, "kind": "coding", "piece": "p", "done_means": "d",
                 "queued": True, "base_stem": "o-e-p1s1", "retry_count": 3}]}
            (root / "orchestrator" / "plans" / "W-5.json").write_text(json.dumps(plan), encoding="utf-8")
            d = results / "20261226-job-o-e-p1s1r3"
            d.mkdir()
            (d / "status.json").write_text(json.dumps({"state": "failed", "device": "nuc2"}), encoding="utf-8")
            self.assertEqual(orc.advance(root, queue, results, lambda m: None, {"budget": 2}), 0)
            saved = json.loads((root / "orchestrator" / "plans" / "W-5.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["state"], "blocked")
            self.assertEqual(saved["briefs"][0]["stem"], "o-e-p1s1r3")
            self.assertEqual(list(queue.glob("*.md")), [])


class MainFlowTest(unittest.TestCase):
    def test_main_wakes_for_late_inbox_and_dispatches_one_piece(self):
        import subprocess
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "root"
            od = root / "orchestrator"
            od.mkdir(parents=True)
            mgr = Path(td) / "mgr.py"
            mgr.write_text('import json\nprint(json.dumps({"already_done": False, "reason": "two pieces", "subagents": ['
                           '{"piece": "a", "kind": "coding", "phase": 1, "done_means": "d", "owns": ["work/a.txt"]},'
                           '{"piece": "b", "kind": "coding", "phase": 1, "done_means": "d", "owns": ["work/b.txt"]},'
                           '{"piece": "check a and b with real tests", "kind": "review", "phase": 2, "needs": [1, 2], '
                           '"check": True, "done_means": "Verdict line", "owns": ["qa/check/"]}]}))\n', encoding="utf-8")
            write_status(root / "device-router-status.json", {"nuc2": "70% RAM, 1 jobs"})
            stub = Path(td) / "stub"
            stub.mkdir()
            # live NUC 1 has orchestrator/review_gate.py; this repo copy does not, so main gets a stub beside it
            (stub / "review_gate.py").write_text(
                "def load_settings(p): return {}\n"
                "def collect(*a, **k): return None\n"
                "def sticky(plan): return False\n"
                "def reason(plan): return ''\n"
                "def tick(plan, cfg, slot_busy=False, refuse=None, start_review=None): return 'done'\n"
                "def filter_reports(plan, reports, cfg, name): return reports\n"
                "def result_tag(plan, cfg): return 'result'\n"
                "def status_line(plan): return ''\n", encoding="utf-8")

            def arrive():
                time.sleep(0.3)  # lands while main is in its 2 s fast-pickup watch
                (od / "inbox").mkdir(parents=True, exist_ok=True)
                (od / "inbox" / "W-9.json").write_text(json.dumps(
                    {"id": "W-9", "to": "orchestrator", "goal": "do things", "label": "test"}), encoding="utf-8")

            threading.Timer(0.0, arrive).start()
            t0 = time.monotonic()
            r = subprocess.run([sys.executable, str(SRC / "orchestrator.py"), "--root", str(root),
                                "--manager-cmd", json.dumps([sys.executable, str(mgr)])],
                               capture_output=True, timeout=30, cwd=str(Path(td)),
                               env={**os.environ, "PYTHONPATH": str(stub) + os.pathsep + str(SRC)})
            took = time.monotonic() - t0
            self.assertEqual(r.returncode, 0, r.stderr[-500:])
            self.assertLess(took, 8.0)
            self.assertTrue((od / "plans" / "W-9.json").exists())
            # Real free slots on the one worker: 14 - 1 job = 13, so both ready phase-1 pieces go at once.
            self.assertEqual([q.stem for q in (root / "test-queue").glob("*.md")],
                             [b["stem"] for b in json.loads((od / "plans" / "W-9.json").read_text(encoding="utf-8"))["briefs"]][:2])
            self.assertEqual(len(list((root / "test-queue").glob("*.md"))), 2)


class MergedPrReportTest(unittest.TestCase):
    def test_one_line_per_merged_pr_reported_once(self):
        prs = [{"number": 42, "title": "Fix wake loop", "state": "OPEN", "url": "https://github.com/x/y/pull/42"},
               {"number": 42, "title": "Fix wake loop", "state": "MERGED", "url": "https://github.com/x/y/pull/42"},
               {"number": 17, "title": "Draft wake note", "state": "OPEN"},
               {"number": 25, "title": "Hyper  proactive  round 2", "mergedAt": "2026-12-26T15:00:00Z",
                "url": "https://github.com/x/y/pull/25"}]
        with tempfile.TemporaryDirectory() as td:
            seen = Path(td) / "seen1.json"
            lines = hp.merged_pr_lines(prs, seen)
            self.assertEqual(lines, ["PR #42 merged: Fix wake loop (https://github.com/x/y/pull/42)",
                                     "PR #25 merged: Hyper proactive round 2 (https://github.com/x/y/pull/25)"])
            self.assertEqual(hp.merged_pr_lines(prs, seen), [])
            od = Path(td) / "orchestrator"
            (Path(td) / "prs.json").write_text(json.dumps(prs), encoding="utf-8")
            logs = []
            self.assertEqual(len(hp.emit_merged_reports(od, Path(td) / "prs.json", logs.append)), 2)
            reports = sorted(json.loads(p.read_text(encoding="utf-8"))["label"] for p in (od / "reports").glob("*.json"))
            self.assertEqual(len(reports), 2)
            self.assertTrue(all(r.startswith("PR #") and " merged: " in r for r in reports))
            self.assertEqual(hp.emit_merged_reports(od, Path(td) / "prs.json", logs.append), [])
            self.assertEqual(len(list((od / "reports").glob("*.json"))), 2)


if __name__ == "__main__":
    unittest.main()
