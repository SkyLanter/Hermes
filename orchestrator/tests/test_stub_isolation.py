"""Regression test: stub review_gate/review_runner modules installed by sibling test
modules must not leak into sys.modules and break later tests (test_pr_review_loop's
LiveAdapter needs the real review_runner.command)."""
import importlib
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORCH = HERE.parent
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))


class StubIsolationTests(unittest.TestCase):
    def test_reviewer_stubs_do_not_leak_into_sys_modules(self):
        for name in ("test_orchestrator_rules_dec26", "test_parallel_dispatch", "test_swarm_split"):
            importlib.import_module(name)
        for mod_name in ("review_gate", "review_runner"):
            mod = sys.modules.get(mod_name)
            if mod is not None:
                self.assertIsNotNone(
                    getattr(mod, "__file__", None),
                    f"{mod_name} stub leaked into sys.modules and would break later tests",
                )

    def test_real_review_runner_has_command(self):
        import review_runner
        self.assertTrue(hasattr(review_runner, "command"))
