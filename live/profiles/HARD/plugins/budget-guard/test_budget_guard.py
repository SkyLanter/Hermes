import importlib.util, json, os, sys, tempfile, time, types, unittest
from pathlib import Path
HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("budget_guard_under_test", HERE / "__init__.py")
bg = importlib.util.module_from_spec(spec); spec.loader.exec_module(bg)

GOAT = dict(provider="custom:commandcode", base_url="https://api.commandcode.ai/provider/v1", model="deepseek/deepseek-v4.1-flash")

class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        os.environ["HERMES_HOME"] = str(self.tmp)
        (self.tmp / "plugins" / "cost-footer").mkdir(parents=True)
        (self.tmp / "plugins" / "refusal-router").mkdir(parents=True)
        self.cfgfile = self.tmp / "budget.yaml"
        bg.CONFIG_FILE = self.cfgfile
        bg._CFG_CACHE.update(mtime=None, cfg=dict(bg.DEFAULTS))
        bg._USAGE_CACHE.update(path=None, mtime=None, data=None)
        bg._TURNS.clear()
        sys.modules.pop("fake_cf", None)
    def set_today(self, cost):
        day = time.strftime("%Y-%m-%d")
        p = self.tmp / "plugins" / "cost-footer" / "usage.json"
        p.write_text(json.dumps({"days": {day: {"cost": cost}}, "sessions": {}}))
        t = time.time() + len(bg._TURNS) + cost  # force a new mtime
        os.utime(p, (t, t))
    def write_cfg(self, text):
        self.cfgfile.write_text(text)
        t = time.time() + 5; os.utime(self.cfgfile, (t, t))
    def alerts(self):
        f = self.tmp / "plugins" / "refusal-router" / "limit-alerts.json"
        return json.loads(f.read_text()) if f.is_file() else {}
    def api(self, sid, tid, tin=10000, tout=200, cached=0, **kw):
        a = dict(GOAT); a.update(kw)
        bg.post_api_request(session_id=sid, turn_id=tid, usage={"prompt_tokens": tin, "completion_tokens": tout,
                            "prompt_tokens_details": {"cached_tokens": cached}}, **a)

class TestSettings(Base):
    def test_defaults(self):
        c = bg.settings()
        self.assertEqual((c["daily_cap_usd"], c["task_max_api_calls"], c["task_max_cost_usd"], c["warn_pct"]), (3.0, 60, 0.75, 80))
    def test_file_and_bad_values(self):
        self.write_cfg("enabled: true\ndaily_cap_usd: 5   # c\ntask_max_api_calls: abc\ntask_max_cost_usd: -1\n")
        c = bg.settings()
        self.assertEqual(c["daily_cap_usd"], 5.0); self.assertEqual(c["task_max_api_calls"], 60); self.assertEqual(c["task_max_cost_usd"], 0.75)
    def test_reload_on_change(self):
        self.write_cfg("daily_cap_usd: 5\n"); self.assertEqual(bg.settings()["daily_cap_usd"], 5.0)
        self.cfgfile.write_text("daily_cap_usd: 7\n"); t = time.time() + 50; os.utime(self.cfgfile, (t, t))
        self.assertEqual(bg.settings()["daily_cap_usd"], 7.0)
    def test_disabled(self):
        self.write_cfg("enabled: false\n"); self.set_today(99)
        self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="t", user_message="hi"))
        self.assertIsNone(bg.pre_tool_call(tool_name="terminal", session_id="s", turn_id="t"))

class TestPricing(Base):
    def test_fallback_price(self):
        c = bg.call_cost(GOAT["provider"], GOAT["base_url"], "unknown-model", {"prompt_tokens": 1_000_000, "completion_tokens": 0})
        self.assertAlmostEqual(c, 0.28)
    def test_local_free(self):
        self.assertEqual(bg.call_cost("custom:strata", "http://127.0.0.1:8080/v1", "qwen", {"prompt_tokens": 10**6}), 0.0)
    def test_cost_footer_price_used(self):
        cf = types.ModuleType("fake_cf"); cf.__file__ = str(self.tmp / "plugins" / "cost-footer" / "__init__.py")
        cf.price_for = lambda prov, url, m: {"in": 0.15, "out": 0.6, "cached_in": 0.003}
        cf._usage_tokens = lambda u: (u["prompt_tokens"], u.get("completion_tokens", 0), u.get("cached", 0))
        sys.modules["fake_cf"] = cf
        c = bg.call_cost(GOAT["provider"], GOAT["base_url"], GOAT["model"], {"prompt_tokens": 1_000_000, "cached": 900_000, "completion_tokens": 1000})
        self.assertAlmostEqual(c, (100_000 * 0.15 + 900_000 * 0.003 + 1000 * 0.6) / 1e6)
    def test_garbage_usage(self):
        self.assertEqual(bg.call_cost("x", "y", "z", None), 0.0)
        self.assertEqual(bg.call_cost("x", "y", "z", {"prompt_tokens": "nan?"}), 0.0)

class TestDaily(Base):
    def test_under_cap_no_action(self):
        self.set_today(1.0)
        self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="t1", user_message="hi"))
        self.assertEqual(self.alerts(), {})
    def test_warn_at_80(self):
        self.set_today(2.5)
        self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="t1", user_message="hi"))
        lines = self.alerts()["s|t1"]["lines"]
        self.assertTrue(lines[0].startswith("\u26a0")); self.assertIn("2.50 of 3.00 USD", lines[0]); self.assertNotIn("$", lines[0])
    def test_block_at_cap(self):
        self.set_today(3.01)
        r = bg.pre_llm_call(session_id="s", turn_id="t1", user_message="do stuff")
        self.assertEqual(r["action"], "block"); self.assertIn("Daily budget reached", r["message"]); self.assertIn("$3.01", r["message"])
        self.assertNotIn("s|t1", bg._TURNS)
    def test_override_budget(self):
        self.set_today(5)
        self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="t1", user_message="go #overbudget"))
        self.assertIsNone(bg.pre_tool_call(tool_name="terminal", session_id="s", turn_id="t1"))
    def test_midturn_daily_stop(self):
        self.set_today(2.99)
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        self.api("s", "t1", tin=100_000, tout=0)  # 0.028 at fallback price -> over the cap
        r = bg.pre_tool_call(tool_name="terminal", session_id="s", turn_id="t1")
        self.assertEqual(r["action"], "block"); self.assertIn("DAILY BUDGET STOP", r["message"])
    def test_cap_zero_disables(self):
        self.write_cfg("daily_cap_usd: 0\n"); self.set_today(50)
        self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x"))
        self.assertIsNone(bg.pre_tool_call(tool_name="t", session_id="s", turn_id="t1"))
    def test_missing_or_corrupt_usage(self):
        self.assertEqual(bg.committed_today(), 0.0)
        p = self.tmp / "plugins" / "cost-footer" / "usage.json"; p.write_text("{bad")
        self.assertEqual(bg.committed_today(), 0.0)
        self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x"))

class TestRunaway(Base):
    def test_call_limit(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        for i in range(59):
            self.api("s", "t1", tin=1000, tout=10)
            self.assertIsNone(bg.pre_tool_call(tool_name="terminal", session_id="s", turn_id="t1"))
        self.api("s", "t1", tin=1000, tout=10)
        r = bg.pre_tool_call(tool_name="terminal", session_id="s", turn_id="t1")
        self.assertEqual(r["action"], "block"); self.assertIn("RUNAWAY STOP", r["message"]); self.assertIn("60 model calls", r["message"])
        self.assertIn("Runaway Stop", self.alerts()["s|t1"]["lines"][0])
        # stays blocked, alert written once
        self.assertEqual(bg.pre_tool_call(tool_name="x", session_id="s", turn_id="t1")["action"], "block")
        self.assertEqual(len(self.alerts()["s|t1"]["lines"]), 1)
    def test_cost_limit(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        self.api("s", "t1", tin=2_000_000, tout=200_000)  # 0.56 + 0.2 = 0.76
        r = bg.pre_tool_call(tool_name="terminal", session_id="s", turn_id="t1")
        self.assertIn("0.76 USD", r["message"])
    def test_aux_cost_counts_only_running_turn(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        bg.post_auxiliary_call(session_id="s", turn_id="t1", usage={"prompt_tokens": 3_000_000}, **GOAT)
        self.assertEqual(bg._TURNS["s|t1"]["calls"], 0); self.assertGreater(bg._TURNS["s|t1"]["cost"], 0.75)
        bg.post_auxiliary_call(session_id="s", turn_id="old", usage={"prompt_tokens": 3_000_000}, **GOAT)
        self.assertNotIn("s|old", bg._TURNS)
        bg.post_auxiliary_call(session_id="s", turn_id="t1", usage={"prompt_tokens": 3_000_000}, error="boom", **GOAT)
    def test_nolimit(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="big job #NoLimit")
        for i in range(80): self.api("s", "t1", tin=1000, tout=10)
        self.assertIsNone(bg.pre_tool_call(tool_name="terminal", session_id="s", turn_id="t1"))
    def test_new_turn_fresh_allowance(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        for i in range(60): self.api("s", "t1", tin=10, tout=1)
        self.assertIsNotNone(bg.pre_tool_call(tool_name="t", session_id="s", turn_id="t1"))
        bg.on_session_end(session_id="s", turn_id="t1")
        bg.pre_llm_call(session_id="s", turn_id="t2", user_message="continue")
        self.assertIsNone(bg.pre_tool_call(tool_name="t", session_id="s", turn_id="t2"))
    def test_orphan_calls_not_running_spend(self):
        self.api("z", "orphan", tin=10_000_000, tout=0)
        self.assertEqual(bg.running_cost(), 0.0)
    def test_running_cost_counts_toward_daily(self):
        self.set_today(2.0)
        bg.pre_llm_call(session_id="a", turn_id="t1", user_message="x")
        self.api("a", "t1", tin=2_000_000, tout=0)  # 0.56 running
        bg.pre_llm_call(session_id="b", turn_id="t2", user_message="y")
        self.assertIn("b|t2", self.alerts())  # 2.56 >= 2.4 warns
        bg.on_session_end(session_id="a", turn_id="t1")
        self.assertNotIn("a|t1", bg._TURNS)

class TestKeys(Base):
    def test_session_end_without_turn_id_clears(self):
        self.set_today(0.0)
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        self.api("s", "t1", tin=10_000_000, tout=0)
        self.assertGreater(bg.running_cost(), 2.0)
        bg.on_session_end(session_id="s")
        self.assertEqual(bg.running_cost(), 0.0)
    def test_new_turn_closes_old_turns(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        self.api("s", "t1", tin=10_000_000, tout=0)
        bg.pre_llm_call(session_id="s", turn_id="t2", user_message="y")
        self.assertNotIn("s|t1", bg._TURNS); self.assertEqual(bg.running_cost(), 0.0)
    def test_stale_open_turn_not_counted(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        self.api("s", "t1", tin=10_000_000, tout=0)
        self.assertEqual(bg.running_cost(now=time.time() + 3 * 3600), 0.0)
    def test_tool_hook_without_turn_id_uses_open_turn(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        for i in range(60): self.api("s", "t1", tin=10, tout=1)
        r = bg.pre_tool_call(tool_name="terminal", session_id="s", turn_id="")
        self.assertEqual(r["action"], "block")
    def test_api_hook_other_turn_id_counts_to_open_turn(self):
        bg.pre_llm_call(session_id="s", turn_id="t1", user_message="x")
        for i in range(60): self.api("s", "", tin=10, tout=1)
        self.assertEqual(bg._TURNS["s|t1"]["calls"], 60)
        self.assertEqual(bg.pre_tool_call(tool_name="t", session_id="s", turn_id="t1")["action"], "block")
    def test_other_sessions_untouched(self):
        bg.pre_llm_call(session_id="a", turn_id="t1", user_message="x")
        bg.pre_llm_call(session_id="b", turn_id="t1", user_message="x")
        bg.on_session_end(session_id="a")
        self.assertIn("b|t1", bg._TURNS)

class TestSubagents(Base):
    def test_child_calls_count_to_parent(self):
        bg.pre_llm_call(session_id="P", turn_id="t1", user_message="x")
        bg.subagent_start(parent_session_id="P", parent_turn_id="t1", child_session_id="C1")
        for i in range(60): self.api("C1", "ct", tin=10, tout=1)
        self.assertEqual(bg._TURNS["P|t1"]["calls"], 60)
        self.assertNotIn("C1|ct", bg._TURNS)
        r = bg.pre_tool_call(tool_name="terminal", session_id="C1", turn_id="ct")
        self.assertEqual(r["action"], "block")
        self.assertEqual(bg.pre_tool_call(tool_name="terminal", session_id="P", turn_id="t1")["action"], "block")
    def test_child_cost_counts(self):
        bg.pre_llm_call(session_id="P", turn_id="t1", user_message="x")
        bg.subagent_start(parent_session_id="P", parent_turn_id="t1", child_session_id="C1")
        self.api("C1", "ct", tin=3_000_000, tout=0)
        self.assertIn("0.84 USD", bg.pre_tool_call(tool_name="t", session_id="P", turn_id="t1")["message"])
    def test_nested_children(self):
        bg.pre_llm_call(session_id="P", turn_id="t1", user_message="x")
        bg.subagent_start(parent_session_id="P", parent_turn_id="t1", child_session_id="C1")
        bg.subagent_start(parent_session_id="C1", parent_turn_id="ct", child_session_id="C2")
        for i in range(60): self.api("C2", "x", tin=10, tout=1)
        self.assertEqual(bg._TURNS["P|t1"]["calls"], 60)
    def test_finished_parent_not_redirected(self):
        bg.pre_llm_call(session_id="P", turn_id="t1", user_message="x")
        bg.subagent_start(parent_session_id="P", parent_turn_id="t1", child_session_id="C1")
        bg.on_session_end(session_id="P", turn_id="t1")
        self.api("C1", "ct", tin=10, tout=1)
        self.assertNotIn("P|t1", bg._TURNS)
    def test_nolimit_parent_covers_children(self):
        bg.pre_llm_call(session_id="P", turn_id="t1", user_message="#nolimit")
        bg.subagent_start(parent_session_id="P", parent_turn_id="t1", child_session_id="C1")
        for i in range(80): self.api("C1", "ct", tin=10, tout=1)
        self.assertIsNone(bg.pre_tool_call(tool_name="t", session_id="C1", turn_id="ct"))
    def test_bad_subagent_payload(self):
        self.assertIsNone(bg.subagent_start())
        self.assertIsNone(bg.subagent_start(parent_session_id=None, child_session_id=None))
    def test_register_has_subagent_start(self):
        got = []
        class Ctx:
            def register_hook(self, n, f, **k): got.append(n)
        bg.register(Ctx()); self.assertIn("subagent_start", got)

class TestFileLock(Base):
    def test_lock_serialises_and_cleans(self):
        f = self.tmp / "x.json"
        with bg._FileLock(f):
            self.assertTrue((self.tmp / "x.json.lock").exists())
        self.assertFalse((self.tmp / "x.json.lock").exists())
    def test_stale_lock_is_broken(self):
        f = self.tmp / "y.json"; lk = self.tmp / "y.json.lock"; lk.write_text("")
        old = time.time() - 60; os.utime(lk, (old, old))
        with bg._FileLock(f):
            pass
        self.assertFalse(lk.exists())
    def test_held_lock_fails_open(self):
        f = self.tmp / "z.json"; lk = self.tmp / "z.json.lock"; lk.write_text("")
        t0 = time.time()
        with bg._FileLock(f):
            pass
        self.assertLess(time.time() - t0, 3.5)
        self.assertTrue(lk.exists())  # not ours: left alone
    def test_alert_write_leaves_no_lock(self):
        self.set_today(2.6); bg.pre_llm_call(session_id="s", turn_id="t", user_message="x")
        self.assertFalse((self.tmp / "plugins" / "refusal-router" / "limit-alerts.json.lock").exists())
        self.assertIn("s|t", self.alerts())

class TestFailSafe(Base):

    def test_hooks_never_raise(self):
        orig = bg.settings
        bg.settings = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
        try:
            self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="t", user_message="x"))
            self.assertIsNone(bg.pre_tool_call(tool_name="t", session_id="s", turn_id="t"))
            self.assertIsNone(bg.post_api_request(session_id="s", turn_id="t", usage={}))
            self.assertIsNone(bg.post_auxiliary_call(session_id="s", turn_id="t", usage={}))
        finally:
            bg.settings = orig
    def test_bad_alert_file_and_no_router_dir(self):
        (self.tmp / "plugins" / "refusal-router" / "limit-alerts.json").write_text("[1,2]")
        self.set_today(2.6); bg.pre_llm_call(session_id="s", turn_id="t", user_message="x")
        self.assertIn("s|t", self.alerts())
        import shutil; shutil.rmtree(self.tmp / "plugins" / "refusal-router")
        self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="t9", user_message="x"))
    def test_alert_keeps_router_lines(self):
        f = self.tmp / "plugins" / "refusal-router" / "limit-alerts.json"
        f.write_text(json.dumps({"s|t": {"lines": ["\u26a0\ufe0f GOAT 5h limit hit"]}, "o|x": {"lines": ["a"]}}))
        self.set_today(2.6); bg.pre_llm_call(session_id="s", turn_id="t", user_message="x")
        d = self.alerts(); self.assertEqual(len(d["s|t"]["lines"]), 2); self.assertIn("o|x", d)
    def test_no_turn_id(self):
        self.set_today(2.6); self.assertIsNone(bg.pre_llm_call(session_id="s", turn_id="", user_message="x"))
        self.assertEqual(self.alerts(), {})
    def test_register(self):
        got = []
        class Ctx:
            def register_hook(self, n, f, **k): got.append(n)
        bg.register(Ctx())
        self.assertEqual(set(got), {"pre_llm_call", "post_api_request", "pre_tool_call", "post_auxiliary_call", "on_session_end", "subagent_start"})

if __name__ == "__main__":
    unittest.main(verbosity=1)
