#!/usr/bin/env python3
"""Tests for the fast inbox watcher/tick (orchestrator/inbox_tick.py).

Run: python -m unittest discover -s tests -v
(or: python -m unittest tests.test_inbox_tick -v)

Pinned contract:
- pickup latency: a new handoff is detected and dispatched (plan saved + brief queued)
  in under 2 seconds by the watch path;
- no double dispatch: duplicate triggers, concurrent ticks and a re-dropped handoff never
  call the manager or queue the brief twice;
- atomic claim: a fresh O_EXCL claim blocks a tick, a stale claim is reclaimed;
- missed-event recovery: when the watch snapshot never changes, the reconciliation sweep
  still picks up the handoff within about the shortened tick interval (and at startup);
- safe shutdown: stop flag ends the loop quickly, the watcher singleton lock is released.
"""
import json, os, subprocess, sys, tempfile, threading, time, unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
STUBS = Path(__file__).resolve().parent / "stubs"
for p in (str(ORCH_DIR), str(STUBS)):
    if p not in sys.path:
        sys.path.insert(0, p)

import inbox_tick  # noqa: E402
import orchestrator  # noqa: E402

ENV = {"PYTHONPATH": str(STUBS)}
WID = "W-20261226-120000-abcdef"


def noop(_msg):
    pass


# Valid two-piece plan under orchestrator.validate + split_check: one atomic work piece and the
# required independent phase-2 check piece, with disjoint owns. A plan missing owns or the check
# piece is rejected by ask_manager, which retries MANAGER_TRIES times and never dispatches.
FAKE_PLAN = {
    "already_done": False, "reason": "fake plan", "atomic": True,
    "subagents": [
        {"piece": "do the thing", "done_means": "proof", "kind": "coding", "phase": 1, "owns": ["work/"]},
        {"piece": "check the thing", "done_means": "verdict", "kind": "review", "phase": 2,
         "check": True, "needs": [1], "owns": ["qa/check/"]},
    ],
}


def wait_for(pred, timeout):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            if pred():
                return True
        except OSError:
            pass
        time.sleep(0.02)
    return False


class InboxTickTests(unittest.TestCase):
    def setUp(self):
        self.roots = []

    def tearDown(self):
        for r in self.roots:
            # best effort cleanup; child processes are already finished
            import shutil
            shutil.rmtree(r, ignore_errors=True)

    def make_root(self):
        base = tempfile.mkdtemp(prefix="inbox-tick-", dir=os.environ.get("TMPDIR") or None)
        root = Path(base)
        for sub in ("orchestrator/inbox", "orchestrator/processed", "orchestrator/plans",
                    "test-queue", "test-results"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        self.roots.append(root)
        return root

    def make_manager(self, root):
        counter = root / "manager-calls.txt"
        if os.name == "nt":
            # Batch fake manager: no interpreter start cost, so latency numbers measure the
            # watcher/tick path, not Python startup jitter on a busy host.
            bat = root / "fake_manager.cmd"
            bat.write_text(
                "@echo off\r\n"
                'echo call>>"%1"\r\n'
                'echo ' + json.dumps(FAKE_PLAN) + '\r\n',
                encoding="utf-8")
            return ["cmd", "/c", str(bat), str(counter)], counter
        script = root / "fake_manager.py"
        script.write_text(
            "import json, sys\n"
            "with open(sys.argv[1], 'a', encoding='utf-8') as fh:\n"
            "    fh.write('call\\n')\n"
            "print(json.dumps(" + repr(FAKE_PLAN) + "))\n",
            encoding="utf-8")
        return [sys.executable, str(script), str(counter)], counter

    def calls(self, counter):
        return counter.read_text(encoding="utf-8").splitlines() if counter.exists() else []

    def write_handoff(self, od, wid=WID):
        d = od / "inbox"
        ins = {"schema": "hermes-work-instruction/1", "id": wid, "from": "test",
               "to": "orchestrator", "created": "2026-12-26T12:00:00", "fingerprint": "fp123",
               "idem_key": "", "goal": "test handoff goal"}
        tmp = d / (wid + ".json.tmp")
        tmp.write_text(json.dumps(ins), encoding="utf-8")
        os.replace(tmp, d / (wid + ".json"))

    def dispatched(self, root):
        od = root / "orchestrator"
        return (od / "plans" / f"{WID}.json").exists() and any((root / "test-queue").glob("*.md"))

    # 1. pickup latency
    def test_pickup_latency_under_2s(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, manager_timeout=20,
                                          env=ENV, log=noop)
        t = threading.Thread(target=watcher.run, daemon=True)
        t.start()
        time.sleep(0.3)  # watcher is up and idle
        t0 = time.monotonic()
        self.write_handoff(od)
        ok = wait_for(lambda: self.dispatched(root), 5.0)
        elapsed = time.monotonic() - t0
        watcher.request_stop()
        t.join(timeout=10)
        self.assertTrue(ok, "handoff was not dispatched")
        print(f"\nPICKUP_LATENCY_S={elapsed:.3f}")
        self.assertLess(elapsed, 2.0, f"pickup took {elapsed:.3f}s, expected < 2s")
        self.assertEqual(len(self.calls(counter)), 1)
        self.assertIn("watch", [x["reason"] for x in watcher.ticks])
        self.assertFalse(t.is_alive())

    # 2. no double dispatch
    def test_no_double_dispatch_on_duplicate_triggers(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        self.write_handoff(od)
        barrier = threading.Barrier(2)
        results = []

        def race():
            barrier.wait(timeout=5)
            results.append(inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=20))

        threads = [threading.Thread(target=race) for _ in range(2)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(timeout=30)
        # Duplicate watch events after dispatch must also be harmless.
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, env=ENV, log=noop)
        watcher._tick("watch")
        watcher._tick("watch")
        # Re-dropping the same handoff file (same id) must not replan it either.
        self.write_handoff(od)
        inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=20)

        self.assertEqual(len(self.calls(counter)), 1, "manager was called more than once")
        self.assertEqual(len(list((od / "plans").glob("*.json"))), 1)
        self.assertEqual(len(list((root / "test-queue").glob("*.md"))), 1)  # phase-1 work brief; check piece waits for it
        self.assertEqual(len(results), 2)

    # 3. atomic claim / lock
    def test_atomic_claim_blocks_and_stale_claim_recovers(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        self.write_handoff(od)
        f = od / "inbox" / f"{WID}.json"
        claim = orchestrator.claim_inbox_file(f)
        self.assertIsNotNone(claim)
        self.assertIsNone(orchestrator.claim_inbox_file(f), "second claim must be refused")
        rc, _tail = inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=20)
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.calls(counter)), 0, "claimed handoff must not be planned")
        self.assertTrue(f.exists())
        # Stale claim (holder crashed) is reclaimed.
        old = time.time() - orchestrator.CLAIM_STALE_S - 60
        os.utime(claim, (old, old))
        rc, _tail = inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=20)
        self.assertEqual(len(self.calls(counter)), 1, "stale claim should be reclaimed and planned")
        self.assertTrue(self.dispatched(root))
        self.assertFalse(claim.exists(), "claim file must be removed after processing")

    def test_orphan_claim_from_dead_pid_recovers_at_once_and_live_claim_is_not_actionable(self):
        import subprocess
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        self.write_handoff(od)
        f = od / "inbox" / f"{WID}.json"
        claim = f.with_name(f.name + ".claim")
        # A claim whose holder PID is dead is an orphan even with a fresh mtime.
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        claim.write_text(f"{dead.pid} {time.time()}", encoding="ascii")
        self.assertTrue(orchestrator.inbox_actionable(od))
        rc, _tail = inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=20)
        self.assertEqual(rc, 0)
        self.assertEqual(len(self.calls(counter)), 1, "dead-pid claim should be reclaimed and planned")
        self.assertFalse(claim.exists())
        # A claim held by a live process blocks the tick and is not actionable (no busy loop).
        root2 = self.make_root()
        od2 = root2 / "orchestrator"
        mgr2, counter2 = self.make_manager(root2)
        self.write_handoff(od2)
        f2 = od2 / "inbox" / f"{WID}.json"
        c2 = orchestrator.claim_inbox_file(f2)
        self.assertIsNotNone(c2)
        self.assertFalse(orchestrator.inbox_actionable(od2))
        inbox_tick.run_tick(root2, manager_cmd=mgr2, env=ENV, manager_timeout=20)
        self.assertEqual(len(self.calls(counter2)), 0)
        c2.unlink()
        self.assertTrue(orchestrator.inbox_actionable(od2))

    def test_live_claim_hidden_from_watcher_and_stale_live_pid_unblocks(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        f = od / "inbox" / f"{WID}.json"
        claim = orchestrator.claim_inbox_file(f)
        self.assertIsNotNone(claim)
        # This process is alive: the watcher must not see the held handoff as due (no busy loop).
        due, _soonest = inbox_tick.actionable_state(od)
        self.assertFalse(due, "a live claim must not make the watcher tick")
        # A claim older than CLAIM_STALE_S is reclaimable even though its PID is still alive.
        old = time.time() - orchestrator.CLAIM_STALE_S - 60
        os.utime(claim, (old, old))
        self.assertFalse(orchestrator.claim_held(claim))
        due, _soonest = inbox_tick.actionable_state(od)
        self.assertTrue(due, "stale claim with a reused live PID must be actionable again")
        claim.unlink()

    def test_in_progress_claim_not_stolen_and_concurrent_reclaim_has_one_winner(self):
        import subprocess
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        f = od / "inbox" / f"{WID}.json"
        claim = f.with_name(f.name + ".claim")
        # A holder creates the claim O_EXCL and writes the PID a moment later: an empty fresh
        # claim must not be treated as dead and stolen.
        claim.write_text("", encoding="ascii")
        self.assertIsNone(orchestrator.claim_inbox_file(f), "empty in-progress claim must not be stolen")
        self.assertTrue(orchestrator.claim_held(claim))
        # A dead holder's claim: only ONE of several concurrent reclaimers may win.
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        claim.write_text(f"{dead.pid} {time.time()}", encoding="ascii")
        results = []
        lock = threading.Lock()
        barrier = threading.Barrier(8)

        def grab():
            barrier.wait()
            got = orchestrator.claim_inbox_file(f) is not None
            with lock:
                results.append(got)

        threads = [threading.Thread(target=grab) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(sum(results), 1, f"exactly one concurrent reclaimer may win, got {results}")

    def test_watch_cli_exits_zero_on_stop_file(self):
        import subprocess
        root = self.make_root()
        od = root / "orchestrator"
        od.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUBS)
        p = subprocess.Popen([sys.executable, str(ORCH_DIR / "orchestrator.py"),
                              "--root", str(root), "--watch", "--tick-interval", "0.2",
                              "--watch-poll", "0.05"],
                             env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            log_path = od / "orchestrator.log"
            end = time.time() + 15
            while time.time() < end:
                if log_path.exists() and "watcher ready" in log_path.read_text(encoding="utf-8", errors="replace"):
                    break
                time.sleep(0.05)
            (od / "inbox_watch.stop").write_text("stop\n", encoding="utf-8")
            rc = p.wait(timeout=20)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait(timeout=10)
        self.assertEqual(rc, 0, "--watch CLI must exit 0 on the stop file")

    def test_malformed_retry_payload_is_due_and_tick_interval_cannot_spin(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        (od / "inbox" / f"{WID}.json.retry").write_text('{"next_at": "abc"}', encoding="utf-8")
        due, _soonest = inbox_tick.actionable_state(od)
        self.assertTrue(due, "a malformed .retry next_at must be treated as due, not crash")
        self.assertTrue(orchestrator.inbox_actionable(od),
                        "inbox_actionable must treat a malformed .retry next_at as due, not raise")
        (od / "inbox" / f"{WID}.json.retry").unlink()
        w = inbox_tick.InboxWatcher(root, tick_interval=0, sweep_interval=None)
        self.assertGreaterEqual(w.tick_interval, 0.01)
        self.assertGreaterEqual(w.sweep_interval, 0.01)

    def test_in_process_tick_timeout_returns_124(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        code = ("import time,json; time.sleep(1.0); "
                "print(json.dumps({'already_done': False, 'reason': 'slow plan', 'subagents': "
                "[{'piece': 'do the thing', 'done_means': 'proof', 'kind': 'coding', 'phase': 1}]}))")
        mgr = [sys.executable, "-c", code]
        rc, tail = inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=5,
                                       timeout=0.2)
        self.assertEqual(rc, 124, tail)
        self.assertIn("timed out", tail)
        # While the abandoned tick is alive, a second tick for the same root must be refused.
        rc2, tail2 = inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=5,
                                         timeout=0.2)
        self.assertEqual(rc2, 124)
        self.assertIn("still running", tail2)
        key = str(root.resolve())
        self.assertTrue(wait_for(lambda: key not in inbox_tick._INFLIGHT or
                                 not inbox_tick._INFLIGHT[key].is_alive(), 20.0),
                        "abandoned in-process tick never finished")
        rc3, tail3 = inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=5,
                                         timeout=5.0)
        self.assertNotEqual(rc3, 124, f"a finished tick must release the in-flight guard: {tail3}")

    def test_invalid_utf8_inbox_file_rejected_and_watcher_survives(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, env=ENV, log=noop,
                                          tick_interval=0.1, watch_poll=0.05, sweep_interval=0.1)
        t = threading.Thread(target=watcher.run, daemon=True)
        t.start()
        f = od / "inbox" / f"{WID}.json"
        f.write_bytes(b"\xff\xfe\x00broken")
        ok = wait_for(lambda: list((od / "processed").glob("*.rejected")), 3.0)
        alive = t.is_alive()
        watcher.request_stop()
        t.join(timeout=3)
        self.assertTrue(alive, "watcher must survive an undecodable inbox file")
        self.assertTrue(ok, "invalid UTF-8 handoff must be rejected by the normal tick")
        self.assertEqual(len(self.calls(counter)), 0)

    def test_max_ticks_uses_total_counter_past_history_cap(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        old_cap = inbox_tick.MAX_TICK_HISTORY
        inbox_tick.MAX_TICK_HISTORY = 3
        try:
            w = inbox_tick.InboxWatcher(root, tick_fn=lambda r: None, log=noop,
                                        tick_interval=0.01, watch_poll=0.01, sweep_interval=0.01)
            w.run(max_seconds=10.0, max_ticks=5)
        finally:
            inbox_tick.MAX_TICK_HISTORY = old_cap
        self.assertEqual(w.total_ticks, 5, "max_ticks must stop on the monotonic counter")
        self.assertLessEqual(len(w.ticks), 3, "history stays bounded")

    def test_partial_handoff_write_not_ticked_until_stable(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        f = od / "inbox" / f"{WID}.json"
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, manager_timeout=20,
                                          tick_interval=30.0, watch_poll=0.05, sweep_interval=30.0,
                                          env=ENV, log=noop)
        t = threading.Thread(target=watcher.run, daemon=True)
        t.start()
        time.sleep(0.15)
        f.write_text('{"schema": "hermes-work-instruction/1", "id": "' + WID, encoding="utf-8")
        time.sleep(0.12)  # half-written handoff sits in the inbox for a few polls
        self.assertFalse(self.dispatched(root), "a half-written handoff must not be ticked")
        tmp = od / "inbox" / (WID + ".json.tmp")
        ins = {"schema": "hermes-work-instruction/1", "id": WID, "from": "test",
               "to": "orchestrator", "created": "2026-12-26T12:00:00", "fingerprint": "fp123",
               "idem_key": "", "goal": "test handoff goal"}
        tmp.write_text(json.dumps(ins), encoding="utf-8")
        os.replace(tmp, f)
        ok = wait_for(lambda: self.dispatched(root), 5.0)
        watcher.request_stop()
        t.join(timeout=10)
        self.assertTrue(ok, "the completed handoff was not planned")
        self.assertEqual(len(self.calls(counter)), 1)
        self.assertFalse(list((od / "processed").glob("*.rejected")), "partial file was rejected")

    # 4. missed event recovery by sweep
    def test_pending_work_drives_ticks_with_empty_inbox(self):
        root = self.make_root()
        ticks = []
        w = inbox_tick.InboxWatcher(root, tick_interval=0.1, watch_poll=0.02, sweep_interval=0.1,
                                    pending_fn=lambda _r: True, tick_fn=lambda _r: ticks.append(time.time()),
                                    log=noop)
        t = threading.Thread(target=w.run, kwargs={"max_seconds": 0.55}, daemon=True)
        t.start()
        t.join(10)
        self.assertGreaterEqual(len(ticks), 3,
                                "with an empty inbox but pending work the watcher still ticks on its sweep cadence")

    def test_pending_work_detects_running_plan_and_due_report(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.assertFalse(orchestrator.pending_work(root), "idle root has no pending work")
        (od / "plans" / "W-run.json").write_text(json.dumps({"state": "running", "briefs": [{"stem": "s"}]}),
                                                  encoding="utf-8")
        self.assertTrue(orchestrator.pending_work(root), "a running plan needs advancing")
        (od / "plans" / "W-run.json").write_text(json.dumps({"state": "done", "briefs": [{"stem": "s"}]}),
                                                  encoding="utf-8")
        self.assertFalse(orchestrator.pending_work(root))
        (od / "reports").mkdir(exist_ok=True)
        (od / "reports" / "r1.json").write_text("{}", encoding="utf-8")
        self.assertTrue(orchestrator.pending_work(root), "an unsent report is pending work")
        (od / "reports" / "r1.retry").write_text(json.dumps({"next_at": time.time() + 600, "at": time.time()}),
                                                  encoding="utf-8")
        self.assertFalse(orchestrator.pending_work(root), "a report waiting on its retry time is not due")
        (od / "reports" / "r1.retry").unlink()
        (od / "reports" / "r1.sent").write_text("", encoding="utf-8")
        self.assertFalse(orchestrator.pending_work(root), "a sent report is not pending")

    def test_partial_handoff_present_at_startup_is_not_ticked(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        f = od / "inbox" / f"{WID}.json"
        f.write_text('{"schema": "hermes-work-instruction/1", "id": "', encoding="utf-8")
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, manager_timeout=20,
                                          tick_interval=10.0, watch_poll=0.05, sweep_interval=10.0,
                                          env=ENV, log=noop)
        t = threading.Thread(target=watcher.run, daemon=True)
        t.start()
        time.sleep(0.35)  # a sweep is due from startup, the file is partial and fresh
        self.assertFalse(self.dispatched(root), "a partial handoff present at startup must not be ticked")
        self.assertFalse(list((od / "processed").glob("*.rejected")), "the partial file was rejected")
        ins = {"schema": "hermes-work-instruction/1", "id": WID, "from": "test", "to": "orchestrator",
               "created": "2026-12-26T12:00:00", "fingerprint": "fp123", "idem_key": "",
               "goal": "test handoff goal"}
        tmp = od / "inbox" / (WID + ".json.tmp")
        tmp.write_text(json.dumps(ins), encoding="utf-8")
        os.replace(tmp, f)
        ok = wait_for(lambda: self.dispatched(root), 5.0)
        watcher.request_stop()
        t.join(timeout=10)
        self.assertTrue(ok, "the completed handoff was not planned")
        self.assertFalse(list((od / "processed").glob("*.rejected")), "partial file was rejected")

    def test_partial_file_growing_while_sweep_due_is_not_ticked(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        f = od / "inbox" / f"{WID}.json"
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, manager_timeout=20,
                                          tick_interval=0.08, watch_poll=0.05, sweep_interval=0.08,
                                          env=ENV, log=noop)
        t = threading.Thread(target=watcher.run, daemon=True)
        t.start()
        time.sleep(0.15)
        f.write_text('{"schema": "hermes-work-instruction/1", ', encoding="utf-8")
        time.sleep(0.12)
        with f.open("a", encoding="utf-8") as fh:  # grows during the settle wait, sweeps are due
            fh.write('"id": "')
        time.sleep(0.12)
        self.assertFalse(self.dispatched(root), "a growing partial file must not be ticked on a sweep")
        self.assertFalse(list((od / "processed").glob("*.rejected")), "the growing partial file was rejected")
        with f.open("a", encoding="utf-8") as fh:  # complete handoff with the full field set
            fh.write(WID + '", "from": "test", "to": "orchestrator", "created": "2026-12-26T12:00:00", '
                           '"fingerprint": "fp123", "idem_key": "", "goal": "test handoff goal"}')
        ok = wait_for(lambda: self.dispatched(root), 5.0)
        watcher.request_stop()
        t.join(timeout=10)
        self.assertTrue(ok, "the completed handoff was not planned")
        self.assertEqual(len(self.calls(counter)), 1)

    def test_missed_watch_event_recovered_by_sweep(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        # snapshot_fn that never changes = a watch event the watcher missed.
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, manager_timeout=20,
                                          tick_interval=1.0, watch_poll=0.1, sweep_interval=1.0,
                                          snapshot_fn=lambda inbox: {}, env=ENV, log=noop)
        t = threading.Thread(target=watcher.run, daemon=True)
        t.start()
        time.sleep(0.25)
        t0 = time.monotonic()
        self.write_handoff(od)
        ok = wait_for(lambda: self.dispatched(root), 5.0)
        elapsed = time.monotonic() - t0
        watcher.request_stop()
        t.join(timeout=10)
        self.assertTrue(ok, "sweep did not recover the missed handoff")
        print(f"\nSWEEP_RECOVERY_S={elapsed:.3f}")
        self.assertLess(elapsed, 4.0, f"sweep recovery took {elapsed:.3f}s")
        self.assertEqual(len(self.calls(counter)), 1)
        self.assertTrue(all(x["reason"] == "sweep" for x in watcher.ticks),
                        [x["reason"] for x in watcher.ticks])

    def test_startup_reconciliation_picks_up_queued_handoff(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        self.write_handoff(od)  # arrived while the watcher was down
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, manager_timeout=20,
                                          tick_interval=1.0, watch_poll=0.1, sweep_interval=1.0,
                                          env=ENV, log=noop)
        t0 = time.monotonic()
        watcher.run(max_seconds=4.0, max_ticks=1)
        elapsed = time.monotonic() - t0
        self.assertTrue(self.dispatched(root))
        print(f"\nSTARTUP_RECOVERY_S={elapsed:.3f}")
        self.assertLess(elapsed, 3.0)
        self.assertEqual(len(self.calls(counter)), 1)
        self.assertTrue(watcher.ticks and watcher.ticks[0]["reason"] == "sweep")

    # 5. safe shutdown + singleton lock
    def test_safe_shutdown_and_singleton_lock(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        msgs = []
        rc = inbox_tick.run_watch(root, manager_cmd=mgr, env=ENV, log=msgs.append, max_seconds=0.5)
        self.assertEqual(rc, 0)
        self.assertTrue(any("watcher stopped" in m for m in msgs), msgs)
        # Lock was released on shutdown.
        lockp = od / "inbox_watch.lock"
        l1 = inbox_tick.acquire_instance_lock(lockp)
        self.assertIsNotNone(l1)
        l2 = inbox_tick.acquire_instance_lock(lockp)
        self.assertIsNone(l2, "second watcher must not acquire the singleton lock")
        l1.close()
        l3 = inbox_tick.acquire_instance_lock(lockp)
        self.assertIsNotNone(l3)
        l3.close()
        # Stopped watcher does nothing when a handoff arrives later.
        watcher = inbox_tick.InboxWatcher(root, manager_cmd=mgr, env=ENV, log=noop)
        watcher.request_stop()
        t0 = time.monotonic()
        watcher.run(max_seconds=2.0)
        self.assertLess(time.monotonic() - t0, 0.5)
        self.write_handoff(od)
        time.sleep(0.4)
        self.assertEqual(len(self.calls(counter)), 0)
        self.assertEqual(watcher.ticks, [])
        # Headless stop file: works with no console (Windows CREATE_NO_WINDOW).
        root2 = self.make_root()
        od2 = root2 / "orchestrator"
        watcher2 = inbox_tick.InboxWatcher(root2, manager_cmd=mgr, env=ENV, log=noop)
        th = threading.Thread(target=lambda: watcher2.run(max_seconds=5.0), daemon=True)
        th.start()
        time.sleep(0.2)
        t0 = time.monotonic()
        (od2 / "inbox_watch.stop").write_text("stop\n", encoding="utf-8")
        th.join(timeout=3)
        self.assertFalse(th.is_alive(), "watcher did not stop on stop file")
        self.assertLess(time.monotonic() - t0, 1.0)

    # 6. retry backoff is respected by the watcher's sweep
    def test_future_retry_is_not_ticked_early(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        (od / "inbox" / f"{WID}.json.retry").write_text(
            json.dumps({"tries": 1, "next_at": time.time() + 30}), encoding="utf-8")
        due, soonest = inbox_tick.actionable_state(od)
        self.assertFalse(due)
        self.assertIsNotNone(soonest)
        self.assertGreater(soonest, time.time() + 20)

    def test_tick_once_refuses_proactive_bad_concurrency_and_watch_vault(self):
        import subprocess, shutil
        bare = Path(tempfile.mkdtemp(prefix="inbox-tick-bare-", dir=os.environ.get("TMPDIR") or None))
        try:
            (bare / "ALLOW-PROACTIVE").write_text("vault-path\n", encoding="utf-8")
            rc = orchestrator.tick_once(bare, log=noop)
            self.assertEqual(rc, 2, "tick_once must refuse a proactive root")
            self.assertFalse((bare / "orchestrator").exists(), "refusal must not create dirs")
            root = self.make_root()
            rc2 = orchestrator.tick_once(root, log=noop, plan_concurrency=0)
            self.assertEqual(rc2, 2, "plan_concurrency < 1 must be refused")
            r = subprocess.run([sys.executable, str(ORCH_DIR / "orchestrator.py"), "--root", str(root),
                                "--watch", "--vault", "somedir"],
                               capture_output=True, text=True, timeout=30, env=dict(os.environ, PYTHONPATH=str(STUBS)))
            self.assertEqual(r.returncode, 2, r.stdout[-300:])
            self.assertIn("vault", r.stdout.lower())
        finally:
            shutil.rmtree(bare, ignore_errors=True)

    # 7. watch mode refuses to run when the proactive brain is on (same guard as orchestrator.py --watch)
    def test_blocked_plan_ticks_only_at_the_slow_blocked_cadence(self):
        root = self.make_root()
        od = root / "orchestrator"
        (od / "plans" / "W-blk.json").write_text(json.dumps({"state": "blocked", "briefs": [{"stem": "s"}]}),
                                                 encoding="utf-8")
        self.assertFalse(orchestrator.pending_work(root), "a blocked plan is not a 1 s pending tick")
        self.assertTrue(orchestrator.blocked_plans(root))
        ticks = []
        w = inbox_tick.InboxWatcher(root, tick_interval=5.0, watch_poll=0.02, sweep_interval=5.0,
                                    blocked_interval=30.0, tick_fn=lambda _r: ticks.append(time.time()),
                                    log=noop)
        t = threading.Thread(target=w.run, kwargs={"max_seconds": 0.4}, daemon=True)
        t.start()
        t.join(10)
        self.assertEqual(ticks, [], "blocked plans must not tick at the fast cadence")
        w2 = inbox_tick.InboxWatcher(root, tick_interval=5.0, watch_poll=0.02, sweep_interval=5.0,
                                     blocked_interval=0.15, tick_fn=lambda _r: ticks.append(time.time()),
                                     log=noop)
        t = threading.Thread(target=w2.run, kwargs={"max_seconds": 0.5}, daemon=True)
        t.start()
        t.join(10)
        self.assertGreaterEqual(len(ticks), 1, "blocked plans are revisited on the slow blocked cadence")
        self.assertLessEqual(len(ticks), 5, "not once per poll")

    def test_has_pending_is_not_asked_when_no_tick_can_follow(self):
        root = self.make_root()
        asks = []

        def pending(_r):
            asks.append(1)
            return False

        w = inbox_tick.InboxWatcher(root, tick_interval=5.0, watch_poll=0.05, sweep_interval=5.0,
                                    pending_fn=pending, tick_fn=lambda _r: None, log=noop)
        t = threading.Thread(target=w.run, kwargs={"max_seconds": 0.5}, daemon=True)
        t.start()
        t.join(10)
        self.assertLessEqual(len(asks), 1,
                             "pending check runs only when a tick is due (startup sweep), never every poll")

    def test_malformed_file_with_future_mtime_does_not_stall_ticks(self):
        root = self.make_root()
        od = root / "orchestrator"
        bad = od / "inbox" / "W-future.json"
        bad.write_text('{"broken": ', encoding="utf-8")
        future = time.time() + 3600
        os.utime(bad, (future, future))
        ticks = []
        w = inbox_tick.InboxWatcher(root, tick_interval=0.1, watch_poll=0.02, sweep_interval=0.1,
                                    tick_fn=lambda _r: ticks.append(time.time()), log=noop)
        t = threading.Thread(target=w.run, kwargs={"max_seconds": 0.5}, daemon=True)
        t.start()
        t.join(10)
        self.assertGreaterEqual(len(ticks), 1,
                                "a future mtime must not be treated as partial and stall every tick")

    def test_in_process_failure_falls_back_to_subprocess(self):
        root = self.make_root()
        self.write_handoff(root / "orchestrator")
        real = orchestrator.tick_once

        def boom(*_a, **_k):
            raise RuntimeError("boom")

        orchestrator.tick_once = boom
        self.addCleanup(setattr, orchestrator, "tick_once", real)  # restore even on assertion failure
        mgr = json.dumps([sys.executable, "-c",
                          "import json;print(json.dumps({'already_done': False, 'reason': 'atomic check plan', 'atomic': True,"
                          " 'subagents': [{'piece': 'p', 'done_means': 'd', 'kind': 'coding', 'phase': 1, 'owns': ['work.md']},"
                          " {'piece': 'check p', 'done_means': 'Verdict line', 'kind': 'review', 'phase': 2, 'needs': [1], 'check': True, 'owns': ['qa/check/']}]}))"])
        rc, tail = inbox_tick.run_tick(root, manager_cmd=mgr, manager_timeout=30, timeout=90, env=ENV)
        self.assertEqual(rc, 0, tail)
        self.assertTrue((root / "orchestrator" / "plans" / f"{WID}.json").exists(),
                        "the subprocess fallback ran the tick after the in-process failure")

    def test_in_process_interrupt_propagates_without_subprocess_fallback(self):
        root = self.make_root()
        self.write_handoff(root / "orchestrator")
        real = orchestrator.tick_once

        def interrupt(*_a, **_k):
            raise KeyboardInterrupt("stop")

        orchestrator.tick_once = interrupt
        self.addCleanup(setattr, orchestrator, "tick_once", real)
        with self.assertRaises(KeyboardInterrupt):
            inbox_tick.run_tick(root, manager_timeout=30, timeout=30, env={"X_A": "1"})
        self.assertFalse(list((root / "orchestrator" / "plans").glob("*.json")),
                         "no subprocess tick after an interrupt")
        self.assertNotIn("X_A", os.environ, "env overrides restored after the interrupt")
        self.assertTrue(inbox_tick._TICK_GUARD.acquire(blocking=False),
                        "the process-wide tick guard is released after the interrupt")
        inbox_tick._TICK_GUARD.release()

    def test_watch_refuses_vault_flag(self):
        root = self.make_root()
        r = subprocess.run([sys.executable, str(ORCH_DIR / "orchestrator.py"), "--root", str(root),
                            "--watch", "--vault", str(root / "vault")],
                           capture_output=True, text=True, timeout=60,
                           env=dict(os.environ, PYTHONPATH=str(STUBS)))
        self.assertEqual(r.returncode, 2, (r.stdout + r.stderr)[-400:])
        self.assertIn("--vault with --watch", r.stdout + r.stderr)

    def test_settled_non_actionable_file_leaves_last_snapshot_current(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        (od / "inbox" / f"{WID}.json.claim").write_text(str(os.getpid()), encoding="utf-8")
        ticks = []
        w = inbox_tick.InboxWatcher(root, tick_interval=5.0, watch_poll=0.05, sweep_interval=5.0,
                                    tick_fn=lambda _r: ticks.append(1), log=noop)
        t = threading.Thread(target=w.run, kwargs={"max_seconds": 0.5}, daemon=True)
        t.start()
        t.join(10)
        self.assertEqual(ticks, [], "a handoff held by a live claim is not actionable")
        self.assertIn(f"{WID}.json", w.last_snapshot,
                      "the settled snapshot must be remembered so changed turns False after it settles")

    def test_watch_refuses_when_proactive_on(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        (root / "ALLOW-PROACTIVE").write_text("vault-path\n", encoding="utf-8")
        rc = inbox_tick.run_watch(root, log=noop, max_seconds=0.5)
        self.assertEqual(rc, 2)
        self.assertFalse((od / "plans" / f"{WID}.json").exists())
        self.assertTrue((od / "inbox" / f"{WID}.json").exists())


    def test_event_during_settle_poll_is_not_lost(self):
        root = self.make_root()
        od = root / "orchestrator"
        ticks = []
        w = inbox_tick.InboxWatcher(root, tick_interval=30.0, watch_poll=0.1, sweep_interval=30.0,
                                    tick_fn=lambda _r: ticks.append(time.time()), log=noop)
        t = threading.Thread(target=w.run, kwargs={"max_seconds": 2.0}, daemon=True)
        t.start()
        time.sleep(0.35)  # startup sweep has run; next sweep is ~30 s away
        f = od / "inbox" / f"{WID}.json"
        ins = {"schema": "hermes-work-instruction/1", "id": WID, "from": "test", "to": "orchestrator",
               "created": "2026-12-26T12:00:00", "fingerprint": "fp123", "idem_key": "", "goal": "goal"}
        f.write_text(json.dumps(ins), encoding="utf-8")
        time.sleep(0.05)  # rewrite while the watcher is in its settle poll
        ins["goal"] = "goal changed during settle"
        f.write_text(json.dumps(ins), encoding="utf-8")
        ok = wait_for(lambda: len(ticks) >= 1, 1.5)
        w.request_stop()
        t.join(timeout=5)
        self.assertTrue(ok, "a change during the settle poll must still trigger a tick promptly")

    def test_invalid_file_with_partial_age_is_rejected_promptly_with_long_sweep(self):
        root = self.make_root()
        od = root / "orchestrator"
        ticks = []
        w = inbox_tick.InboxWatcher(root, tick_interval=30.0, watch_poll=0.05, sweep_interval=30.0,
                                    tick_fn=lambda _r: ticks.append(time.time()), log=noop)
        t = threading.Thread(target=w.run, kwargs={"max_seconds": 6.0}, daemon=True)
        t.start()
        time.sleep(0.2)
        f = od / "inbox" / "W-bad.json"
        f.write_text('{"broken": ', encoding="utf-8")
        ok = wait_for(lambda: len(ticks) >= 1, 4.5)
        w.request_stop()
        t.join(timeout=5)
        self.assertTrue(ok, "after the 1 s partial window the invalid file must be ticked without waiting for a long sweep")

    def test_busy_tick_backs_off_and_does_not_flood(self):
        root = self.make_root()
        od = root / "orchestrator"
        self.write_handoff(od)
        real = inbox_tick.run_tick
        calls = {"n": 0}

        def busy(*_a, **_k):
            calls["n"] += 1
            return inbox_tick.PIPELINE_BUSY_RC, "previous in-process tick still running"

        inbox_tick.run_tick = busy
        try:
            w = inbox_tick.InboxWatcher(root, tick_interval=0.05, sweep_interval=0.05, watch_poll=0.02, log=noop)
            w.run(max_seconds=0.6)
        finally:
            inbox_tick.run_tick = real
        self.assertEqual(w.total_ticks, 1, "a busy result must back off, not tick every sweep")
        self.assertGreaterEqual(w.busy_backoff, 1.0)

    def test_env_none_unsets_and_restores(self):
        root = self.make_root()
        seen = []
        real = orchestrator.tick_once
        os.environ["X_UNSET_ME"] = "keep"
        self.addCleanup(os.environ.pop, "X_UNSET_ME", None)
        orchestrator.tick_once = lambda *a, **k: (seen.append(os.environ.get("X_UNSET_ME")), 0)[1]
        try:
            rc, _tail = inbox_tick.run_tick(root, env={"X_UNSET_ME": None}, timeout=5)
        finally:
            orchestrator.tick_once = real
        self.assertEqual(rc, 0)
        self.assertEqual(seen, [None], "env None must unset the variable inside the tick")
        self.assertEqual(os.environ.get("X_UNSET_ME"), "keep", "the original value is restored afterwards")

    def test_second_root_refused_while_another_roots_tick_is_alive(self):
        root1 = self.make_root()
        root2 = self.make_root()
        self.write_handoff(root1 / "orchestrator")
        code = ("import time, json; time.sleep(1.0); print(json.dumps({'already_done': False, 'reason': 'slow plan', "
                "'subagents': [{'piece': 'do the thing', 'done_means': 'proof', 'kind': 'coding', 'phase': 1}]}))")
        mgr = [sys.executable, "-c", code]
        rc, _tail = inbox_tick.run_tick(root1, manager_cmd=mgr, env=ENV, manager_timeout=5, timeout=0.1)
        self.assertEqual(rc, inbox_tick.PIPELINE_BUSY_RC)
        rc2, tail2 = inbox_tick.run_tick(root2, manager_cmd=mgr, env=ENV, manager_timeout=5, timeout=0.1)
        self.assertEqual(rc2, inbox_tick.PIPELINE_BUSY_RC, tail2)
        self.assertIn("another in-process tick", tail2)
        key = str(root1.resolve())
        self.assertTrue(wait_for(lambda: key not in inbox_tick._INFLIGHT or
                                 not inbox_tick._INFLIGHT[key].is_alive(), 20.0))

    def test_rejected_handoff_queues_report(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, _counter = self.make_manager(root)
        note = root / "report-note.md"
        (od / "report-note.txt").write_text(str(note), encoding="utf-8")
        bad = od / "inbox" / "bad.json"
        bad.write_text(json.dumps({"id": "not-an-id!", "to": "orchestrator",
                                   "goal": "x", "report_to_main": True, "label": "bad one"}),
                       encoding="utf-8")
        orchestrator.process_inbox(root, mgr, 20, noop)
        lines = note.read_text(encoding="utf-8").splitlines() if note.exists() else []
        self.assertTrue(lines, "rejected handoff did not write a report line")
        self.assertIn("| bad | blocked |", lines[-1])
        self.assertIn("bad one", lines[-1])

    # Restored from main: tick_once refuses a live root without the marker, and a root that is
    # switched live (marker present) when called as a test root.
    def test_tick_once_refuses_live_and_misplaced_root(self):
        root = self.make_root()
        msgs = []
        # live_queue without the marker is refused
        rc = orchestrator.tick_once(root, live_queue=True, log=msgs.append)
        self.assertEqual(rc, 2)
        self.assertFalse((root / "test-queue").exists() and any((root / "test-queue").iterdir()),
                         "a refused live tick must not queue anything")
        # marker present but called as test root is refused
        (root / "ALLOW-LIVE-QUEUE").write_text("on\n", encoding="utf-8")
        rc = orchestrator.tick_once(root, live_queue=False, log=msgs.append)
        self.assertEqual(rc, 2)
        self.assertTrue(any("live" in m.lower() for m in msgs), msgs)

    # Restored from main: the subprocess fallback path runs and its timeout branch returns 124.
    def test_subprocess_fallback_runs_and_times_out(self):
        root = self.make_root()
        od = root / "orchestrator"
        mgr, counter = self.make_manager(root)
        self.write_handoff(od)
        rc, tail = inbox_tick.run_tick(root, manager_cmd=mgr, env=ENV, manager_timeout=20,
                                       timeout=60, in_process=False)
        self.assertEqual(rc, 0, tail)
        self.assertTrue(self.dispatched(root))
        self.assertEqual(len(self.calls(counter)), 1)
        # timeout branch: kill the child when the cap is tiny
        root2 = self.make_root()
        od2 = root2 / "orchestrator"
        self.write_handoff(od2)
        rc2, tail2 = inbox_tick.run_tick(root2, manager_cmd=mgr, env=ENV, manager_timeout=20,
                                         timeout=0.05, in_process=False)
        self.assertEqual(rc2, 124)
        self.assertIn("timed out", tail2)

    def test_locked_rejected_handoff_does_not_crash_batch(self):
        """A rejected handoff locked during its move must not stop valid handoffs in the batch."""
        root = self.make_root()
        od = root / "orchestrator"
        mgr, _counter = self.make_manager(root)
        bad = od / "inbox" / "bad-locked.json"
        bad.write_text(json.dumps({"id": "not-an-id!", "to": "orchestrator", "goal": "x"}),
                       encoding="utf-8")
        self.write_handoff(od)
        real_replace = os.replace

        def locked(src, dst):
            if Path(str(src)).name == "bad-locked.json":
                raise PermissionError("locked by antivirus")
            return real_replace(src, dst)

        with mock.patch("orchestrator.os.replace", side_effect=locked):
            orchestrator.process_inbox(root, mgr, 20, noop)
        self.assertTrue((od / "plans" / f"{WID}.json").exists(),
                        "a locked rejected handoff must not drop a valid plan in the same batch")
        self.assertTrue(bad.exists(), "the locked handoff stays in the inbox for the next tick")
        self.assertFalse((od / "processed" / "bad-locked.json.rejected").exists(),
                         "no rejected record is written while the move is locked")

    def test_rejected_handoff_queues_report_line(self):
        """A rejected handoff marked report_to_main queues a blocked report line."""
        root = self.make_root()
        od = root / "orchestrator"
        mgr, _counter = self.make_manager(root)
        note = root / "reports-note.md"
        (od / "report-note.txt").write_text(str(note), encoding="utf-8")
        bad = od / "inbox" / "bad.json"
        bad.write_text(json.dumps({"id": "not-an-id!", "to": "orchestrator",
                                   "goal": "x", "report_to_main": True, "label": "bad one"}),
                       encoding="utf-8")
        orchestrator.process_inbox(root, mgr, 20, noop)
        self.assertTrue(note.exists(), "rejected handoff did not queue a report line")
        text = note.read_text(encoding="utf-8")
        self.assertIn("| blocked |", text)
        self.assertIn("bad one", text)


if __name__ == "__main__":
    unittest.main()
