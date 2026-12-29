"""Bounded-fail tests for refusal-router: all-limited passes stop with a clear error.

Run: python -m unittest discover -s plugins/refusal-router -p "test_bounded_fail.py" -v
"""
import importlib.util
import os
import pathlib
import tempfile
import unittest
from unittest.mock import Mock, patch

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
            providers={"provx": {"base_url": "https://primary.example/v1", "model": "pm", "api_key_env": "RR_TEST_KEY", "timeout_s": 2}},
            primary="provx",
            enabled=True,
            all_limited_wait_s=10,
            all_limited_max_passes=3,
        )
        self.m._settings = lambda: self.cfg

    def call(self, runner=None, terminal=None, model=None):
        return (runner or self.m.llm_execution_middleware)(
            request={"messages": [{"role": "user", "content": "hi"}], "model": "fb"},
            next_call=terminal or (lambda req=None: "native"),
            model=model or self.cfg["fallback"]["model"],
            base_url="https://api.openuncensored.com/v1",
            api_mode="chat_completions",
            session_id="s1",
            turn_id="t1",
        )

    def test_default_max_passes_is_three(self):
        self.assertEqual(self.m.DEFAULTS["all_limited_max_passes"], 3)

    def test_all_limited_fails_fast_with_clear_error(self):
        response = self.call()
        msg = response.choices[0].message.content
        self.assertIn("refusal-router", msg)
        self.assertIn("3 passes", msg)
        self.assertIn("limited/unavailable: provx.", msg)
        self.assertEqual(len(self.attempts), 3)
        self.assertEqual(len(self.naps), 2)
        self.assertTrue(all(n == 10 for n in self.naps))
        log = self.m.LOG_FILE.read_text(encoding="utf-8")
        self.assertIn("FAIL-FAST after 3 all-limited passes", log)

    def test_max_passes_one_never_waits(self):
        self.cfg["all_limited_max_passes"] = 1
        self.assertIn("after 1 pass.", self.call().choices[0].message.content)
        self.assertEqual(len(self.attempts), 1)
        self.assertEqual(len(self.naps), 0)

    def test_zero_means_unlimited_and_interrupt_hands_to_next_call(self):
        self.cfg["all_limited_max_passes"] = 0
        # 0 = unlimited: more than one interrupted pass (Hermes /stop) still hands
        # the call to next_call and never returns a fail-fast error.
        for passes in (1, 2, 4):
            self.attempts.clear()
            self.m._nap = Mock(side_effect=[True] * (passes - 1) + [False])
            out = self.call()
            self.assertEqual(out, "native")
            self.assertEqual(len(self.attempts), passes)

    def test_other_retry_reason_resets_consecutive_passes(self):
        # A non-all-limited _RetryProviders reason (here "uncensored-off" from a
        # paused provider) must reset the consecutive all-limited budget.
        self.cfg["all_limited_max_passes"] = 2
        self.cfg["fallback_enabled"] = False
        self.cfg["trigger_models"] = ["trigger-model"]
        cd = self.m._CD("provx")
        naps = []

        def nap(s):
            naps.append(s)
            if len(naps) == 1:
                cd.update(until=__import__("time").monotonic() + 300, why="timeout")
            elif len(naps) == 2:
                cd.update(until=0.0, why="")
            return True

        self.m._nap = nap
        response = self.call(model="trigger-model")
        self.assertIn("2 passes", response.choices[0].message.content)
        # pass 1 all-limited (count 1), pass 2 paused -> uncensored-off (reset),
        # pass 3 all-limited (count 1), pass 4 all-limited (count 2 -> fail fast).
        self.assertEqual(len(self.attempts), 3)
        self.assertEqual(len(naps), 3)

    def test_missing_chain_resets_consecutive_passes(self):
        self.cfg["all_limited_max_passes"] = 2
        chain = self.m._resolve_chain(self.cfg, "s1")
        self.m._resolve_chain = Mock(side_effect=[chain, [], chain, chain])
        self.assertIn("2 passes", self.call().choices[0].message.content)
        self.assertEqual(self.naps, [10, 10, 10])
        self.assertEqual(len(self.attempts), 3)

    def test_soon_reset_waits_once_then_fails_fast(self):
        import time as _t
        st = self.m._L("provx")
        st.update(loaded=True, mtime=None, primary="provx", until=_t.time() + 20)
        msg = self.call().choices[0].message.content
        self.assertIn("3 passes", msg)
        self.assertGreaterEqual(self.naps[0], 15)
        self.assertLessEqual(self.naps[0], 20)
        self.assertEqual(self.naps[1:], [10, 10])
        self.assertEqual(len(self.attempts), 0)

    def test_far_reset_fails_fast_without_waiting_for_it(self):
        import time as _t
        st = self.m._L("provx")
        st.update(loaded=True, mtime=None, primary="provx", until=_t.time() + 600)
        msg = self.call().choices[0].message.content
        self.assertIn("3 passes", msg)
        self.assertEqual(self.naps, [10, 10])
        self.assertEqual(len(self.attempts), 0)

    @unittest.skipUnless(importlib.util.find_spec("hermes_cli"), "requires Hermes agent on PYTHONPATH")
    def test_real_execution_runner_stops_before_active_model(self):
        from hermes_cli.middleware import run_llm_execution_middleware
        import hermes_cli.plugins as _hp

        terminal = Mock()
        with patch.object(_hp, "_delivery_manager") as delivery:
            manager = delivery.return_value
            manager._middleware = {"llm_execution": [self.m.llm_execution_middleware]}
            response = self.call(run_llm_execution_middleware, terminal)
            terminal.assert_not_called()
            manager._report_hook_failure.assert_not_called()
        self.assertEqual(response.object, "chat.completion")
        choice, = response.choices
        self.assertEqual(choice.finish_reason, "stop")
        self.assertEqual(choice.message.role, "assistant")
        self.assertIn("no provider available after 3 passes", choice.message.content)

    def test_router_yaml_is_bounded(self):
        import re
        text = (pathlib.Path(HERE) / "router.yaml").read_text(encoding="utf-8")
        wait = re.search(r"^all_limited_wait_s:\s*(\d+)", text, re.M)
        passes = re.search(r"^all_limited_max_passes:\s*(\d+)", text, re.M)
        self.assertIsNotNone(wait)
        self.assertIsNotNone(passes)
        self.assertLessEqual(int(wait.group(1)), 10)
        self.assertGreaterEqual(int(passes.group(1)), 1)
        self.assertLessEqual(int(wait.group(1)) * (int(passes.group(1)) - 1), 60)
        # 0 = unlimited: with the router.yaml settings, overriding max passes to 0
        # must keep waiting across more than one interrupted pass and never fail fast.
        self.cfg["all_limited_max_passes"] = 0
        for n in (2, 3):
            self.attempts.clear()
            self.m._nap = Mock(side_effect=[True] * (n - 1) + [False])
            out = self.call()
            self.assertEqual(out, "native")
            self.assertEqual(len(self.attempts), n)


if __name__ == "__main__":
    unittest.main()
