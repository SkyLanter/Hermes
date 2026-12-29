#!/usr/bin/env python3
"""92% real-RAM gate (dispatcher.py) and non-elevated gateway spawn (gateway_spawn.py).

Run from the repo root:
    python device-router/tests/test_ram_gate_and_gateway_spawn.py

No real process is spawned and no worker is contacted.
"""
import copy
import importlib.util
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROUTER = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory(prefix="ramgate_")


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# The dispatcher creates its folders on import: point them at a temp folder, then restore the env.
with mock.patch.dict(os.environ, {"DEVICE_ROUTER_" + k: str(Path(TMP.name) / k.lower())
                                  for k in ("BASE", "SHARED", "JOBS_LOCAL", "HERMES_HOME")}):
    disp = load_mod("ramgate_dispatcher", ROUTER / "dispatcher.py")
gs = load_mod("ramgate_gateway_spawn", ROUTER / "gateway_spawn.py")

WORKERS = ("nuc2", "nuc3")


def make_cfg(extra=None):
    c = copy.deepcopy(disp.DEFAULT_CFG)
    c["devices"] = {n: dict({"ssh": "simworker", "max_jobs": None, "ram_total_gb": 16.0}, **(extra or {})) for n in WORKERS}
    c["slack"] = dict(c["slack"], enabled=False)
    c["review"] = dict(c["review"], enabled=False)
    c["dispatch_wait_s"] = 0
    c["dispatch_wait_max_s"] = 0
    return c


def mkreport(**fields):
    return dict({"at": time.time() + 5, "worker_alive": True, "jobs": {}, "pending": []}, **fields)


def mkdispatcher():
    d = disp.D.__new__(disp.D)
    d.jobs, d.last_launch, d.reports, d.down_since, d.last_status_post = {}, {}, {}, {}, 0
    return d


class DispatchGate(unittest.TestCase):
    def setUp(self):
        self.ram = {}
        self.launched = []  # (worker, real reading the launch was decided on)
        self.cfg = make_cfg()
        self.d = mkdispatcher()

        def push(name, dev, key, src):
            self.launched.append((name, self.ram[name]))
            self.ram[name] = round(self.ram[name] + 0.9, 2)  # the piece really uses memory
            return True

        def report(name, dev):
            return mkreport(ram=self.ram[name], ram_total_gb=16.0, at=time.time() + 1)

        for attr, value in (("push_brief", push), ("report", report), ("slack", lambda *a, **k: None),
                            ("notify_thread", lambda *a, **k: None), ("cfg", lambda: copy.deepcopy(self.cfg))):
            p = mock.patch.object(disp, attr, value)
            p.start()
            self.addCleanup(p.stop)

    def queue(self, n):
        for i in range(n):
            jid = "%s-%d-%d" % (self.id().rsplit(".", 1)[-1], len(self.d.jobs), i)
            self.d.jobs[jid] = {"id": jid, "title": jid, "difficulty": "hard", "review": False, "notify": False,
                                "state": "queued", "attempt": 0, "counted_attempts": 0, "retries": 0,
                                "review_loops": 0, "queued_at": time.time(), "history": [], "attempts": []}

    def dispatch(self, **ram):
        self.ram.update(ram)
        self.d.refresh_reports(self.cfg)
        del self.launched[:]
        self.d.dispatch_ready(self.cfg)
        return sorted(self.launched)

    def test_both_workers_fill_to_the_gate_on_real_readings(self):
        self.cfg = make_cfg({"job_ram_gb": 0.1})  # each push uses 0.144 GB, above the 0.1 GB job size
        self.queue(40)
        got = self.dispatch(nuc2=75.0, nuc3=78.0)
        by = {}
        for name, reading in got:
            by.setdefault(name, []).append(reading)
        self.assertEqual(set(by), {"nuc2", "nuc3"})
        for name in WORKERS:
            self.assertTrue(all(r < 92.0 for r in by[name]), by[name])
            self.assertGreater(max(by[name]), 89.5, "must fill close to the 92%% gate: %r" % (by[name],))
            self.assertLessEqual(self.ram[name], 92.1)  # one admitted job may push the reading just over 92
            self.assertGreater(self.ram[name], 89.5)

    def test_nothing_launches_at_or_above_92_and_resumes_below(self):
        self.queue(2)
        self.assertEqual(self.dispatch(nuc2=92.0, nuc3=92.0), [])
        self.assertEqual(self.dispatch(nuc2=97.5, nuc3=92.1), [])
        got = self.dispatch(nuc2=85.0, nuc3=85.0)
        self.assertEqual(len(got), 2)
        self.assertEqual({n for n, _ in got}, {"nuc2", "nuc3"})
        self.assertTrue(all(r < 92.0 for _, r in got), got)

    def test_estimate_only_or_missing_ram_never_launches_or_crashes(self):
        self.queue(2)
        for rep in (mkreport(ram_estimate=10, ram_estimated=10, ram_total_gb=128),
                    mkreport(), mkreport(ram=None), mkreport(ram="50")):
            self.d.reports = {n: dict(rep) for n in WORKERS}
            for name in WORKERS:
                ok, why = self.d.can_take(self.cfg, name)
                self.assertIs(ok, False)
                self.assertIn("RAM", why)
            self.assertEqual(self.d.dispatch_ready(self.cfg), 0)
        self.assertEqual(self.launched, [])
        # An explicit free-bytes field IS a usable reading (ram may be absent); estimate fields alone are not.
        rep = mkreport(mem_free_gb=8.0, ram_total_gb=16.0)  # 50% used from the free bytes alone
        self.d.reports = {n: dict(rep) for n in WORKERS}
        self.assertEqual(self.d.can_take(self.cfg, "nuc2"), (True, "ok"))

    def test_gate_boundary_and_invalid_readings_on_both_workers(self):
        for name in WORKERS:
            self.d.reports[name] = mkreport(ram=85.0)
            self.assertEqual(self.d.can_take(self.cfg, name), (True, "ok"))
            self.d.reports[name] = mkreport(ram=91.9)
            ok, why = self.d.can_take(self.cfg, name)
            self.assertFalse(ok)
            self.assertIn("admission full", why)
            self.d.reports[name] = mkreport(ram=92.0)
            self.assertEqual(self.d.can_take(self.cfg, name), (False, "RAM 92.0% >= 92.0%"))
            self.d.reports[name] = mkreport(ram=None)
            self.assertEqual(self.d.can_take(self.cfg, name), (False, "no usable RAM reading"))
            for v in (float("nan"), float("inf"), True, False, -0.1, 100.1, "50"):
                self.d.reports[name] = mkreport(ram=v)
                self.assertEqual(self.d.can_take(self.cfg, name), (False, "no usable RAM reading"), repr(v))

    def test_full_tick_survives_a_report_without_ram(self):
        self.queue(1)
        with mock.patch.object(disp, "report", lambda name, dev: mkreport(ram_estimate=10)):
            self.d.tick()
        self.assertEqual(self.launched, [])

    def test_reserve_config_and_estimate_fields_never_block_a_real_reading(self):
        # Config reserve_gb may raise the 1.2 GB floor; estimate fields never help.
        self.cfg = make_cfg({"reserve_gb": 64})
        for name in WORKERS:
            self.d.reports[name] = mkreport(ram=50, ram_estimate=99, ram_gate_pct=80)
            ok, why = self.d.can_take(self.cfg, name)
            self.assertFalse(ok)
            self.assertIn("admission full", why)
        self.cfg = make_cfg()
        self.d.reports["nuc2"] = mkreport(ram=50, mem_free_gb=8.0, ram_total_gb=16.0)
        self.assertEqual(self.d.can_take(self.cfg, "nuc2"), (True, "ok"))
        # Explicit free bytes are trusted over the percent; 0 GB free leaves no room.
        self.d.reports["nuc2"] = mkreport(ram=50, mem_free_gb=0.0)
        ok, why = self.d.can_take(self.cfg, "nuc2")
        self.assertFalse(ok)
        self.assertIn("admission full", why)
        # Estimate fields alone never make a missing RAM reading usable.
        self.d.reports["nuc2"] = mkreport(ram_estimate=10, ram_reserve_gb=64)
        self.assertEqual(self.d.can_take(self.cfg, "nuc2"), (False, "no usable RAM reading"))


class MeasuredRam(unittest.TestCase):
    def test_accepts_real_numbers(self):
        for v in (91.9, 0, 100):
            got = disp.measured_ram_pct({"ram": v})
            self.assertIsInstance(got, float)
            self.assertEqual(got, v)

    def test_rejects_everything_else(self):
        for v in (None, True, False, float("nan"), float("inf"), float("-inf"), "50", -0.1, 100.1, 10 ** 400):
            self.assertIsNone(disp.measured_ram_pct({"ram": v}), repr(v)[:20])
        self.assertIsNone(disp.measured_ram_pct({"ram_estimate": 10}))
        self.assertIsNone(disp.measured_ram_pct(None))


class FakePopen:
    """Records each call; raises the queued errors first, then returns a fake process."""

    def __init__(self, *errors):
        self.errors = list(errors)
        self.calls = []

    def __call__(self, argv, **kw):
        self.calls.append(kw)
        if self.errors:
            raise self.errors.pop(0)
        return mock.Mock(pid=1000 + len(self.calls))


def permission_error(winerror):
    exc = PermissionError("denied")
    exc.winerror = winerror  # set by hand so this also works off Windows
    return exc


class GatewaySpawn(unittest.TestCase):
    ARGV = ["hermes", "gateway", "run"]

    def test_windows_first_try_breaks_away(self):
        popen = FakePopen()
        got = gs.spawn_gateway(self.ARGV, popen=popen, platform="win32")
        self.assertEqual(got, {"pid": 1001, "mode": "breakaway", "breakaway": True, "error": None, "argv": self.ARGV})
        self.assertEqual(popen.calls[0]["creationflags"], 0x08000000 | 0x00000200 | 0x01000000)
        self.assertEqual(popen.calls[0]["stdin"], subprocess.DEVNULL)

    def test_windows_access_denied_retries_without_breakaway(self):
        popen = FakePopen(permission_error(5))
        got = gs.spawn_gateway(self.ARGV, popen=popen, platform="win32")
        self.assertEqual(got, {"pid": 1002, "mode": "no_breakaway", "breakaway": False,
                               "error": "windows_breakaway_unavailable", "argv": self.ARGV})
        self.assertEqual(len(popen.calls), 2)
        self.assertEqual(popen.calls[1]["creationflags"], 0x08000000 | 0x00000200)
        self.assertEqual(popen.calls[1]["stdin"], subprocess.DEVNULL)

    def test_windows_other_errors_propagate_without_retry(self):
        for exc in (permission_error(2), FileNotFoundError("no hermes")):
            popen = FakePopen(exc)
            with self.assertRaises(type(exc)):
                gs.spawn_gateway(self.ARGV, popen=popen, platform="win32")
            self.assertEqual(len(popen.calls), 1)

    def test_posix_uses_a_new_session(self):
        popen = FakePopen()
        got = gs.spawn_gateway(self.ARGV, popen=popen, platform="linux")
        self.assertEqual(got["mode"], "posix_detached")
        self.assertTrue(popen.calls[0]["start_new_session"])
        self.assertNotIn("creationflags", popen.calls[0])
        self.assertEqual(popen.calls[0]["stdin"], subprocess.DEVNULL)

    def test_gateway_start_argv(self):
        self.assertEqual(gs.gateway_start_argv("hermes"), self.ARGV)
        self.assertEqual(gs.gateway_start_argv("hermes", "default"), self.ARGV)
        self.assertEqual(gs.gateway_start_argv("hermes", "qa"), ["hermes", "-p", "qa", "gateway", "run"])


class GateHelpers(unittest.TestCase):
    def test_boundary(self):
        self.assertTrue(gs.ram_gate_room(91.9))
        for v in (92.0, 92.1, None, float("nan"), True, "50", -1):
            self.assertFalse(gs.ram_gate_room(v), repr(v))

    def test_workers_with_room(self):
        self.assertEqual(gs.workers_with_room({"nuc3": 91.9, "nuc2": 10, "x": 92.0, "y": None}), ["nuc2", "nuc3"])


if __name__ == "__main__":
    unittest.main()
