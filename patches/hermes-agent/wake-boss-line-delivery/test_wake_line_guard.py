"""Regression tests for the wake Boss line delivery guard.

Run: python -m unittest discover -s patches/hermes-agent/wake-boss-line-delivery -p "test_*.py" -v
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import wake_line_guard as g  # noqa: E402


def wake_prompt(line):
    marker = line if line is not None else "NONE"
    return ("[WAKE hidden timer 20:00 PT]\n"
            "5) TELL BOSS NOW\n"
            f"WAKE_BOSS_LINE: {marker}\n"
            "- Required plain line: " + (line or "") + "\n")


class ParseTests(unittest.TestCase):
    def test_parse_required_line(self):
        self.assertEqual(g.parse_wake_line(wake_prompt("a pull request went through")),
                         (True, "a pull request went through"))

    def test_parse_none_line(self):
        self.assertEqual(g.parse_wake_line(wake_prompt(None)), (True, ""))
        self.assertEqual(g.parse_wake_line("[WAKE hidden timer]\nno marker\n"), (True, ""))

    def test_non_wake_prompt_not_parsed(self):
        self.assertEqual(g.parse_wake_line("hello boss"), (False, ""))
        self.assertEqual(g.parse_wake_line(None), (False, ""))
        self.assertEqual(g.parse_wake_line("tell me about WAKE_BOSS_LINE: x"), (False, ""))

    def test_history_finds_last_user_prompt(self):
        hist = [{"role": "user", "content": "hi"},
                {"role": "assistant", "content": "hello"},
                {"role": "user", "content": wake_prompt("something went wrong")}]
        self.assertTrue(g.wake_prompt_from_history(hist).startswith("[WAKE "))
        self.assertIsNone(g.wake_prompt_from_history([{"role": "user", "content": "hi"}]))
        self.assertIsNone(g.wake_prompt_from_history([]))


class DeliveryGuardTests(unittest.TestCase):
    def test_changed_state_silence_marker_still_sends_line_once(self):
        """The model ends the wake turn with [SILENT]: the chat send gets the line once."""
        prompt = wake_prompt("a pull request went through")
        sends = []

        def deliver(history, response, intentional_silence):
            verdict = g.apply_wake_line_guard(history, response, intentional_silence)
            if verdict is None:
                out_response, out_silent = response, intentional_silence
            else:
                out_response, out_silent = verdict
            if not out_silent and out_response:
                sends.append(out_response)

        deliver([{"role": "user", "content": prompt}], "[SILENT]", True)
        self.assertEqual(sends, ["a pull request went through"])

    def test_altered_reply_is_replaced_by_required_line(self):
        verdict = g.apply_wake_line_guard(
            [{"role": "user", "content": wake_prompt("it is fixed")}],
            "Done, all better now!", False)
        self.assertEqual(verdict, ("it is fixed", False))

    def test_exact_line_is_delivered_once_not_twice(self):
        prompt = wake_prompt("a pull request went through")
        verdict = g.apply_wake_line_guard(
            [{"role": "user", "content": prompt}],
            "a pull request went through", False)
        self.assertEqual(verdict, ("a pull request went through", False))
        # the guard replaces, it never appends, so there is one line and one send
        self.assertEqual(verdict[0].count("a pull request went through"), 1)

    def test_exact_line_followed_by_silence_marker_is_one_line(self):
        verdict = g.apply_wake_line_guard(
            [{"role": "user", "content": wake_prompt("it is fixed")}],
            "it is fixed\n\n[SILENT]", False)
        self.assertEqual(verdict, ("it is fixed", False))

    def test_unchanged_state_no_line_sends_nothing(self):
        verdict = g.apply_wake_line_guard(
            [{"role": "user", "content": wake_prompt(None)}],
            "a pull request went through", False)
        self.assertEqual(verdict, ("", True))

    def test_unchanged_state_no_line_even_when_model_is_silent(self):
        verdict = g.apply_wake_line_guard(
            [{"role": "user", "content": wake_prompt(None)}], "[SILENT]", True)
        self.assertEqual(verdict, ("", True))

    def test_non_wake_turn_untouched(self):
        self.assertIsNone(g.apply_wake_line_guard(
            [{"role": "user", "content": "normal boss message"}], "reply", False))

    def test_two_different_changed_wakes_each_get_their_own_line(self):
        h1 = [{"role": "user", "content": wake_prompt("a pull request went through")}]
        h2 = [{"role": "user", "content": wake_prompt("something went wrong")}]
        self.assertEqual(g.apply_wake_line_guard(h1, "[SILENT]", True)[0],
                         "a pull request went through")
        self.assertEqual(g.apply_wake_line_guard(h2, "[SILENT]", True)[0],
                         "something went wrong")


if __name__ == "__main__":
    unittest.main()
