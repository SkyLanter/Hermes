#!/usr/bin/env python3
"""Boundary tests for the real-RAM worker gate (device-router/ram_gate.py + dispatcher.py).

Run from the repo root:
    python device-router/tests/test_ram_gate.py
Or with discover:
    python -m unittest discover -s device-router/tests -p "test_*.py"

Covers the 92% of REAL RAM gate with the 1.2 GB free-RAM reserve for both workers (nuc2, nuc3):
exact boundary values, derived free RAM from total RAM, exact byte counts, the real OS memory
reader on this host, and D.can_take using the gate.
"""
import copy
import importlib.util
import math
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]


def load_mod(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


rg = load_mod("ram_gate_under_test", REPO / "device-router" / "ram_gate.py")
disp = load_mod("dispatcher_under_test", REPO / "device-router" / "dispatcher.py")


class TestGateConstants(unittest.TestCase):
    def test_constants(self):
        self.assertEqual(rg.RAM_GATE_MAX, 92.0)
        self.assertEqual(rg.RAM_RESERVE_GB, 1.2)
        self.assertEqual(rg.BOUNDARY_EPS, 1e-9)

    def test_both_workers_default_92(self):
        for n in ("nuc2", "nuc3"):
            self.assertEqual(disp.DEFAULT_CFG["devices"][n]["ram_gate_pct"], 92)
        self.assertEqual(disp.RAM_GATE_MAX, 92.0)
        self.assertEqual(disp.RAM_RESERVE_GB, 1.2)
        self.assertFalse(hasattr(disp, "RAM_RESERVE_MB"))

    def test_old_76_is_gone(self):
        for path in (REPO / "device-router" / "ram_gate.py", REPO / "device-router" / "dispatcher.py"):
            src = path.read_text(encoding="utf-8")
            self.assertNotIn("76.0", src)
            self.assertNotIn("ram_gate_pct = 76", src)
            self.assertNotIn("gate = 76", src)


class TestPercentBoundary(unittest.TestCase):
    def test_at_and_above_92_blocks(self):
        for ram in (92.0, 92.000001, 92.01, 99.9, 100.0):
            ok, why = rg.gate_decision(ram, mem_free_gb=8.0)
            self.assertFalse(ok, "ram %s must block" % ram)
            self.assertIn("92", why)

    def test_below_92_allows_when_free(self):
        for ram in (0.0, 50.0, 91.9, 91.99, 91.999999):
            ok, why = rg.gate_decision(ram, mem_free_gb=8.0)
            self.assertTrue(ok, "ram %s with 8 GB free must allow: %s" % (ram, why))

    def test_invalid_readings_block(self):
        for bad in (None, "x", float("nan"), float("inf"), -1, -0.5, True):
            ok, why = rg.gate_decision(bad, mem_free_gb=8.0)
            self.assertFalse(ok, "invalid ram %r must block" % (bad,))
            self.assertIn("invalid RAM", why)


class TestReserveBoundary(unittest.TestCase):
    def test_below_1_2_gb_blocks(self):
        for free in (0.0, 0.5, 1.19, 1.199, 1.1999999):
            ok, why = rg.gate_decision(50.0, mem_free_gb=free)
            self.assertFalse(ok, "free %s GB must block under 1.2 reserve" % free)
            self.assertIn("reserve", why)

    def test_at_and_above_1_2_gb_allows(self):
        for free in (1.2, 1.2000001, 1.2001, 2.0, 8.0):
            ok, why = rg.gate_decision(50.0, mem_free_gb=free)
            self.assertTrue(ok, "free %s GB must allow: %s" % (free, why))

    def test_negative_free_blocks(self):
        for free in (-1.0, -0.01):
            ok, why = rg.gate_decision(50.0, mem_free_gb=free)
            self.assertFalse(ok, "negative free %s must block" % free)
            self.assertIn("reserve", why)

    def test_missing_free_without_total_uses_percent_only(self):
        ok, _ = rg.gate_decision(50.0, mem_free_gb=None, ram_total_gb=None)
        self.assertTrue(ok)
        ok, why = rg.gate_decision(92.0, mem_free_gb=None, ram_total_gb=None)
        self.assertFalse(ok)
        self.assertIn("92", why)


class TestFallbackMath(unittest.TestCase):
    def test_derived_free_from_total_gb_boundaries(self):
        # 10 GB total: 88.0% used leaves exactly 1.2 GB -> allowed; 88.1% leaves 1.19 -> blocked.
        ok, why = rg.gate_decision(88.0, ram_total_gb=10.0)
        self.assertTrue(ok, why)
        ok, why = rg.gate_decision(88.1, ram_total_gb=10.0)
        self.assertFalse(ok)
        self.assertIn("reserve", why)
        ok, _ = rg.gate_decision(87.9, ram_total_gb=10.0)
        self.assertTrue(ok)

    def test_percent_still_wins_when_total_given(self):
        ok, why = rg.gate_decision(92.0, ram_total_gb=15.0)
        self.assertFalse(ok)
        self.assertIn("92", why)
        ok, why = rg.gate_decision(91.9, ram_total_gb=15.0)  # free = 1.215 GB
        self.assertTrue(ok, why)

    def test_both_constraints_together(self):
        self.assertFalse(rg.gate_decision(91.9, mem_free_gb=1.19)[0])
        self.assertFalse(rg.gate_decision(92.0, mem_free_gb=5.0)[0])
        self.assertTrue(rg.gate_decision(91.0, mem_free_gb=1.5)[0])

    def test_explicit_free_beats_derived(self):
        # ram_total_gb alone would leave 1.215 GB (ok), but the real reading says 1.0 GB -> block.
        ok, why = rg.gate_decision(91.9, mem_free_gb=1.0, ram_total_gb=15.0)
        self.assertFalse(ok)
        self.assertIn("reserve", why)


class TestReportFields(unittest.TestCase):
    def test_report_memory_sources(self):
        ram, free, total = rg.report_memory({"ram": 50.0, "mem_free_gb": 2.5, "ram_total_gb": 32.0})
        self.assertEqual((ram, free, total), (50.0, 2.5, 32.0))
        ram, free, total = rg.report_memory({"ram": 50.0, "mem_free_bytes": int(1.5 * rg.GIB),
                                             "ram_total_bytes": 16 * rg.GIB})
        self.assertAlmostEqual(ram, 50.0)
        self.assertAlmostEqual(free, 1.5)
        self.assertAlmostEqual(total, 16.0)
        ram, free, total = rg.report_memory({"ram": 88.0, "ram_total_gb": 10.0})
        self.assertAlmostEqual(free, 1.2)
        self.assertEqual(rg.report_memory(None), (None, None, None))

    def test_gate_from_report_bytes_boundary(self):
        # 1.2 GiB in bytes allows; one byte under blocks.
        at = int(1.2 * rg.GIB)
        self.assertTrue(rg.gate_from_report({"ram": 50.0, "mem_free_bytes": at})[0])
        self.assertFalse(rg.gate_from_report({"ram": 50.0, "mem_free_bytes": at - 1})[0])
        self.assertFalse(rg.gate_from_report(None)[0])
        self.assertEqual(rg.gate_from_report(None)[1], "offline")


class TestRealMemory(unittest.TestCase):
    def test_real_os_reading_is_sane(self):
        mem = rg.read_real_memory()
        self.assertIsNotNone(mem, "read_real_memory() must read the OS on this host")
        self.assertGreater(mem["ram_total_bytes"], 0)
        self.assertGreater(mem["mem_free_bytes"], 0)
        self.assertLessEqual(mem["mem_free_bytes"], mem["ram_total_bytes"])
        self.assertGreaterEqual(mem["ram"], 0.0)
        self.assertLessEqual(mem["ram"], 100.0)
        computed = 100.0 * (1.0 - mem["mem_free_bytes"] / mem["ram_total_bytes"])
        self.assertLessEqual(abs(mem["ram"] - computed), 0.02)
        self.assertEqual(mem["ram_total_gb"], round(mem["ram_total_bytes"] / rg.GIB, 3))
        self.assertEqual(mem["mem_free_gb"], round(mem["mem_free_bytes"] / rg.GIB, 3))

    def test_worker_report_fields(self):
        f = rg.worker_report_fields()
        self.assertIsNotNone(f)
        for k in ("ram", "ram_total_gb", "mem_free_gb", "ram_total_bytes", "mem_free_bytes"):
            self.assertIn(k, f)
        self.assertTrue(0.0 <= f["ram"] <= 100.0)
        self.assertEqual(rg.gate_from_report(f)[0],
                         rg.gate_decision(f["ram"], f["mem_free_gb"], f["ram_total_gb"])[0],
                         "report fields and the gate math agree on the same reading")


class TestDispatcherIntegration(unittest.TestCase):
    def make_d(self):
        d = disp.D.__new__(disp.D)
        d.jobs = {}
        d.last_launch = {}
        d.reports = {}
        d.down_since = {}
        d.last_status_post = 0
        return d

    def rep(self, **kw):
        r = {"at": time.time() + 5, "worker_alive": True, "jobs": {}, "pending": []}
        r.update(kw)
        return r

    def test_both_workers_boundaries(self):
        d = self.make_d()
        cfg = copy.deepcopy(disp.DEFAULT_CFG)
        cases = [
            ({"ram": 91.999, "mem_free_gb": 1.2}, True, None),
            ({"ram": 92.0, "mem_free_gb": 5.0}, False, "92"),
            ({"ram": 88.0, "mem_free_gb": 1.199}, False, "reserve"),
            ({"ram": 88.0, "mem_free_gb": 1.2}, True, None),
            ({"ram": 88.0, "ram_total_gb": 10.0}, True, None),
            ({"ram": 88.1, "ram_total_gb": 10.0}, False, "reserve"),
        ]
        for worker in ("nuc2", "nuc3"):
            for fields, expect, needle in cases:
                d.reports = {worker: self.rep(**fields)}
                ok, why = d.can_take(cfg, worker)
                self.assertEqual(bool(ok), expect, "%s %r -> %r" % (worker, fields, why))
                if needle:
                    self.assertIn(needle, why)

    def test_old_low_config_gate_is_ignored(self):
        d = self.make_d()
        cfg = copy.deepcopy(disp.DEFAULT_CFG)
        cfg["devices"]["nuc2"]["ram_gate_pct"] = 76
        # An old 76 pct config gate never lowers the real 92 pct gate: 80 pct with room is allowed,
        # and 92.0 pct still blocks.
        d.reports = {"nuc2": self.rep(ram=80.0, mem_free_gb=8.0)}
        ok, why = d.can_take(cfg, "nuc2")
        self.assertTrue(ok, "80 pct is under the 92 pct gate, old 76 config ignored: %s" % why)
        d.reports = {"nuc2": self.rep(ram=92.0, mem_free_gb=8.0)}
        self.assertFalse(d.can_take(cfg, "nuc2")[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)
