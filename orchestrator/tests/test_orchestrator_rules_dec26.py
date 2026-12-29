import importlib.util, json, sys, types, unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ORCH_DIR = HERE.parent
RULES_PATH = ORCH_DIR / "orchestrator-rules.json"
EXPECTED_KEYS = [
    "take_every_job", "real_ram_only", "gateway_preflight", "failed_piece_loop",
    "both_workers_busy", "wake_always_acts", "test_proves_fix",
]


def _install_stubs():
    rg = types.ModuleType("review_gate")
    rr = types.ModuleType("review_runner")
    rg.load_settings = lambda p: {}
    rg.collect = lambda *a, **k: None
    rg.sticky = lambda plan: False
    rg.reason = lambda plan: ""
    rg.tick = lambda plan, cfg, slot_busy=False, refuse=None, start_review=None: "running"
    rg.filter_reports = lambda plan, reports, cfg, name: reports
    rr.busy = lambda p: False
    rr.unsupported = lambda *a, **k: False
    rr.launch = lambda *a, **k: None
    rr.command = lambda *a, **k: (["echo"], "")
    sys.modules.setdefault("review_gate", rg)
    sys.modules.setdefault("review_runner", rr)


def load_orch():
    _install_stubs()
    if str(ORCH_DIR) not in sys.path:
        sys.path.insert(0, str(ORCH_DIR))
    spec = importlib.util.spec_from_file_location("orch_rules_mod", ORCH_DIR / "orchestrator.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Dec26OrchestratorRulesTests(unittest.TestCase):
    def test_config_has_all_seven_rules_enabled(self):
        data = json.loads(RULES_PATH.read_text(encoding="utf-8"))
        self.assertEqual(list(data["rules"].keys()), EXPECTED_KEYS)
        for key in EXPECTED_KEYS:
            self.assertTrue(data["rules"][key]["enabled"], key)
            self.assertTrue(data["rules"][key]["prompt"].strip(), key)

    def test_config_settings_match_dec26_rules(self):
        rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))["rules"]
        self.assertTrue(rules["take_every_job"]["never_leave_pieces_queued"])
        self.assertFalse(rules["real_ram_only"]["per_job_ram_estimate"])
        self.assertEqual(rules["real_ram_only"]["ram_gate_pct"], 92)
        self.assertTrue(rules["real_ram_only"]["dispatch_one_at_a_time"])
        self.assertTrue(rules["gateway_preflight"]["check_before_dispatch"])
        self.assertTrue(rules["gateway_preflight"]["restart_if_down"])
        self.assertTrue(rules["gateway_preflight"]["skip_device_on_failure"])
        self.assertTrue(rules["failed_piece_loop"]["loop_back_to_workers"])
        self.assertEqual(rules["failed_piece_loop"]["tell_boss_after_tries"], 2)
        self.assertFalse(rules["both_workers_busy"]["allow_idle_worker_while_pieces_wait"])
        self.assertTrue(rules["wake_always_acts"]["always_send_boss_one_line"])
        self.assertTrue(rules["test_proves_fix"]["require_real_test"])

    def test_live_prompt_contains_every_rule(self):
        orch = load_orch()
        rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))["rules"]
        for key in EXPECTED_KEYS:
            self.assertIn(rules[key]["prompt"], orch.PROMPT, key)
        for phrase in ("never leave pieces sitting queued", "No RAM estimate per job",
                       "92% gate", "check the worker gateway", "skip that device",
                       "straight back to the workers", "after 2 tries",
                       "Both workers must stay busy", "2 minute wake always acts",
                       "real test proves it"):
            self.assertIn(phrase, orch.PROMPT)

    def test_prompt_still_formats_with_manager_args(self):
        orch = load_orch()
        out = orch.PROMPT.format(max=orch.MAX_SUBAGENTS, kinds=", ".join(orch.KINDS),
                                 instruction="X", recent="Y", error="")
        self.assertIn("ORCHESTRATOR RULES (Boss, Dec 26, 2026)", out)
        self.assertIn("X", out)

    def test_loaded_rules_fallback_when_file_missing(self):
        orch = load_orch()
        rules = orch.load_orch_rules(Path("does-not-exist.json"))
        self.assertEqual(list(rules.keys()), EXPECTED_KEYS)
        self.assertIn("real test proves it", rules["test_proves_fix"]["prompt"])

    def test_partial_file_overrides_defaults_and_keeps_the_rest(self):
        orch = load_orch()
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "orchestrator-rules.json"
            f.write_text(json.dumps({"rules": {"test_proves_fix": {"prompt": "custom line"}}}),
                         encoding="utf-8")
            rules = orch.load_orch_rules(f)
        self.assertEqual(list(rules.keys()), EXPECTED_KEYS)
        self.assertEqual(rules["test_proves_fix"]["prompt"], "custom line")
        self.assertTrue(rules["test_proves_fix"]["require_real_test"])
        self.assertIn("92% gate", rules["real_ram_only"]["prompt"])

    def test_prompt_lists_one_line_per_enabled_rule(self):
        orch = load_orch()
        text = orch.ORCH_RULES_PROMPT
        self.assertIn("real test proves it", text)
        self.assertEqual(len(text.splitlines()), len(EXPECTED_KEYS))

    def test_rule_prompt_with_braces_does_not_break_format(self):
        orch = load_orch()
        rules = {"r": {"enabled": True, "prompt": "use {x} and } braces"}}
        block = orch.build_rules_prompt(rules)
        rendered = ("RULES:\n" + block).format(max=1, kinds="k", instruction="i", recent="r", error="")
        self.assertIn("use {x} and } braces", rendered)

    def test_disabled_rule_is_excluded_from_prompt(self):
        orch = load_orch()
        rules = {"on": {"enabled": True, "prompt": "keep me"},
                 "off": {"enabled": False, "prompt": "drop me"}}
        block = orch.build_rules_prompt(rules)
        self.assertIn("keep me", block)
        self.assertNotIn("drop me", block)

    def test_malformed_rules_json_warns_and_falls_back(self):
        orch = load_orch()
        import tempfile, io, contextlib
        with tempfile.TemporaryDirectory() as td:
            f = Path(td) / "orchestrator-rules.json"
            f.write_text("{not valid json", encoding="utf-8")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rules = orch.load_orch_rules(f)
        self.assertIn("ORCH-RULES-WARN", err.getvalue())
        self.assertEqual(list(rules.keys()), EXPECTED_KEYS)

    def test_orch_rules_prompt_is_built_from_config(self):
        orch = load_orch()
        rules = json.loads(RULES_PATH.read_text(encoding="utf-8"))["rules"]
        for key in EXPECTED_KEYS:
            self.assertIn(rules[key]["prompt"], orch.ORCH_RULES_PROMPT, key)
        self.assertIn("device router owns the 92% RAM gate", orch.PROMPT)

    def test_source_section_lists_seven_rules(self):
        # The config must stay one to one with the Obsidian section it encodes.
        data = json.loads(RULES_PATH.read_text(encoding="utf-8"))
        self.assertIn("PROACTIVE-PLAYBOOK.md", data["source"])
        self.assertIn("Dec 26, 2026", data["source"])
        self.assertEqual(len(data["rules"]), 7)


if __name__ == "__main__":
    unittest.main()
