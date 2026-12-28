#!/usr/bin/env python3
"""Prove the device-router dispatcher never sits idle while queued work exists.

Run: python -m unittest tests/test_dispatcher_never_idle.py -v

Covers:
  * loop_delay: queued work -> only a tiny yield; running-only -> poll_busy_s; truly empty -> short backoff.
  * run_loop: queued pieces keep starting with no idle gap; a new piece arriving after idle is taken on the next tick.
  * dispatch_ready with the real D: with the RAM gate full and then freed, every queued piece launches as room opens.
"""
import copy
import importlib.util
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DISPATCHER = REPO / "device-router" / "dispatcher.py"


def load_dispatcher(home: Path):
    """Load dispatcher.py with every base path pointed at a temp folder for this test."""
    env = {
        "DEVICE_ROUTER_BASE": str(home / "base"),
        "DEVICE_ROUTER_SHARED": str(home / "shared"),
        "DEVICE_ROUTER_JOBS_LOCAL": str(home / "jobs-local"),
        "DEVICE_ROUTER_HERMES_HOME": str(home / "hermes-home"),
    }
    old = {k: os.environ.get(k) for k in env}
    os.environ.update(env)
    try:
        spec = importlib.util.spec_from_file_location("dispatcher_under_test", DISPATCHER)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class FakeDispatcher:
    """Launches one queued piece per tick when a slot is free; a launched piece ends job_s later."""

    def __init__(self, queued=0, slots=1, job_s=0.4):
        self.now = 0.0
        self.slots = slots
        self.job_s = job_s
        self.jobs = {f"j{i}": {"id": f"j{i}", "state": "queued"} for i in range(queued)}
        self.ends = {}
        self.launches = []
        self.paused = False
        self.cfg = {"poll_queued_s": 0.05, "poll_busy_s": 1.0, "poll_idle_min_s": 0.25, "poll_s": 5.0}

    def add(self, jid):
        self.jobs[jid] = {"id": jid, "state": "queued"}

    def tick(self):
        for jid, end in list(self.ends.items()):
            if self.now >= end - 1e-9 and self.jobs[jid]["state"] == "running":
                self.jobs[jid]["state"] = "done"
        running = [j for j in self.jobs.values() if j["state"] == "running"]
        queued = sorted([j for j in self.jobs.values() if j["state"] == "queued"], key=lambda j: j["id"])
        if not self.paused and queued and len(running) < self.slots:
            j = queued[0]
            j["state"] = "running"
            self.ends[j["id"]] = self.now + self.job_s
            self.launches.append((j["id"], self.now))
        return self.cfg


class LoopDelayTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.mod = load_dispatcher(Path(cls.td.name))

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_queued_work_gets_only_a_tiny_yield_even_after_long_idle(self):
        c = dict(self.mod.DEFAULT_CFG)
        self.assertLessEqual(self.mod.loop_delay(c, True, False, idle_streak=12), 0.1)
        self.assertEqual(self.mod.loop_delay(c, True, False, idle_streak=12), c["poll_queued_s"])
        c2 = dict(c, poll_queued_s=0.02)
        self.assertEqual(self.mod.loop_delay(c2, True, True, idle_streak=3), 0.02)

    def test_running_with_empty_queue_uses_busy_poll_not_idle_backoff(self):
        c = dict(self.mod.DEFAULT_CFG)
        self.assertEqual(self.mod.loop_delay(c, False, True, idle_streak=8), float(c["poll_busy_s"]))

    def test_truly_empty_queue_backs_off_short_then_caps_at_poll_s(self):
        c = dict(self.mod.DEFAULT_CFG)
        delays = [self.mod.loop_delay(c, False, False, n) for n in range(7)]
        self.assertEqual(delays, [0.25, 0.5, 1.0, 2.0, 4.0, 5.0, 5.0])


class RunLoopTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.td = tempfile.TemporaryDirectory()
        cls.mod = load_dispatcher(Path(cls.td.name))

    @classmethod
    def tearDownClass(cls):
        cls.td.cleanup()

    def test_queued_pieces_keep_starting_with_no_idle_gap(self):
        d = FakeDispatcher(queued=4, slots=1, job_s=0.4)
        busy_sleeps = []

        def sleep(s):
            if any(j["state"] == "queued" for j in d.jobs.values()):
                busy_sleeps.append(s)
            d.now += s

        self.mod.run_loop(d, sleep=sleep, max_steps=120)
        self.assertEqual([jid for jid, _ in d.launches], ["j0", "j1", "j2", "j3"])
        for j in d.jobs.values():
            self.assertEqual(j["state"], "done")
        gaps = [d.launches[i + 1][1] - d.launches[i][1] for i in range(3)]
        for gap in gaps:
            # Slot frees 0.4 s after start; next piece must start on the very next 0.05 s tick.
            self.assertLessEqual(gap, 0.4 + 0.05 + 1e-9, gaps)
        # While any queued or running piece existed, the loop never took a poll sleep (1 s or 5 s).
        self.assertTrue(busy_sleeps)
        self.assertTrue(all(s <= 0.05 + 1e-9 for s in busy_sleeps), busy_sleeps)

    def test_piece_arriving_after_idle_is_taken_on_the_next_tick(self):
        d = FakeDispatcher(queued=0)
        sleeps = []
        arrival = []

        def sleep(s):
            sleeps.append(s)
            d.now += s
            if d.now >= 1.0 and "late" not in d.jobs:
                d.add("late")
                arrival.append(d.now)

        self.mod.run_loop(d, sleep=sleep, max_steps=6)
        self.assertEqual(arrival, [1.75])
        # Empty ticks backed off 0.25 -> 0.5 -> 1.0; the new piece runs on the very next tick (no extra wait),
        # then the loop polls busy (1 s) while it runs.
        self.assertEqual(sleeps[:4], [0.25, 0.5, 1.0, 1.0])
        self.assertEqual(d.launches, [("late", 1.75)])

    def test_loop_only_backs_off_while_empty(self):
        d = FakeDispatcher(queued=0)
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            d.now += s

        self.mod.run_loop(d, sleep=sleep, max_steps=7)
        self.assertEqual(sleeps, [0.25, 0.5, 1.0, 2.0, 4.0, 5.0])

    def test_queued_no_progress_backs_off_after_60_ticks(self):
        d = FakeDispatcher(queued=1, slots=0)
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            d.now += s

        self.mod.run_loop(d, sleep=sleep, max_steps=80)
        self.assertEqual(d.launches, [])
        self.assertEqual(sleeps[:60], [0.05] * 60)
        self.assertTrue(all(s == 0.25 for s in sleeps[60:]), sleeps[55:])

    def test_kill_switch_paused_backs_off_instead_of_hot_looping_queued_work(self):
        d = FakeDispatcher(queued=3)
        sleeps = []

        def sleep(s):
            sleeps.append(s)
            d.now += s

        d.paused = True
        self.mod.PAUSED.write_text("paused", encoding="utf-8")
        try:
            self.mod.run_loop(d, sleep=sleep, max_steps=4)
        finally:
            self.mod.PAUSED.unlink()
        self.assertEqual(d.launches, [])
        self.assertEqual(sleeps, [0.25, 0.5, 1.0])


class DispatchReadyTest(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.home = Path(self.td.name)
        self.mod = load_dispatcher(self.home)

    def tearDown(self):
        self.td.cleanup()

    def test_queued_pieces_launch_as_ram_room_opens_without_idle_gaps(self):
        mod = self.mod
        c = copy.deepcopy(mod.DEFAULT_CFG)
        c["primary"] = "testw"
        c["balance_devices"] = ["testw"]
        c["difficulty_map"] = {"hard": ["testw"], "easy": ["testw"]}
        # A remote worker (local devices are refused by the dispatcher since PR #34); push_brief is
        # stubbed below so no ssh/scp is attempted.
        c["devices"]["testw"] = {"local": False, "ssh": "testw", "hostname": "testw.invalid",
                                 "ram_gate_pct": 92, "max_jobs": None}
        c["slack"]["enabled"] = False
        c["dispatch_wait_s"] = 0.02
        c["dispatch_wait_max_s"] = 5.0

        d = mod.D()
        jobs = {}
        for i in range(3):
            jid = f"job{i}"
            jobs[jid] = {"id": jid, "title": f"Job {i}", "state": "queued", "difficulty": "easy",
                         "queued_at": i + 1, "attempt": 0, "counted_attempts": 0, "history": [],
                         "attempts": [], "notify": False}
            jdir = mod.SHARED / jid
            jdir.mkdir(parents=True, exist_ok=True)
            (jdir / "brief.md").write_text(f"# {jid}\n", encoding="utf-8")
        d.jobs = jobs

        running = lambda: sum(1 for j in d.jobs.values() if j["state"] == "running")

        def fake_report(name, dev):
            # The single 92% RAM gate: room exists only while no piece is running on the worker.
            return {"ram": 30 if running() == 0 else 95.0, "worker_alive": True,
                    "at": time.time() + 0.001, "jobs": {}}

        mod.report = fake_report
        orig_push_brief = mod.push_brief
        mod.push_brief = lambda *a, **k: True  # no ssh/scp for the fake remote worker
        self.addCleanup(setattr, mod, "push_brief", orig_push_brief)
        d.reports["testw"] = fake_report("testw", c["devices"]["testw"])

        stop = threading.Event()

        def finisher():
            while not stop.is_set():
                now = time.time()
                for j in d.jobs.values():
                    if j["state"] == "running" and now - j["started"] >= 0.12:
                        j["state"] = "done"
                time.sleep(0.005)

        t = threading.Thread(target=finisher, daemon=True)
        t.start()
        try:
            t0 = time.time()
            launches = d.dispatch_ready(c)
            elapsed = time.time() - t0
        finally:
            stop.set()
            t.join(timeout=2)

        self.assertEqual(launches, 3)
        starts = sorted(j["started"] for j in d.jobs.values())
        self.assertEqual(len(starts), 3)
        gaps = [starts[i + 1] - starts[i] for i in range(2)]
        for gap in gaps:
            # Each piece finishes 0.12 s after start; the wait loop re-reads RAM every 0.02 s.
            self.assertLessEqual(gap, 0.12 + 0.25, gaps)
        self.assertLessEqual(elapsed, 1.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
