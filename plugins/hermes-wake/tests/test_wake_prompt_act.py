"""Prompt-level tests for the wake_act block in WakeEngine._build_prompt."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import wake_engine as E  # noqa: E402
import wake_note as WN  # noqa: E402
from test_wake_act_every_wake import base_files, make_cfg, Sink, PT1400  # noqa: E402
import tempfile  # noqa: E402


class PromptActTests(unittest.TestCase):
    def _engine(self, d):
        playbook, results, board, inbox = base_files(d)
        cfg = make_cfg(d, playbook, results, board, inbox, act=lambda k, t: True)
        cfg["max_note_chars"] = 8000
        s = Sink()
        e = E.WakeEngine(s, cfg=cfg, clock=lambda: PT1400, note_module=WN,
                         snapshot_provider=lambda c: {}, state_path=str(d / "s.json"))
        return e, s

    def _prompt(self, e, last_act):
        e.last_act = last_act
        return e._build_prompt("timer", PT1400, None, "missing", {}, [], "",)

    def test_executed_ok_action_shows_report_only(self):
        with tempfile.TemporaryDirectory() as td:
            e, _ = self._engine(Path(td))
            la = {"act_needed": False, "report": "Wake act: relaunched job-9 (blocked) [14:02:00 PT]",
                  "instruction": "ACT NOW: relaunch job-9 (blocked)",
                  "action": {"kind": "relaunch", "target": "job-9", "why": "blocked",
                             "executed": True, "ok": True}}
            p = self._prompt(e, la)
            self.assertNotIn("ACT NOW:", p)
            self.assertNotIn("ACT FIRST ON THIS WAKE", p)
            self.assertIn("Wake act: relaunched job-9 (blocked) [14:02:00 PT]", p)
            self.assertIn("5) WAKE PLAYBOOK", p)

    def test_executed_failed_action_adds_no_act_lines(self):
        with tempfile.TemporaryDirectory() as td:
            e, _ = self._engine(Path(td))
            la = {"act_needed": False, "report": "", "instruction": "ACT NOW: relaunch job-9 (blocked)",
                  "action": {"kind": "relaunch", "target": "job-9", "why": "blocked",
                             "executed": True, "ok": False}}
            p = self._prompt(e, la)
            self.assertNotIn("ACT NOW:", p)
            self.assertNotIn("Wake act:", p)

    def test_unexecuted_action_emits_single_act_now_prefix(self):
        with tempfile.TemporaryDirectory() as td:
            e, _ = self._engine(Path(td))
            la = {"act_needed": True, "report": "Wake act needed: retry job-3 (failed) [14:02:00 PT]",
                  "instruction": "ACT NOW: retry job-3 (failed)",
                  "action": {"kind": "retry", "target": "job-3", "why": "failed",
                             "executed": False, "ok": False}}
            p = self._prompt(e, la)
            self.assertNotIn("ACT NOW: ACT NOW:", p)
            self.assertIn("ACT NOW: retry job-3 (failed)", p)
            self.assertIn("ACT FIRST ON THIS WAKE", p)

    def test_doubled_act_now_instruction_is_normalized(self):
        with tempfile.TemporaryDirectory() as td:
            e, _ = self._engine(Path(td))
            la = {"act_needed": True, "report": "",
                  "instruction": "ACT NOW: ACT NOW: retry job-3 (failed)",
                  "action": {"kind": "retry", "target": "job-3", "why": "failed",
                             "executed": False, "ok": False}}
            p = self._prompt(e, la)
            self.assertNotIn("ACT NOW: ACT NOW:", p)
            self.assertEqual(p.count("ACT NOW: retry job-3"), 1)

    def test_section_numbers_are_unique(self):
        with tempfile.TemporaryDirectory() as td:
            e, _ = self._engine(Path(td))
            p = self._prompt(e, {})
            self.assertIn("5) WAKE PLAYBOOK", p)
            self.assertIn("6) TELL BOSS NOW", p)
            self.assertEqual(p.count("5) "), 1)
            self.assertIn("ACT FIRST ON THIS WAKE", p)


if __name__ == "__main__":
    unittest.main()
