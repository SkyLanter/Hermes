"""Worker report must carry free and total RAM so the dispatcher's 1.2 GB free-RAM reserve
(device-router/dispatcher.py RAM_RESERVE_GB) can be evaluated on every worker.
Before the fix report() returned only "ram" (percent), so the reserve silently degraded to the
92% gate alone."""
import importlib.util
import tempfile
import unittest
from pathlib import Path

WORKER = Path(__file__).resolve().parents[1] / "worker.py"


def load_worker():
    spec = importlib.util.spec_from_file_location("dr_worker_ram_test", WORKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class WorkerReportRamFields(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.w = load_worker()

    def test_ram_fields_has_free_and_total_gb(self):
        f = self.w.ram_fields()
        self.assertIn("mem_free_gb", f)
        self.assertIn("ram_total_gb", f)
        self.assertGreater(f["ram_total_gb"], 0)
        self.assertGreaterEqual(f["mem_free_gb"], 0)
        self.assertLessEqual(f["mem_free_gb"], f["ram_total_gb"])

    def test_ram_fields_match_ram_pct(self):
        f = self.w.ram_fields()
        pct = self.w.ram_pct()
        derived = 100.0 * (1 - f["mem_free_gb"] / f["ram_total_gb"])
        self.assertLessEqual(abs(derived - pct), 2.0)

    def test_report_includes_ram_fields(self):
        w = self.w
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            (t / "state").mkdir()
            (t / "inbox").mkdir()
            old = (w.STATE, w.INBOX, w.CFG, w.JOBS)
            w.STATE, w.INBOX, w.CFG, w.JOBS = t / "state", t / "inbox", t / "worker.json", t / "jobs"
            try:
                rep = w.report()
            finally:
                w.STATE, w.INBOX, w.CFG, w.JOBS = old
        self.assertIn("mem_free_gb", rep)
        self.assertIn("ram_total_gb", rep)
        self.assertGreater(rep["ram_total_gb"], 0)
        self.assertLessEqual(rep["mem_free_gb"], rep["ram_total_gb"])


if __name__ == "__main__":
    unittest.main()
