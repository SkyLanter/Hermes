#!/usr/bin/env python3
"""Tests for the self-looping orchestrator tick (orchestrator/orch_loop.py).

Run: python -m unittest tests.test_orch_loop -v

Proves:
- a new handoff dropped into orchestrator/inbox is planned in under 15 seconds by the
  running loop (real subprocesses: orch_loop.py -> orchestrator.py with a stub manager);
- the loop still ticks every --idle-interval seconds when the inbox is quiet;
- the heartbeat file is written and loop_status() reports alive for a fresh pid;
- the watchdog fallback does nothing while the loop heartbeat is fresh, and runs one tick
  itself (planning a waiting handoff) when the loop is dead;
- a second loop instance exits at once because the first holds orch-loop.lock;
- a handoff landing during a tick wakes the next tick at once (in-process fake tick);
- the ALLOW-LIVE-QUEUE marker is read on each tick, so creating it takes effect without a restart.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ORCH_DIR = ROOT / "orchestrator"
STUBS = Path(__file__).resolve().parent / "planner_stubs"
LOOP = ORCH_DIR / "orch_loop.py"
if str(ORCH_DIR) not in sys.path:
    sys.path.insert(0, str(ORCH_DIR))

import orch_loop  # noqa: E402

DECISION = {"reason": "one atomic single-file change", "atomic": True,
            "subagents": [{"piece": "do the thing", "done_means": "thing verified",
                           "kind": "coding", "phase": 1, "owns": ["thing.txt"]},
                          {"piece": "check the thing with real tests", "done_means": "Verdict line",
                           "kind": "review", "phase": 2, "needs": [1], "check": True,
                           "owns": ["qa/check/"]}]}


def manager_cmd():
    code = "import json; print(json.dumps(" + repr(DECISION) + "))"
    return json.dumps([sys.executable, "-c", code])


def handoff(wid="W-20261226-160000-a1b2c3", goal="loop e2e goal"):
    return {"id": wid, "to": "orchestrator", "goal": goal, "label": "loop-e2e", "kind": "coding"}


class LoopCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="orch-loop-"))
        self.root = self.tmp / "root"
        self.od = self.root / "orchestrator"
        for d in ("inbox", "plans", "processed"):
            (self.od / d).mkdir(parents=True)
        self.procs = []
        self.extra_pids = []

    def kill_pid(self, pid):
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
        else:
            try:
                os.kill(pid, 15)
            except OSError:
                pass

    def tearDown(self):
        for p in self.procs:
            try:
                p.kill()
                p.wait(timeout=5)
            except Exception:
                pass
        for pid in self.extra_pids:
            try:
                self.kill_pid(pid)
            except Exception:
                pass
        time.sleep(0.3)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def env(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(STUBS)
        return env

    def loop_cmd(self, *extra):
        return [sys.executable, str(LOOP), "--root", str(self.root),
                "--manager-cmd", manager_cmd(), "--manager-timeout", "30",
                "--watch-poll", "0.15", "--debounce", "0.1", *extra]

    def start_loop(self, *extra):
        p = subprocess.Popen(self.loop_cmd(*extra), stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, env=self.env())
        self.procs.append(p)
        return p

    def wait_heartbeat(self, timeout=10.0):
        hb = self.od / "orch-loop-heartbeat.json"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            info = orch_loop.read_json(hb, None)
            if isinstance(info, dict) and info.get("pid"):
                return info
            time.sleep(0.05)
        self.fail("loop heartbeat file never appeared")

    def wait_for(self, pred, timeout):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return True
            time.sleep(0.05)
        return False

    def drop_handoff(self, body):
        target = self.od / "inbox" / (body["id"] + ".json")
        tmp = target.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(body), encoding="utf-8")
        os.replace(tmp, target)
        return target

    def log_text(self):
        p = self.od / "orch-loop.log"
        return p.read_text(encoding="utf-8") if p.exists() else ""


class WatchTests(LoopCase):
    def test_inbox_signature_changes_on_new_and_modified_file(self):
        inbox = self.od / "inbox"
        sig0 = orch_loop.inbox_signature(inbox)
        f = inbox / "a.json"
        f.write_text("{}", encoding="utf-8")
        sig1 = orch_loop.inbox_signature(inbox)
        self.assertNotEqual(sig0, sig1)
        (inbox / "ignored.txt").write_text("x", encoding="utf-8")
        self.assertEqual(sig1, orch_loop.inbox_signature(inbox))
        f.write_text("{\"x\": 1}", encoding="utf-8")
        self.assertNotEqual(sig1, orch_loop.inbox_signature(inbox))

    def test_pid_alive(self):
        self.assertTrue(orch_loop.pid_alive(os.getpid()))
        self.assertFalse(orch_loop.pid_alive(999999))

    def test_tick_command_forwards_manager_timeout_without_manager_cmd(self):
        args = orch_loop.parse_args(["--root", ".", "--manager-timeout", "123"])
        cmd = orch_loop.tick_command(args, Path(".").resolve())
        self.assertIn("--manager-timeout", cmd)
        self.assertEqual(cmd[cmd.index("--manager-timeout") + 1], "123")
        self.assertNotIn("--manager-cmd", cmd)

    def test_tick_command_passes_live_queue_when_root_is_live(self):
        args = orch_loop.parse_args(["--root", str(self.root)])
        self.assertNotIn("--live-queue", orch_loop.tick_command(args, self.root))
        (self.root / "ALLOW-LIVE-QUEUE").write_text("live\n", encoding="utf-8")
        self.assertIn("--live-queue", orch_loop.tick_command(args, self.root))

    def test_idle_interval_clamped_to_5_10(self):
        self.assertEqual(orch_loop.parse_args(["--root", ".", "--idle-interval", "1"]).idle_interval, 5.0)
        self.assertEqual(orch_loop.parse_args(["--root", ".", "--idle-interval", "60"]).idle_interval, 10.0)
        self.assertEqual(orch_loop.parse_args(["--root", "."]).idle_interval, 8.0)


class WakeDuringTickTests(LoopCase):
    def test_handoff_during_tick_wakes_immediately_after_tick(self):
        """A handoff that lands while a tick runs must wake the next tick at once, not wait for idle."""
        calls = []
        inbox = self.od / "inbox"
        real = orch_loop.run_tick

        def fake(cmd, log, timeout, hb=None):
            calls.append(time.monotonic())
            if len(calls) == 1:
                (inbox / "W-during.json").write_text(json.dumps(handoff(wid="W-during")), encoding="utf-8")
            if hb is not None:
                hb.write("ticking")
            return 0

        def stop():
            return len(calls) >= 2 or (bool(calls) and time.monotonic() - calls[0] > 6)

        args = orch_loop.parse_args(["--root", str(self.root), "--idle-interval", "8",
                                     "--debounce", "0.05", "--watch-poll", "0.05", "--tick-timeout", "5"])
        orch_loop.run_tick = fake
        try:
            orch_loop.run_loop(self.root, args, lambda m: None, stop=stop)
        finally:
            orch_loop.run_tick = real
        self.assertGreaterEqual(len(calls), 2,
                                "a handoff landing during a tick must trigger a wake tick right after it")
        gap = calls[1] - calls[0]
        self.assertLess(gap, 3.0,
                        f"wake tick came {gap:.1f}s after the first tick; idle is 8 s, so it was not a wake")


class LiveQueueFlipTests(LoopCase):
    def test_live_queue_marker_is_read_on_each_tick_without_restart(self):
        """Creating ALLOW-LIVE-QUEUE while the loop runs shows up in the very next tick command."""
        seen = []
        real = orch_loop.run_tick

        def fake(cmd, log, timeout, hb=None):
            seen.append("--live-queue" in cmd)
            if len(seen) == 1:
                (self.root / "ALLOW-LIVE-QUEUE").write_text("1", encoding="utf-8")
            return 0

        def stop():
            return len(seen) >= 2

        args = orch_loop.parse_args(["--root", str(self.root), "--idle-interval", "8",
                                     "--debounce", "0.05", "--watch-poll", "0.05", "--tick-timeout", "5"])
        orch_loop.run_tick = fake
        try:
            orch_loop.run_loop(self.root, args, lambda m: None, stop=stop)
        finally:
            orch_loop.run_tick = real
        self.assertEqual(seen[:2], [False, True],
                         "tick 1 has no marker, tick 2 sees the new ALLOW-LIVE-QUEUE: %r" % seen)


class DebounceAndNoExtraWakeTests(LoopCase):
    def test_consumed_handoff_does_not_cause_a_second_empty_wake(self):
        """A handoff moved out of inbox by its tick must not trigger another wake tick."""
        calls = []
        inbox = self.od / "inbox"
        real = orch_loop.run_tick

        def fake(cmd, log, timeout, hb=None):
            calls.append(time.monotonic())
            for f in inbox.glob("*.json"):
                f.unlink()  # the tick consumed and removed the handoff
            return 0

        args = orch_loop.parse_args(["--root", str(self.root), "--idle-interval", "8",
                                     "--debounce", "0.05", "--watch-poll", "0.05", "--tick-timeout", "5"])
        orch_loop.run_tick = fake
        try:
            import threading
            stop_flag = {"stop": False}
            t = threading.Thread(target=orch_loop.run_loop,
                                 args=(self.root, args, lambda m: None),
                                 kwargs={"stop": lambda: stop_flag["stop"]}, daemon=True)
            t.start()
            time.sleep(0.4)  # startup tick consumed nothing
            (inbox / "W-one.json").write_text(json.dumps(handoff(wid="W-one")), encoding="utf-8")
            deadline = time.time() + 3
            while len(calls) < 2 and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(len(calls), 2, "wake tick after the single handoff")
            time.sleep(1.5)
            self.assertEqual(len(calls), 2, "no extra empty wake tick after the handoff was consumed")
            stop_flag["stop"] = True
            t.join(timeout=3)
        finally:
            orch_loop.run_tick = real

    def test_debounce_restarts_on_every_change(self):
        """Two quick rewrites of the same inbox file: the tick waits past the LAST change."""
        changes = []
        calls = []
        inbox = self.od / "inbox"
        real = orch_loop.run_tick

        def fake(cmd, log, timeout, hb=None):
            calls.append(time.monotonic())
            return 0

        args = orch_loop.parse_args(["--root", str(self.root), "--idle-interval", "8",
                                     "--debounce", "0.5", "--watch-poll", "0.05", "--tick-timeout", "5"])
        orch_loop.run_tick = fake
        stop_flag = {"stop": False}
        try:
            import threading
            t = threading.Thread(target=orch_loop.run_loop, args=(self.root, args, lambda m: None),
                                 kwargs={"stop": lambda: stop_flag["stop"]}, daemon=True)
            t.start()
            time.sleep(0.4)  # let the startup tick finish
            base = len(calls)
            f = inbox / "W-two.json"
            f.write_text(json.dumps(handoff(wid="W-two")), encoding="utf-8")
            changes.append(time.monotonic())
            time.sleep(0.25)  # less than the 0.5 s debounce
            f.write_text(json.dumps(handoff(wid="W-two", goal="rewritten")), encoding="utf-8")
            changes.append(time.monotonic())
            deadline = time.time() + 3
            while len(calls) <= base and time.time() < deadline:
                time.sleep(0.02)
            self.assertGreater(len(calls), base, "a wake tick eventually runs")
            self.assertGreaterEqual(calls[base] - changes[-1], 0.4,
                                    "tick ran %.2fs after the last change; the 0.5 s debounce restarted"
                                    % (calls[base] - changes[-1]))
            stop_flag["stop"] = True
            t.join(timeout=3)
        finally:
            orch_loop.run_tick = real


class EndToEndTests(LoopCase):
    def test_new_handoff_planned_within_15s(self):
        self.start_loop("--idle-interval", "10")
        hb = self.wait_heartbeat()
        self.assertEqual(hb["pid"], self.procs[0].pid)
        # wait for the startup tick to finish so the next tick is the inbox wake, not startup
        self.assertTrue(self.wait_for(lambda: (orch_loop.read_json(self.od / "orch-loop-heartbeat.json", {}) or {}).get("ticks", 0) >= 1, 10.0))
        body = handoff()
        t0 = time.monotonic()
        self.drop_handoff(body)
        plan_file = self.od / "plans" / (body["id"] + ".json")
        ok = self.wait_for(lambda: plan_file.exists() and (self.od / "processed" / (body["id"] + ".json")).exists(), 15.0)
        elapsed = time.monotonic() - t0
        self.assertTrue(ok, f"handoff not planned within 15s; log:\n{self.log_text()}")
        self.assertLess(elapsed, 15.0)
        # well inside the old 60 s scheduled-task wait
        self.assertLess(elapsed, 10.0)
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        self.assertEqual(plan["count"], 2)
        stem = plan["briefs"][0]["stem"]
        brief = self.root / "test-queue" / (stem + ".md")
        self.assertTrue(brief.exists())
        self.assertIn("FILES YOU OWN: thing.txt", brief.read_text(encoding="utf-8"))
        # The wake tick line is logged after the tick finishes, so allow the full 15 s budget
        # instead of 3 s: on a busy host one tick can take several seconds.
        self.assertTrue(self.wait_for(lambda: "LOOP wake tick" in self.log_text(), 15.0), self.log_text())
        hb2 = orch_loop.read_json(self.od / "orch-loop-heartbeat.json")
        self.assertGreaterEqual(hb2["ticks"], 1)
        self.assertEqual(hb2["last_tick_rc"], 0)
        print(f"\n[proof] new handoff planned in {elapsed:.2f}s")

    def test_idle_tick_runs_without_any_handoff(self):
        self.start_loop("--idle-interval", "5")
        self.wait_heartbeat()
        got = self.wait_for(lambda: "LOOP idle tick" in self.log_text(), 20.0)
        self.assertTrue(got, f"no idle tick without a handoff; log:\n{self.log_text()}")
        timing = json.loads((self.od / "tick-timing.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(timing["ticks"], 2)

    def test_second_loop_exits_while_first_holds_lock(self):
        first = self.start_loop("--idle-interval", "10")
        self.wait_heartbeat()
        t0 = time.monotonic()
        second = subprocess.run(self.loop_cmd("--idle-interval", "10"), capture_output=True,
                                text=True, timeout=10, env=self.env())
        self.assertEqual(second.returncode, 0, second.stderr[-500:])
        self.assertLess(time.monotonic() - t0, 5.0)
        self.assertIn("another loop holds orch-loop.lock", self.log_text())
        self.assertIsNone(first.poll())


class WatchdogTests(LoopCase):
    def run_watchdog(self, *extra):
        return subprocess.run(self.loop_cmd("--watchdog", *extra), capture_output=True,
                              text=True, timeout=60, env=self.env())

    def test_watchdog_noop_while_loop_heartbeat_fresh_and_pid_alive(self):
        orch_loop.atomic_write(self.od / "orch-loop-heartbeat.json", json.dumps(
            {"pid": os.getpid(), "updated": time.time(), "state": "watching", "idle_interval_s": 8}))
        r = self.run_watchdog("--no-respawn")
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("loop alive", self.log_text())
        self.assertFalse((self.od / "tick-timing.json").exists())

    def test_watchdog_ticks_and_plans_when_loop_is_dead(self):
        orch_loop.atomic_write(self.od / "orch-loop-heartbeat.json", json.dumps(
            {"pid": 999999, "updated": time.time() - 120, "state": "ticking", "idle_interval_s": 8}))
        body = handoff("W-20261226-160001-b2c3d4", "watchdog fallback goal")
        self.drop_handoff(body)
        r = self.run_watchdog("--no-respawn")
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("loop not running", self.log_text())
        self.assertTrue((self.od / "plans" / (body["id"] + ".json")).exists())
        self.assertTrue((self.od / "processed" / (body["id"] + ".json")).exists())

    def test_watchdog_respawns_loop_when_dead(self):
        r = self.run_watchdog()
        self.assertEqual(r.returncode, 0, r.stderr[-500:])
        self.assertIn("spawned fresh loop", self.log_text())

        def fresh_loop_pid():
            hb = orch_loop.read_json(self.od / "orch-loop-heartbeat.json", None)
            if isinstance(hb, dict) and hb.get("pid") and orch_loop.pid_alive(hb["pid"]):
                age = time.time() - float(hb.get("updated", 0))
                if age < 5:
                    return hb["pid"]
            return None

        pid = None
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and pid is None:
            pid = fresh_loop_pid()
            time.sleep(0.05)
        self.assertTrue(pid, f"respawned loop never wrote a fresh heartbeat; log:\n{self.log_text()}")
        self.extra_pids.append(pid)


if __name__ == "__main__":
    unittest.main(verbosity=2)
