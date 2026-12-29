"""Bounded-fail tests for refusal-router: all-limited passes stop with a clear error.

Run: python -m unittest discover -s plugins/refusal-router -p "test_bounded_fail.py" -v
"""
import importlib.util
import os
import pathlib
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))


def load_router():
    spec = importlib.util.spec_from_file_location("rr_bounded", os.path.join(HERE, "__init__.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    tmp = pathlib.Path(tempfile.mkdtemp())
    m.LOG_FILE = tmp / "refusal-router.log"
    m.ROUTE_NOTES_FILE = tmp / "route-notes.json"
    m.LIMIT_FILE = tmp / "limit-state.json"
    m.LIMIT_ALERTS_FILE = tmp / "limit-alerts.json"
    m._notify_dispatch = lambda s: None
    return m


class BoundedFailTests(unittest.TestCase):
    def setUp(self):
        self.m = load_router()
        os.environ["RR_TEST_KEY"] = "dummy"
        self.naps = []
        self.m._nap = lambda s: (self.naps.append(s) or True)
        self.attempts = []
        self.m._attempt = lambda *a, **k: (
            self.attempts.append(1) or {"kind": "limit", "resp": None, "reason": "429 weekly", "dt": 0.1, "model": "pm"}
        )
        self.cfg = dict(self.m.DEFAULTS)
        self.cfg.update(
            providers={"p": {"base_url": "https://primary.example/v1", "model": "pm", "api_key_env": "RR_TEST_KEY", "timeout_s": 2}},
            primary="p",
            enabled=True,
            all_limited_wait_s=5,
            all_limited_max_passes=3,
        )
        self.m._settings = lambda: self.cfg

    def call(self):
        return self.m.llm_execution_middleware(
            request={"messages": [{"role": "user", "content": "hi"}], "model": "fb"},
            next_call=lambda req=None: "native",
            model=self.cfg["fallback"]["model"],
            base_url="https://api.openuncensored.com/v1",
            api_mode="chat_completions",
            session_id="s1",
            turn_id="t1",
        )

    def test_default_max_passes_is_three(self):
        self.assertEqual(self.m.DEFAULTS["all_limited_max_passes"], 3)

    def test_all_limited_fails_fast_with_clear_error(self):
        with self.assertRaises(RuntimeError) as ctx:
            self.call()
        msg = str(ctx.exception)
        self.assertIn("refusal-router", msg)
        self.assertIn("3 passes", msg)
        self.assertIn("p", msg)
        self.assertEqual(len(self.attempts), 3)
        self.assertEqual(len(self.naps), 2)
        self.assertTrue(all(n == 5 for n in self.naps))
        log = open(self.m.LOG_FILE, encoding="utf-8").read()
        self.assertIn("FAIL-FAST after 3 all-limited passes", log)

    def test_max_passes_one_never_waits(self):
        self.cfg["all_limited_max_passes"] = 1
        with self.assertRaises(RuntimeError):
            self.call()
        self.assertEqual(len(self.attempts), 1)
        self.assertEqual(len(self.naps), 0)

    def test_zero_means_unlimited_and_interrupt_hands_to_next_call(self):
        self.cfg["all_limited_max_passes"] = 0
        self.m._nap = lambda s: False
        out = self.call()
        self.assertEqual(out, "native")
        self.assertEqual(len(self.attempts), 1)

    def test_router_yaml_is_bounded(self):
        import re
        text = open(os.path.join(HERE, "router.yaml"), encoding="utf-8").read()
        wait = re.search(r"^all_limited_wait_s:\s*(\d+)", text, re.M)
        passes = re.search(r"^all_limited_max_passes:\s*(\d+)", text, re.M)
        self.assertIsNotNone(wait)
        self.assertIsNotNone(passes)
        self.assertLessEqual(int(wait.group(1)), 10)
        self.assertGreaterEqual(int(passes.group(1)), 1)
        self.assertLessEqual(int(wait.group(1)) * (int(passes.group(1)) - 1), 60)


if __name__ == "__main__":
    unittest.main()
