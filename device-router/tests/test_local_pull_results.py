#!/usr/bin/env python3
"""pull_results honours DEVICE_ROUTER_JOBS_LOCAL for a local device.

Run from the repo root:
    python device-router/tests/test_local_pull_results.py
"""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
DISPATCHER = ROOT / "device-router" / "dispatcher.py"


def load_dispatcher(tmp):
    os.environ["DEVICE_ROUTER_BASE"] = str(tmp / "base")
    os.environ["DEVICE_ROUTER_SHARED"] = str(tmp / "shared")
    os.environ["DEVICE_ROUTER_JOBS_LOCAL"] = str(tmp / "jobs-local")
    spec = importlib.util.spec_from_file_location("disp_local_pull", DISPATCHER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestLocalPullResults(unittest.TestCase):
    def test_local_pull_reads_configured_jobs_local(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            disp = load_dispatcher(tmp)
            src = tmp / "jobs-local" / "job-1"
            src.mkdir(parents=True)
            (src / "result.md").write_text("done\n", encoding="utf-8")
            (src / "output.txt").write_text("out\n", encoding="utf-8")
            dest = tmp / "pulled"
            disp.pull_results("nuc", {"local": True}, "job-1", dest)
            self.assertEqual((dest / "result.md").read_text(encoding="utf-8"), "done\n",
                             "local pull must read DEVICE_ROUTER_JOBS_LOCAL, not a hardcoded path")
            self.assertEqual((dest / "output.txt").read_text(encoding="utf-8"), "out\n")

    def test_local_pull_missing_file_is_skipped(self):
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td)
            disp = load_dispatcher(tmp)
            (tmp / "jobs-local" / "job-2").mkdir(parents=True)
            dest = tmp / "pulled2"
            disp.pull_results("nuc", {"local": True}, "job-2", dest)
            self.assertFalse((dest / "result.md").exists())


if __name__ == "__main__":
    unittest.main()
