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
import importlib.util, json, os, sys, tempfile, threading, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
STUBS = Path(__file__).resolve().parent / "stubs"
for p in (str(ORCH_DIR), str(STUBS)):
    if p not in sys.path:
        sys.path.insert(0, p)


def _load_stub(name):
    spec = importlib.util.spec_from_file_location(name, STUBS / (name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# Load orchestrator with the test-only review stubs, then restore sys.modules so this module
# never shadows the real review_runner/review_gate for sibling test modules in the same run.
_saved = {n: sys.modules.get(n) for n in ("review_gate", "review_runner")}
sys.modules["review_gate"] = _load_stub("review_gate")
sys.modules["review_runner"] = _load_stub("review_runner")
try:
    import orchestrator  # noqa: E402
finally:
    for _n, _old in _saved.items():
        if _old is None:
            sys.modules.pop(_n, None)
        else:
            sys.modules[_n] = _old
import inbox_tick  # noqa: E402

ENV = {"PYTHONPATH": str(STUBS)}
WID = "W-20261226-120000-abcdef"


def noop(_msg):
    pass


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
                'echo {"already_done": false, "reason": "fake plan", "subagents": '
                '[{"piece": "do the thing", "done_means": "proof", "kind": "coding", "phase": 1}]}\r\n',
                encoding="utf-8")
            return ["cmd", "/c", str(bat), str(counter)], counter
        script = root / "fake_manager.py"
        script.write_text(
            "import json, sys\n"
            "with open(sys.argv[1], 'a', encoding='utf-8') as fh:\n"
            "    fh.write('call\\n')\n"
            "print(json.dumps({'already_done': False, 'reason': 'fake plan', 'subagents': [\n"
            "    {'piece': 'do the thing', 'done_means': 'proof', 'kind': 'coding', 'phase': 1}]}))\n",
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
        self.assertEqual(len(list((root / "test-queue").glob("*.md"))), 1)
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

    # 4. missed event recovery by sweep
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


if __name__ == "__main__":
    unittest.main()
