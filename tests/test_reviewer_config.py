#!/usr/bin/env python3
"""Real-config agreement test: orchestrator/reviewer.json slot models match the gate pins.

Run from the repo root:
    python -m unittest discover -s tests -p "test_reviewer_config.py" -v

The live loop reads orchestrator/reviewer.json. Its deepseek slot must use the DeepSeek
1214 model and its second slot (key "opus") must use claude-sonnet-5-6, matching
report_review_order.MODELS so the gate accepts both verdicts.
"""
import json
import sys
import unittest
from pathlib import Path

ORCH = Path(__file__).resolve().parents[1] / "orchestrator"
if str(ORCH) not in sys.path:
    sys.path.insert(0, str(ORCH))

import report_review_order as rro  # noqa: E402
import pr_review_loop as loop  # noqa: E402


def _slot_key(entry):
    name = str(entry.get("name") or "").lower()
    if "deepseek" in name:
        return "deepseek"
    if "opus" in name or "claude" in name or "sonnet" in name:
        return "opus"
    return None


class RealReviewerConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ORCH / "reviewer.json"
        cls.path = path
        cls.data = json.loads(path.read_text(encoding="utf-8"))
        cls.slots = {}
        for entry in cls.data.get("reviewers") or []:
            key = _slot_key(entry)
            if key is not None:
                cls.slots[key] = entry

    def test_both_slots_present(self):
        self.assertEqual(sorted(self.slots), ["deepseek", "opus"],
                         f"reviewer.json slots: {sorted(self.slots)}")

    def test_slot_models_are_known_to_the_gate(self):
        known = set(rro.MODELS.values())
        for key, entry in self.slots.items():
            model = str(entry.get("model") or "").strip().lower()
            self.assertIn(model, known,
                          f"{key} slot model {model!r} is not in rro.MODELS {sorted(known)}")

    def test_second_slot_model_is_sonnet_5_6(self):
        second = self.slots["opus"]
        model = str(second.get("model") or "").strip().lower()
        self.assertEqual(model, "claude-sonnet-5-6")
        self.assertEqual(model, rro.MODELS[rro.SONNET])

    def test_slot_models_match_gate_reviewer_keys(self):
        for key, entry in self.slots.items():
            gate_key = loop.GATE_REVIEWERS[key]
            model = str(entry.get("model") or "").strip().lower()
            self.assertEqual(model, rro.MODELS[gate_key],
                             f"{key} slot model must match gate key {gate_key}")

    def test_second_slot_key_maps_to_sonnet(self):
        self.assertEqual(loop.GATE_REVIEWERS["opus"], rro.SONNET)
        self.assertEqual(loop.GATE_REVIEWERS["deepseek"], rro.DEEPSEEK)


if __name__ == "__main__":
    unittest.main()
