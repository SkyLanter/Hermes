#!/usr/bin/env python3
"""Tests for the orchestrator lease lock and stale-lock recovery.

The lock is a JSON lease that the holder refreshes with a heartbeat. A waiter takes it
over when the owner pid is gone or the heartbeat is older than LOCK_STALE_S, so a stale
or held lock never blocks dispatch. A live, fresh holder is still respected.

Run from the repo root:
    python -m unittest tests.test_orchestrator_lock_recovery -v
"""
import importlib.util
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
ORCH_DIR = REPO / "orchestrator"
SRC = ORCH_DIR / "orchestrator.py"
STUBS = HERE / "stubs"


def _load():
    rg = types.ModuleType("review_gate")
    rr = types.ModuleType("review_runner")
    rg.load_settings = lambda p: {}
    rg.collect = lambda *a, **k: None
    rg.sticky = lambda plan: False
    rg.reason = lambda plan: ""
    rg.tick = lambda plan, cfg, slot_busy=False, refuse=None, start_review=None: "done"
    rg.filter_reports = lambda plan, reports, cfg, name: reports
    rg.result_tag = lambda plan, cfg: "result"
    rg.status_line = lambda plan: ""
    rr.busy = lambda d: False
    rr.unsupported = lambda rv: ""
    rr.launch = lambda od, pl, folders: None
    sys.modules.setdefault("review_gate", rg)
    sys.modules.setdefault("review_runner", rr)
    if str(ORCH_DIR) not in sys.path:
        sys.path.insert(0, str(ORCH_DIR))
    spec = importlib.util.spec_from_file_location("orchestrator_lock_under_test", SRC)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


orch = _load()

DECISION = {
    "reason": "one atomic piece with its independent check",
    "atomic": True,
    "subagents": [
        {"piece": "do the thing", "done_means": "thing verified", "kind": "coding",
         "phase": 1, "owns": ["thing.txt"]},
        {"piece": "check the thing with real tests", "done_means": "Verdict line",
         "kind": "review", "phase": 2, "needs": [1], "check": True, "owns": ["qa/check/"]},
    ],
}


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait(timeout=20)
    return p.pid


def read_lease(path, tries=100):
    """Read a live lease file. The heartbeat rewrites it by rename, so retry the brief gap."""
    for _ in range(tries):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except (FileNotFoundError, PermissionError, OSError, ValueError):
            time.sleep(0.01)
    raise AssertionError(f"lease file never readable: {path}")


def lease_json(pid, heartbeat, token="old-token"):
    # socket.gethostname() matches the host _lease_stale compares against, on Windows and Ubuntu CI alike.
    return json.dumps({"pid": pid, "host": socket.gethostname(),
                       "token": token, "started": heartbeat, "heartbeat": heartbeat})


class LeaseUnitTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "orchestrator" / "orchestrator.lock"
        self.path.parent.mkdir(parents=True)
        self._old_hb = orch.LOCK_HEARTBEAT_S
        self._old_stale = orch.LOCK_STALE_S
        self._old_claim_timeout = orch.LOCK_CLAIM_TIMEOUT_S

    def tearDown(self):
        orch.LOCK_HEARTBEAT_S = self._old_hb
        orch.LOCK_STALE_S = self._old_stale
        orch.LOCK_CLAIM_TIMEOUT_S = self._old_claim_timeout
        self.tmp.cleanup()

    def test_lease_from_dead_pid_is_recovered(self):
        self.path.write_text(lease_json(dead_pid(), time.time() - 10), encoding="utf-8")
        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNotNone(lock)
        cur = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(cur["pid"], os.getpid())
        self.assertTrue(any("recovered stale orchestrator lock" in m for m in msgs), msgs)
        lock.close()
        self.assertFalse(self.path.exists())

    def test_live_holder_with_stale_heartbeat_is_recovered(self):
        # Owner pid is alive (this process) but its heartbeat is far older than the stale limit.
        self.path.write_text(lease_json(os.getpid(), time.time() - 3600), encoding="utf-8")
        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNotNone(lock)
        cur = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertNotEqual(cur["token"], "old-token")
        self.assertTrue(any("heartbeat is" in m for m in msgs), msgs)
        lock.close()

    def test_live_fresh_holder_is_respected(self):
        first = orch.acquire_lock(self.path)
        self.assertIsNotNone(first)
        try:
            second = orch.acquire_lock(self.path)
            self.assertIsNone(second)
            # The holder's record is untouched by the refused waiter.
            cur = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(cur["token"], first.token)
        finally:
            first.close()
        self.assertFalse(self.path.exists())
        third = orch.acquire_lock(self.path)
        self.assertIsNotNone(third)
        third.close()

    def test_legacy_empty_lock_file_recovers_when_old(self):
        self.path.write_text("", encoding="utf-8")
        old = time.time() - 3600
        os.utime(self.path, (old, old))
        msgs = []
        lock = orch.acquire_lock(self.path, log=msgs.append)
        self.assertIsNotNone(lock)
        self.assertTrue(any("no owner record" in m for m in msgs), msgs)
        lock.close()

    def test_fresh_unreadable_lock_file_is_not_stolen(self):
        self.path.write_text("", encoding="utf-8")
        self.assertIsNone(orch.acquire_lock(self.path))

    def test_old_lock_file_held_open_by_legacy_process_is_recovered(self):
        # A hung old-version tick kept the empty lock file open without delete sharing, so an
        # atomic replace cannot touch it; the in-place fallback must still take the lease.
        with open(self.path, "a+", encoding="utf-8"):
            old = time.time() - 3600
            os.utime(self.path, (old, old))
            msgs = []
            lock = orch.acquire_lock(self.path, log=msgs.append)
            self.assertIsNotNone(lock)
            cur = json.loads(self.path.read_text(encoding="utf-8"))
            self.assertEqual(cur["pid"], os.getpid())
            self.assertTrue(any("no owner record" in m for m in msgs), msgs)
            lock.close()

    def test_heartbeat_refreshes_while_held(self):
        orch.LOCK_HEARTBEAT_S = 0.05
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        try:
            before = read_lease(self.path)["heartbeat"]
            time.sleep(0.35)
            after = read_lease(self.path)["heartbeat"]
            self.assertGreater(after, before)
        finally:
            lock.close()

    def test_close_does_not_delete_a_successors_lease(self):
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        # Simulate another tick taking over the file after this holder went stale.
        successor = {"pid": os.getpid(), "host": socket.gethostname(),
                     "token": "successor-token", "started": time.time(), "heartbeat": time.time()}
        self.path.write_text(json.dumps(successor), encoding="utf-8")
        lock.close()
        self.assertTrue(self.path.exists())
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["token"], "successor-token")

    def test_release_marks_record_released_when_unlink_fails_and_reacquires(self):
        # A legacy handle holds the file open so unlink fails on release. The record must be
        # marked released in place so the same process can reacquire at once.
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        with mock.patch.object(Path, "unlink", side_effect=PermissionError(13, "held open")):
            lock.close()
        cur = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertTrue(cur.get("released"))
        self.assertEqual(cur["token"], lock.token)
        again = orch.acquire_lock(self.path)
        self.assertIsNotNone(again, "a released lease must not block reacquire")
        self.assertNotEqual(again.token, lock.token)
        again.close()

    def test_transient_read_failure_does_not_drop_a_valid_lease(self):
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        try:
            with mock.patch.object(orch, "_lease_read_checked", return_value=(None, True)):
                self.assertTrue(lock.held(), "a transient read failure must not drop the lease")
                self.assertFalse(lock.lost)
            self.assertTrue(lock.held())
        finally:
            lock.close()

    def test_held_reports_false_and_marks_lost_after_takeover(self):
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        try:
            self.assertTrue(lock.held())
            successor = {"pid": os.getpid(), "host": socket.gethostname(),
                         "token": "successor-token", "started": time.time(), "heartbeat": time.time()}
            self.path.write_text(json.dumps(successor), encoding="utf-8")
            self.assertFalse(lock.held())
            self.assertTrue(lock.lost)
        finally:
            lock.close()
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["token"], "successor-token")

    def _make_claim_dir(self, owner):
        claim = orch._LeaseClaim(self.path)
        claim.claim_dir.mkdir(parents=True, exist_ok=True)
        if owner is not None:
            (claim.claim_dir / "owner.json").write_text(json.dumps(owner), encoding="utf-8")
        return claim

    def test_claim_reclamation_removes_the_exact_observed_stale_claim(self):
        claim = self._make_claim_dir({"pid": dead_pid(), "host": socket.gethostname(),
                                      "token": "observed-old", "time": time.time() - 3600})
        self.assertTrue(claim._clear_stale("observed-old"))
        self.assertFalse(claim.claim_dir.exists())

    def test_claim_reclamation_restores_a_newer_live_claim(self):
        # TOCTOU: a waiter judged claim token "observed-old" stale, but another worker already
        # replaced it with a live claim before the reclamation ran. The live claim must survive.
        claim = self._make_claim_dir({"pid": os.getpid(), "host": socket.gethostname(),
                                      "token": "live-new", "time": time.time()})
        self.assertFalse(claim._clear_stale("observed-old"))
        self.assertTrue(claim.claim_dir.exists(), "the live claim directory must be put back")
        owner = json.loads((claim.claim_dir / "owner.json").read_text(encoding="utf-8"))
        self.assertEqual(owner["token"], "live-new")

    def test_claim_reclamation_race_keeps_one_live_claim(self):
        # Several threads race to clear the same stale claim while a fresh live claim replaces it.
        import threading
        for _ in range(5):
            if (self.path.with_name(self.path.name + ".claim.d")).exists():
                __import__("shutil").rmtree(self.path.with_name(self.path.name + ".claim.d"), ignore_errors=True)
            self._make_claim_dir({"pid": os.getpid(), "host": socket.gethostname(),
                                  "token": "live-new", "time": time.time()})
            results = []
            def racer():
                c = orch._LeaseClaim(self.path)
                results.append(c._clear_stale("observed-old"))
            ts = [threading.Thread(target=racer) for _ in range(6)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(timeout=10)
            self.assertFalse(any(results), results)  # no racer may delete the live claim
            claim_dir = self.path.with_name(self.path.name + ".claim.d")
            self.assertTrue((claim_dir / "owner.json").exists())
            self.assertEqual(json.loads((claim_dir / "owner.json").read_text(encoding="utf-8"))["token"],
                             "live-new")

    def test_tick_once_aborts_without_planning_or_dispatching_after_lease_loss(self):
        # Production path: the holder still holds its _LeaseLock object but another tick already
        # recovered the lease file. The tick must refuse to plan or dispatch anything.
        root = Path(self.tmp.name) / "tickroot"
        od = root / "orchestrator"
        for d in ("inbox", "plans", "processed"):
            (od / d).mkdir(parents=True)
        (od / "inbox" / "W-lost-1.json").write_text(json.dumps(
            {"id": "W-lost-1", "to": "orchestrator", "goal": "must not dispatch", "label": "lost-test"}),
            encoding="utf-8")
        manager_cmd = [sys.executable, "-c", "import json; print(json.dumps(" + repr(DECISION) + "))"]
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        try:
            successor = {"pid": os.getpid(), "host": socket.gethostname(),
                         "token": "successor-token", "started": time.time(), "heartbeat": time.time()}
            self.path.write_text(json.dumps(successor), encoding="utf-8")
            msgs = []
            with mock.patch.object(orch, "acquire_lock", return_value=lock), \
                    mock.patch.object(orch, "advance") as adv, \
                    mock.patch.object(orch, "process_inbox") as pin:
                rc = orch.tick_once(root, manager_cmd=manager_cmd, log=msgs.append)
            self.assertEqual(rc, 0)
            self.assertTrue(any("lease lost" in m or "aborting tick" in m for m in msgs), msgs)
            self.assertEqual(adv.call_count, 0, "advance must not run after the lease is lost")
            self.assertEqual(pin.call_count, 0, "process_inbox must not run after the lease is lost")
            self.assertFalse((od / "plans" / "W-lost-1.json").exists())
            queue = root / "test-queue"
            self.assertEqual(list(queue.glob("*.md")) if queue.exists() else [], [])
        finally:
            lock.close()
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["token"], "successor-token")


    def test_acquire_lock_verification_failure_releases_the_written_lease(self):
        # If the post-write ownership check cannot run (claim timeout), acquire_lock must not
        # leave its fresh lease record behind blocking later ticks.
        self.path.write_text(lease_json(999999999, time.time() - 3600, token="dead-owner"), encoding="utf-8")
        with mock.patch.object(orch, "_lease_owned", side_effect=TimeoutError("claim busy")):
            self.assertIsNone(orch.acquire_lock(self.path))
        self.assertFalse(self.path.exists(), "a failed verification must release the lease it wrote")

    def test_acquire_lock_failed_ownership_check_releases_the_written_lease(self):
        # _lease_owned returning False (claim lost or successor) must still release our
        # record if it is on disk, never leaving a fresh lease behind.
        self.path.write_text(lease_json(999999999, time.time() - 3600, token="dead-owner"), encoding="utf-8")
        with mock.patch.object(orch, "_lease_owned", return_value=False):
            self.assertIsNone(orch.acquire_lock(self.path))
        self.assertFalse(self.path.exists(), "a failed ownership check must release the lease it wrote")

    def _block_lease_renames(self):
        """Emulate a legacy handle open without delete sharing (Windows): rename/replace of the lease fails."""
        lease = self.path
        real_rename, real_replace = os.rename, os.replace

        def blocked_rename(src, dst, *a, **k):
            if Path(src) == lease or Path(dst) == lease:
                raise PermissionError(13, "legacy handle open without delete sharing", str(src))
            return real_rename(src, dst, *a, **k)

        def blocked_replace(src, dst, *a, **k):
            if Path(src) == lease or Path(dst) == lease:
                raise PermissionError(13, "legacy handle open without delete sharing", str(dst))
            return real_replace(src, dst, *a, **k)

        return [mock.patch.object(orch.os, "rename", side_effect=blocked_rename),
                mock.patch.object(orch.os, "replace", side_effect=blocked_replace)]

    def test_mocked_rename_blocked_heartbeat_uses_in_place_fallback(self):
        # Mocks os.rename/os.replace for the lease path to emulate a legacy handle open without
        # delete sharing. The real Windows held-open behavior is proven in
        # tests/test_windows_lock_recovery_real.py; this test pins the fallback: the rename
        # heartbeat fails, so the in-place token-verified path must run and keep the lease fresh
        # past the stale limit instead of marking it lost.
        orch.LOCK_HEARTBEAT_S = 0.05
        # Generous stale window: a loaded CI host can starve the heartbeat thread for a few
        # hundred ms, and a 0.4s window made this test flaky there. 1.0s still proves the
        # in-place heartbeat keeps the lease fresh past LOCK_STALE_S.
        orch.LOCK_STALE_S = 1.0
        with open(self.path, "a+", encoding="utf-8"):
            old = time.time() - 3600
            os.utime(self.path, (old, old))
            patches = self._block_lease_renames()
            for p in patches:
                p.start()
            try:
                with mock.patch.object(orch, "_lease_write",
                                       wraps=orch._lease_write) as inplace:
                    lock = orch.acquire_lock(self.path)
                    self.assertIsNotNone(lock)
                    try:
                        first = read_lease(self.path)
                        self.assertEqual(first["token"], lock.token)
                        time.sleep(1.4)  # well past LOCK_STALE_S
                        self.assertGreater(inplace.call_count, 0,
                                           "no lease write ran; the fallback was never exercised")
                        inplace_args = [c.kwargs.get("expect_token") for c in inplace.call_args_list]
                        self.assertTrue(any(t == lock.token for t in inplace_args),
                                        "heartbeat writes must be token-checked: %r" % (inplace_args,))
                        second = read_lease(self.path)
                        self.assertGreater(second["heartbeat"], first["heartbeat"] + 0.9)
                        self.assertEqual(second["token"], lock.token)
                        self.assertNotEqual(second["token"], "old-token")
                        self.assertFalse(lock.lost, "heartbeat must not mark a recovered held-open lease lost")
                        self.assertTrue(lock._thread.is_alive())
                        # Still fresh: a second waiter must be refused while the in-place heartbeat runs.
                        self.assertIsNone(orch.acquire_lock(self.path))
                    finally:
                        lock.close()
            finally:
                for p in patches:
                    p.stop()

    def test_refresh_distinguishes_token_mismatch_from_io_failure(self):
        self.path.write_text(lease_json(os.getpid(), time.time(), token="mine"), encoding="utf-8")
        before = json.loads(self.path.read_text(encoding="utf-8"))["heartbeat"]
        self.assertEqual(orch._lease_refresh_if_token(self.path, "mine"), orch._REFRESH_OK)
        self.assertGreater(json.loads(self.path.read_text(encoding="utf-8"))["heartbeat"], before)
        # Wrong token: lost, and the live lease is not overwritten.
        self.assertEqual(orch._lease_refresh_if_token(self.path, "someone-else"), orch._REFRESH_LOST)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["token"], "mine")
        # Rename fails AND the in-place rewrite fails with an I/O error: error, not lost.
        patches = self._block_lease_renames()
        for p in patches:
            p.start()
        try:
            with mock.patch("builtins.open", side_effect=PermissionError(13, "share violation")):
                self.assertEqual(orch._lease_refresh_if_token(self.path, "mine"), orch._REFRESH_ERROR)
        finally:
            for p in patches:
                p.stop()
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["token"], "mine")

    def test_beat_retries_after_transient_io_error(self):
        orch.LOCK_HEARTBEAT_S = 0.05
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        real_refresh = orch._lease_refresh_if_token
        failing = {"on": True}

        def flaky(path, token):
            if failing["on"]:
                return orch._REFRESH_ERROR
            return real_refresh(path, token)

        try:
            with mock.patch.object(orch, "_lease_refresh_if_token", side_effect=flaky):
                before = read_lease(self.path)["heartbeat"]
                time.sleep(0.3)
                self.assertFalse(lock.lost, "an I/O error must not mark the lease lost")
                self.assertTrue(lock._thread.is_alive(), "an I/O error must not stop the heartbeat")
                self.assertEqual(read_lease(self.path)["heartbeat"], before)
                failing["on"] = False
                time.sleep(0.4)
                self.assertFalse(lock.lost)
                self.assertGreater(read_lease(self.path)["heartbeat"], before)
        finally:
            lock.close()

    def test_beat_marks_lost_when_token_mismatch(self):
        orch.LOCK_HEARTBEAT_S = 0.05
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        try:
            self.path.write_text(lease_json(os.getpid(), time.time(), token="successor-token"), encoding="utf-8")
            deadline = time.monotonic() + 3.0
            while not lock.lost and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(lock.lost, "a replaced lease must mark this holder lost")
            self.assertEqual(read_lease(self.path)["token"], "successor-token")
        finally:
            lock.close()

    def test_stale_claim_directory_for_dead_owner_is_recovered(self):
        claim = Path(str(self.path) + ".claim.d")
        claim.mkdir(parents=True)
        (claim / "owner.json").write_text(json.dumps(
            {"pid": dead_pid(), "host": socket.gethostname(), "token": "dead", "time": time.time()}),
            encoding="utf-8")
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock, "a claim left by a dead process must not block dispatch")
        self.assertFalse(claim.exists())
        lock.close()
        self.assertFalse(claim.exists(), "the claim directory must be released after use")
        self.assertFalse(self.path.exists())

    def test_stale_claim_directory_with_old_timestamp_is_recovered(self):
        claim = Path(str(self.path) + ".claim.d")
        claim.mkdir(parents=True)
        (claim / "owner.json").write_text(json.dumps(
            {"pid": os.getpid(), "host": socket.gethostname(), "token": "old", "time": time.time() - 3600}),
            encoding="utf-8")
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock, "a hung claim older than the stale limit must be taken over")
        lock.close()

    def test_legacy_claim_byte_lock_file_does_not_block(self):
        # A leftover ".claim" OS byte-lock file from the old version (possibly held open by an
        # inherited handle) is never touched; the new ".claim.d" directory claim ignores it.
        legacy = Path(str(self.path) + ".claim")
        with open(legacy, "a+", encoding="utf-8"):
            lock = orch.acquire_lock(self.path)
            self.assertIsNotNone(lock)
            lock.close()

    def test_live_claim_holder_times_out_and_is_not_removed(self):
        orch.LOCK_CLAIM_TIMEOUT_S = 0.2
        claim = Path(str(self.path) + ".claim.d")
        claim.mkdir(parents=True)
        (claim / "owner.json").write_text(json.dumps(
            {"pid": os.getpid(), "host": socket.gethostname(), "token": "live", "time": time.time()}),
            encoding="utf-8")
        t0 = time.monotonic()
        self.assertIsNone(orch.acquire_lock(self.path))
        self.assertLess(time.monotonic() - t0, 5.0)
        self.assertTrue(claim.exists(), "a live fresh claim must not be removed")

    def test_late_stale_claim_takeover_does_not_remove_winners_fresh_claim(self):
        # Waiter B judges the dead owner's claim stale (token "dead"). Before B reclaims it,
        # waiter A clears the stale claim and takes a fresh one. B's late reclaim must be a
        # no-op: A's fresh claim survives and B waits instead of holding a second claim.
        claim = Path(str(self.path) + ".claim.d")
        claim.mkdir(parents=True)
        (claim / "owner.json").write_text(json.dumps(
            {"pid": dead_pid(), "host": socket.gethostname(), "token": "dead", "time": time.time()}),
            encoding="utf-8")
        b = orch._LeaseClaim(self.path, timeout=0.3)
        stale, _reason, seen_token = b._claim_stale(time.time())
        self.assertTrue(stale)
        self.assertEqual(seen_token, "dead")
        a = orch._LeaseClaim(self.path, timeout=0.3)
        with a:  # A clears the stale claim and takes a fresh one
            self.assertFalse(b._clear_stale(seen_token),
                             "a late stale reclaim must not clear the winner's fresh claim")
            self.assertTrue(claim.exists(), "the winner's fresh claim must not be removed")
            self.assertEqual(json.loads((claim / "owner.json").read_text(encoding="utf-8"))["token"],
                             a._token)
            with self.assertRaises(TimeoutError):
                b.__enter__()
            self.assertEqual(json.loads((claim / "owner.json").read_text(encoding="utf-8"))["token"],
                             a._token)

    def test_two_waiters_racing_for_stale_lease_only_one_wins(self):
        # A stale lease with a dead owner pid. Two threads race acquire_lock; the claim must
        # let exactly one of them recover and hold the lease.
        import threading
        self.path.write_text(lease_json(dead_pid(), time.time() - 3600), encoding="utf-8")
        barrier = threading.Barrier(2)
        results, errors = [], []

        def race():
            try:
                barrier.wait(timeout=5)
                results.append(orch.acquire_lock(self.path))
            except Exception as e:  # noqa: BLE001
                errors.append(e)

        threads = [threading.Thread(target=race) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=20)
        self.assertFalse(errors, errors)
        self.assertEqual(len(results), 2, results)
        winners = [r for r in results if r is not None]
        self.assertEqual(len(winners), 1, "exactly one waiter may take over a stale lease")
        winner = winners[0]
        try:
            self.assertEqual(read_lease(self.path)["token"], winner.token)
            self.assertFalse(winner.lost)
            self.assertIsNone(orch.acquire_lock(self.path), "the live winner's lease must be respected")
        finally:
            winner.close()
        self.assertFalse(self.path.exists())

    def test_fresh_claim_between_mkdir_and_owner_write_is_not_stolen(self):
        # A claim directory created by mkdir whose owner.json is not written yet is fresh:
        # no waiter may take it over.
        orch.LOCK_CLAIM_TIMEOUT_S = 0.2
        claim = Path(str(self.path) + ".claim.d")
        claim.mkdir(parents=True)
        self.assertIsNone(orch.acquire_lock(self.path))
        self.assertTrue(claim.exists(), "a fresh owner-less claim must not be removed")

    def test_old_claim_without_owner_record_is_recovered(self):
        claim = Path(str(self.path) + ".claim.d")
        claim.mkdir(parents=True)
        old = time.time() - 3600
        os.utime(claim, (old, old))
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock, "an owner-less claim older than the stale limit must be recovered")
        lock.close()

    def test_claim_owner_write_failure_cleans_up_claim(self):
        # If owner.json cannot be written the half-made claim is removed at once, not left
        # behind for LOCK_CLAIM_STALE_S.
        orch.LOCK_CLAIM_TIMEOUT_S = 0.2
        claim = Path(str(self.path) + ".claim.d")

        def failing_write(self_, d):
            raise PermissionError(13, "share violation")

        with mock.patch.object(orch._LeaseClaim, "_write_owner", failing_write):
            self.assertIsNone(orch.acquire_lock(self.path))
        self.assertFalse(claim.exists(), "a claim whose owner record could not be written must be removed")
        lock = orch.acquire_lock(self.path)
        self.assertIsNotNone(lock)
        lock.close()

    def test_resumed_holder_after_losing_claim_cannot_touch_successor(self):
        # A holder paused past LOCK_CLAIM_STALE_S; a successor cleared its claim and wrote a
        # new lease. When the old holder resumes and exits, it must leave the successor's
        # claim and lease alone, and its token-checked writes must be refused as lost.
        c_old = orch._LeaseClaim(self.path, timeout=0.3)
        c_old.__enter__()
        try:
            owner = {"pid": os.getpid(), "host": socket.gethostname(),
                     "token": "old-claim", "time": time.time() - 3600}
            (c_old.claim_dir / "owner.json").write_text(json.dumps(owner), encoding="utf-8")
            c_new = orch._LeaseClaim(self.path, timeout=0.3)
            c_new.__enter__()
            try:
                c_old.__exit__(None, None, None)  # resumed holder exits: leave the successor alone
                self.assertTrue(c_new.claim_dir.exists(), "successor claim must not be deleted")
                self.assertEqual(json.loads((c_new.claim_dir / "owner.json").read_text(encoding="utf-8"))["token"],
                                 c_new._token)
            finally:
                c_new.__exit__(None, None, None)
            self.path.write_text(lease_json(os.getpid(), time.time(), token="successor-token"),
                                 encoding="utf-8")
            self.assertEqual(orch._lease_refresh_if_token(self.path, "old-token"), orch._REFRESH_LOST)
            self.assertEqual(orch._lease_refresh_in_place(self.path, "old-token"), orch._REFRESH_LOST)
            self.assertFalse(orch._lease_release_if_token(self.path, "old-token"))
            self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["token"],
                             "successor-token")
        finally:
            c_old.__exit__(None, None, None)


class DispatchRecoveryTests(unittest.TestCase):
    """End to end: a held lock is respected, then after the holder dies the next tick
    recovers the stale lease and dispatches the waiting handoff without any human step."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        td = Path(self.tmp.name)
        self.root = td / "root"
        self.od = self.root / "orchestrator"
        for d in ("inbox", "plans", "processed"):
            (self.od / d).mkdir(parents=True)
        self.procs = []
        (self.root / "device-router-status.json").write_text(json.dumps(
            {"at": "2026-12-26 15:00:00", "enabled": True,
             "devices": {"nuc2": "70% RAM, 0 jobs"}}), encoding="utf-8")
        (self.od / "inbox" / "W-lock-1.json").write_text(json.dumps(
            {"id": "W-lock-1", "to": "orchestrator", "goal": "prove lock recovery", "label": "lock-test"}),
            encoding="utf-8")
        self.manager_cmd = json.dumps([sys.executable, "-c", "import json; print(json.dumps(" + repr(DECISION) + "))"])

    def tearDown(self):
        for p in self.procs:
            try:
                p.kill()
                p.wait(timeout=5)
            except Exception:
                pass
            for stream in (p.stdout, p.stderr):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
        time.sleep(0.2)
        self.tmp.cleanup()

    def env(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUBS) + os.pathsep + str(ORCH_DIR)
        env["ORCH_LOCK_STALE_S"] = "0.6"
        env["ORCH_LOCK_HEARTBEAT_S"] = "0.1"
        return env

    def start_holder(self, lock_path):
        """A real second process taking the lease and holding it fresh (heartbeat on)."""
        script = Path(self.tmp.name) / "holder.py"
        script.write_text(
            "import sys, time\n"
            "sys.path.insert(0, r'%s')\n"
            "from orchestrator import acquire_lock\n"
            "lock = acquire_lock(sys.argv[1])\n"
            "print('READY' if lock else 'BUSY', flush=True)\n"
            "time.sleep(120)\n" % str(ORCH_DIR), encoding="utf-8")
        p = subprocess.Popen([sys.executable, str(script), str(lock_path)], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env())
        self.procs.append(p)
        return p

    def tick(self):
        return subprocess.run(
            [sys.executable, str(SRC), "--root", str(self.root), "--manager-cmd", self.manager_cmd],
            capture_output=True, text=True, timeout=60, env=self.env(), cwd=str(self.tmp.name))

    def test_held_lock_then_stale_recovers_and_dispatches(self):
        lock_path = self.od / "orchestrator.lock"
        holder = self.start_holder(lock_path)
        line = holder.stdout.readline().strip()
        if line != "READY":
            holder.kill()
            _, err = holder.communicate(timeout=5)
            self.fail(f"holder did not take the lease: {err[:400]}")

        # While the holder is alive and refreshing its heartbeat, the lease is refused and
        # nothing dispatches. (A full tick would wait up to LOCK_WAIT_S for the holder, so the
        # live-refusal is checked directly; the waiting tick is covered by test_orchestrator_lock_wait.)
        self.assertIsNone(orch.acquire_lock(lock_path), "a live fresh holder must be respected")
        self.assertFalse((self.od / "plans" / "W-lock-1.json").exists())
        self.assertEqual(list((self.root / "test-queue").glob("*.md")) if (self.root / "test-queue").exists() else [], [])

        # The holder dies without releasing: the lease file is left stale (owner pid gone).
        holder.kill()
        holder.wait(timeout=10)
        self.assertTrue(lock_path.exists(), "killed holder should leave the stale lock file behind")
        # Wait past the stale window so the recovery tick cannot see the dead holder's last fresh
        # heartbeat (the holder beat every 0.1s; ORCH_LOCK_STALE_S is 0.6s in this test).
        stale_s = float(self.env()["ORCH_LOCK_STALE_S"])
        time.sleep(stale_s + 0.3)
        self.assertLess(read_lease(lock_path)["heartbeat"], time.time() - stale_s)

        # The next tick recovers the stale lease and plans + dispatches the waiting handoff.
        t0 = time.monotonic()
        r2 = self.tick()
        took = time.monotonic() - t0
        self.assertEqual(r2.returncode, 0, r2.stderr[-500:])
        out = r2.stdout + r2.stderr
        self.assertIn("recovered stale orchestrator lock", out, out[-800:])
        self.assertLess(took, 30.0)
        plan_path = self.od / "plans" / "W-lock-1.json"
        self.assertTrue(plan_path.exists())
        plan = json.loads(plan_path.read_text(encoding="utf-8"))
        self.assertEqual(len(plan["briefs"]), 2)
        queued = [q.name for q in (self.root / "test-queue").glob("*.md")]
        self.assertEqual(len(queued), 1)

        # Keeps dispatching: the next handoff lands and a later tick takes the lease normally and dispatches it.
        (self.od / "inbox" / "W-lock-2.json").write_text(json.dumps(
            {"id": "W-lock-2", "to": "orchestrator", "goal": "keep dispatching", "label": "lock-test-2"}),
            encoding="utf-8")
        r3 = self.tick()
        self.assertEqual(r3.returncode, 0, r3.stderr[-500:])
        self.assertTrue((self.od / "plans" / "W-lock-2.json").exists())
        self.assertEqual(len(list((self.root / "test-queue").glob("*.md"))), 2)

    def test_live_holder_with_stale_heartbeat_recovers_and_dispatches(self):
        # A hung holder: pid is still alive, but nothing refreshes its heartbeat.
        lock_path = self.od / "orchestrator.lock"
        script = Path(self.tmp.name) / "hung.py"
        script.write_text(
            "import json, os, socket, time\n"
            "json.dump({'pid': os.getpid(), 'host': socket.gethostname(),\n"
            "           'token': 'hung', 'started': time.time() - 3600, 'heartbeat': time.time() - 3600},\n"
            "          open(r'%s', 'w'))\n"
            "print('READY', flush=True)\n"
            "time.sleep(120)\n" % str(lock_path), encoding="utf-8")
        hung = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=self.env())
        self.procs.append(hung)
        if hung.stdout.readline().strip() != "READY":
            hung.kill()
            _, err = hung.communicate(timeout=5)
            self.fail(f"hung holder did not write its lease: {err[:400]}")

        r = self.tick()
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("recovered stale orchestrator lock", r.stdout + r.stderr)
        self.assertTrue((self.od / "plans" / "W-lock-1.json").exists())
        self.assertEqual(len(list((self.root / "test-queue").glob("*.md"))), 1)


if __name__ == "__main__":
    unittest.main()
