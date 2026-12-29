"""Tests for orchestrator/model_route.py and its wiring in handoff/orchestrator.

Run from the repo root:
    python -m unittest discover -s orchestrator/tests -p "test_model_route.py" -v
"""
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import model_route  # noqa: E402

try:  # main currently imports review_gate while the file is reviewer_gate.py (open CI-red job)
    import review_gate  # noqa: F401
except Exception:
    sys.modules.setdefault("review_gate", types.ModuleType("review_gate"))

import orchestrator  # noqa: E402


class FakeProc:
    def __init__(self, stdout="", stderr="", returncode=0):
        self.stdout, self.stderr, self.returncode = stdout, stderr, returncode


class DetectTests(unittest.TestCase):
    def test_claude_names(self):
        for text, want in [
            ("fix the bug with Claude", "opus"),
            ("run this on Opus 5.6", "claude-opus-5-6"),
            ("use sonnet 5.6 for the review", "claude-sonnet-5-6"),
            ("do it with haiku", "haiku"),
            ("run through Claude Code CLI", "opus"),
        ]:
            r = model_route.detect_model_route(text)
            self.assertIsNotNone(r, text)
            self.assertEqual(r["provider"], "claude-cli", text)
            self.assertEqual(r["model"], want, text)

    def test_chatgpt_names(self):
        for text, want in [
            ("use ChatGPT for this", "codex"),
            ("run with GPT-5", "gpt-5"),
            ("do it via Codex CLI", "codex"),
            ("ask OpenAI to do it", "codex"),
            ("use gpt-5-codex", "gpt-5-codex"),
        ]:
            r = model_route.detect_model_route(text)
            self.assertIsNotNone(r, text)
            self.assertEqual(r["provider"], "codex-cli", text)
            self.assertEqual(r["model"], want, text)

    def test_negation(self):
        r = model_route.detect_model_route("do not use Claude, use ChatGPT")
        self.assertEqual(r["provider"], "codex-cli")
        r = model_route.detect_model_route("not chatgpt, use claude")
        self.assertEqual(r["provider"], "claude-cli")
        self.assertIsNone(model_route.detect_model_route("do not use claude or chatgpt"))

    def test_conflict_fails_loudly(self):
        with self.assertRaises(model_route.ModelRouteError):
            model_route.detect_model_route("use claude or chatgpt for this")

    def test_header_override(self):
        self.assertIsNone(model_route.detect_model_route("model_route: none\nuse Claude and ChatGPT"))
        r = model_route.detect_model_route("model_route: codex-cli\nmodel_route_model: gpt-5\nuse Claude")
        self.assertEqual(r["provider"], "codex-cli")
        self.assertEqual(r["model"], "gpt-5")

    def test_no_model_named(self):
        self.assertIsNone(model_route.detect_model_route("fix the broken test on main"))
        self.assertIsNone(model_route.detect_model_route(""))

    def test_header_roundtrip(self):
        r = model_route.detect_model_route("use Opus 5.6")
        lines = model_route.route_header_lines(r)
        parsed = model_route.parse_route_header("title: x\n" + "\n".join(lines) + "\n")
        self.assertEqual(parsed["provider"], "claude-cli")
        self.assertEqual(parsed["model"], "claude-opus-5-6")
        self.assertIsNone(model_route.parse_route_header("model_route: none\n"))


class CommandTests(unittest.TestCase):
    def test_claude_work_command(self):
        r = model_route.detect_model_route("use Opus 5.6")
        argv, stdin = model_route.route_command(r, "do the work", mode="work")
        self.assertEqual(argv[:4], ["claude", "-p", "--model", "claude-opus-5-6"])
        self.assertIn("--permission-mode", argv)
        self.assertEqual(stdin, "do the work")

    def test_codex_work_command(self):
        r = model_route.detect_model_route("use GPT-5")
        argv, stdin = model_route.route_command(r, "do the work", mode="work")
        self.assertEqual(argv[:2], ["codex", "exec"])
        self.assertIn("--approve-for-me", argv)
        self.assertIn("-m", argv)
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-5")
        self.assertEqual(argv[-1], "-")

    def test_review_mode_is_read_only(self):
        r = model_route.detect_model_route("use claude")
        argv, _ = model_route.route_command(r, "review", mode="review")
        self.assertIn("--tools", argv)
        r = model_route.detect_model_route("use codex")
        argv, _ = model_route.route_command(r, "review", mode="review")
        self.assertIn("read-only", argv)


class RunAndVerifyTests(unittest.TestCase):
    def test_run_records_evidence_and_passes(self):
        r = model_route.detect_model_route("use claude")
        seen = {}

        def runner(argv, **kw):
            seen["argv"] = argv
            seen["input"] = kw.get("input")
            return FakeProc(stdout="CLAUDE_OK", returncode=0)

        ev = model_route.run_routed_job(r, "say hi", runner=runner, cli=sys.executable)
        self.assertEqual(ev["ran_provider"], "claude-cli")
        self.assertEqual(ev["exit_code"], 0)
        self.assertEqual(ev["command"][0], sys.executable)
        self.assertEqual(seen["input"], "say hi")
        self.assertTrue(model_route.verify_evidence(r, ev))
        self.assertIn("ran=claude-cli", model_route.evidence_summary(ev))

    def test_missing_cli_fails_loudly(self):
        r = model_route.detect_model_route("use codex")
        ev = model_route.run_routed_job(r, "hi", cli="definitely-not-a-real-cli-xyz")
        self.assertIn("not found", ev["error"])
        with self.assertRaises(model_route.ModelRouteError):
            model_route.verify_evidence(r, ev)

    def test_silent_fallback_is_rejected(self):
        r = model_route.detect_model_route("use claude")
        ev = {"requested_provider": "claude-cli", "ran_provider": "deepseek-v4.1-flash-1214",
              "cli_path": "x", "exit_code": 0, "command": ["x"]}
        with self.assertRaises(model_route.ModelRouteError) as cm:
            model_route.verify_evidence(r, ev)
        self.assertIn("silent fallback", str(cm.exception))

    def test_nonzero_exit_is_rejected(self):
        r = model_route.detect_model_route("use claude")
        ev = {"requested_provider": "claude-cli", "ran_provider": "claude-cli",
              "cli_path": "x", "exit_code": 1, "command": ["x"]}
        with self.assertRaises(model_route.ModelRouteError):
            model_route.verify_evidence(r, ev)


class WiringTests(unittest.TestCase):
    def test_plan_dict_carries_route(self):
        ins = {"goal": "fix it with Claude", "parts": [], "context": "", "boss_words": "",
               "done_means": "", "priority": "normal"}
        dec = {"reason": "one piece", "subagents": [{"phase": "p1", "kind": "coding", "piece": "x"}],
               "already_done": False}
        plan = orchestrator._plan_dict(ins, "W-test", dec)
        self.assertEqual(plan["model_route"]["provider"], "claude-cli")
        self.assertIsNone(plan["model_route_error"])

    def test_plan_dict_conflict_sets_error(self):
        ins = {"goal": "use claude or chatgpt", "parts": [], "context": "", "boss_words": "",
               "done_means": "", "priority": "normal"}
        dec = {"reason": "one piece", "subagents": [{"phase": "p1", "kind": "coding", "piece": "x"}],
               "already_done": False}
        plan = orchestrator._plan_dict(ins, "W-test", dec)
        self.assertIsNone(plan["model_route"])
        self.assertTrue(plan["model_route_error"])

    def test_brief_text_writes_route_header_and_rules(self):
        plan = {"work_id": "W-1", "goal": "g", "context": "", "boss_words": "", "done_means": "",
                "priority": "normal", "model_route": {"provider": "claude-cli", "model": "claude-opus-5-6"}}
        b = {"stem": "W-1-p1", "kind": "coding", "piece": "do it", "owns": ["a.py"], "done_means": "done"}
        txt = orchestrator.brief_text(plan, b, [])
        self.assertIn("model_route: claude-cli", txt)
        self.assertIn("model_route_model: claude-opus-5-6", txt)
        self.assertIn("runs through the claude-cli CLI, never on a DeepSeek worker", txt)
        self.assertNotIn("WORKER RULES: model DeepSeek", txt)

    def test_brief_text_without_route_keeps_deepseek_rules(self):
        plan = {"work_id": "W-1", "goal": "g", "context": "", "boss_words": "", "done_means": "",
                "priority": "normal"}
        b = {"stem": "W-1-p1", "kind": "coding", "piece": "do it", "owns": [], "done_means": "done"}
        txt = orchestrator.brief_text(plan, b, [])
        self.assertNotIn("model_route:", txt)
        self.assertIn("WORKER RULES: model DeepSeek V4.1 Flash 1214", txt)

    def test_result_check_requires_route_evidence(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            brief = ("title: x\nmodel_route: claude-cli\nmodel_route_model: opus\n"
                     "the FIRST line of result.md is always the verdict\nVerdict: PASS\n")
            (d / "brief.md").write_text(brief, encoding="utf-8")
            (d / "result.md").write_text("Verdict: PASS\n\nall good\n", encoding="utf-8")
            why = orchestrator._model_route_problem(d, brief, (d / "result.md").read_text(encoding="utf-8"))
            self.assertIn("did not run", why)
            ev = {"requested_provider": "claude-cli", "requested_model": "opus",
                  "ran_provider": "claude-cli", "cli_path": "claude", "exit_code": 0,
                  "command": ["claude", "-p"]}
            (d / "status.json").write_text(json.dumps({"model_route_evidence": ev}), encoding="utf-8")
            self.assertIsNone(orchestrator._model_route_problem(d, brief, (d / "result.md").read_text(encoding="utf-8")))
            bad = dict(ev, ran_provider="deepseek-v4.1-flash-1214")
            (d / "status.json").write_text(json.dumps({"model_route_evidence": bad}), encoding="utf-8")
            why = orchestrator._model_route_problem(d, brief, (d / "result.md").read_text(encoding="utf-8"))
            self.assertIn("silent fallback", why)


if __name__ == "__main__":
    unittest.main()
