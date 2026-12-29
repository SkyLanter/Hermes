"""Regression tests for the wake Boss line delivery guard.

Run: python -m unittest discover -s patches/hermes-agent/wake-boss-line-delivery -p "test_*.py" -v
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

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


# At the real delivery seam ``history`` is the transcript from BEFORE the current message,
# so the wake prompt is in ``inbound_text`` only and never in ``history``.
PRIOR_HISTORY = [
    {"role": "user", "content": "hi"},
    {"role": "assistant", "content": "hello"},
]
OLD_WAKE_ENDED_HISTORY = PRIOR_HISTORY + [
    {"role": "user", "content": wake_prompt("something went wrong")},
    {"role": "assistant", "content": "something went wrong"},
]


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


class DeliveryGuardTests(unittest.TestCase):
    def test_changed_state_silence_marker_still_sends_line_once(self):
        """Model ends the wake turn with [SILENT]: the chat send gets the line once."""
        prompt = wake_prompt("a pull request went through")
        sends = []

        def deliver(inbound_text, response, intentional_silence, is_internal=True):
            verdict = g.apply_wake_line_guard(inbound_text, response, intentional_silence,
                                              is_internal=is_internal)
            if verdict is None:
                out_response, out_silent = response, intentional_silence
            else:
                out_response, out_silent = verdict
            if not out_silent and out_response:
                sends.append(out_response)

        deliver(prompt, "[SILENT]", True)
        self.assertEqual(sends, ["a pull request went through"])
        self.assertEqual(len(sends), 1)

    def test_changed_state_with_prior_only_history_still_sends_line(self):
        """Reproduces the real seam: history has no wake prompt, only inbound_text does."""
        verdict = g.apply_wake_line_guard(
            wake_prompt("a pull request went through"), "[SILENT]", True, is_internal=True)
        self.assertEqual(verdict, ("a pull request went through", False))
        # history is not consulted at all, so a prior-only history cannot stop the line
        self.assertFalse(any("WAKE " in str(m.get("content")) for m in PRIOR_HISTORY))

    def test_altered_reply_is_replaced_by_required_line(self):
        verdict = g.apply_wake_line_guard(
            wake_prompt("it is fixed"), "Done, all better now!", False, is_internal=True)
        self.assertEqual(verdict, ("it is fixed", False))

    def test_exact_line_is_delivered_once_not_twice(self):
        verdict = g.apply_wake_line_guard(
            wake_prompt("a pull request went through"), "a pull request went through", False,
            is_internal=True)
        self.assertEqual(verdict, ("a pull request went through", False))
        # the guard replaces, it never appends, so there is one line and one send
        self.assertEqual(verdict[0].count("a pull request went through"), 1)

    def test_exact_line_followed_by_silence_marker_is_one_line(self):
        verdict = g.apply_wake_line_guard(
            wake_prompt("it is fixed"), "it is fixed\n\n[SILENT]", False, is_internal=True)
        self.assertEqual(verdict, ("it is fixed", False))

    def test_unchanged_state_no_line_sends_nothing(self):
        verdict = g.apply_wake_line_guard(
            wake_prompt(None), "a pull request went through", False, is_internal=True)
        self.assertEqual(verdict, ("", True))

    def test_unchanged_state_no_line_even_when_model_is_silent(self):
        verdict = g.apply_wake_line_guard(
            wake_prompt(None), "[SILENT]", True, is_internal=True)
        self.assertEqual(verdict, ("", True))

    def test_normal_boss_message_is_untouched(self):
        self.assertIsNone(g.apply_wake_line_guard(
            "normal boss message", "reply", False, is_internal=False))

    def test_normal_message_after_a_wake_is_untouched(self):
        """The prior wake prompt in history must never blank or replace a later real reply."""
        self.assertIsNone(g.apply_wake_line_guard(
            "hey what is the status?", "all good", False, is_internal=False))
        # even if such a turn were internal, its inbound text is not a wake prompt
        self.assertIsNone(g.apply_wake_line_guard(
            "hey what is the status?", "all good", False, is_internal=True))

    def test_wake_looking_text_from_a_non_internal_turn_is_untouched(self):
        """A user message that starts with [WAKE must not trigger the guard."""
        self.assertIsNone(g.apply_wake_line_guard(
            wake_prompt("a pull request went through"), "minimal reply", False, is_internal=False))

    def test_non_string_inbound_content_is_untouched(self):
        """Image/attachment turn (list of parts) or None inbound text must never be guarded."""
        parts = [{"type": "text", "text": "what is this?"},
                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
        for inbound in (parts, None, [{"type": "text", "text": "hi"}], ""):
            self.assertIsNone(g.apply_wake_line_guard(inbound, "that is a cat", False,
                                                      is_internal=True))
            self.assertIsNone(g.apply_wake_line_guard(inbound, "that is a cat", False,
                                                      is_internal=False))
        self.assertIsNone(g.apply_wake_line_guard("", "reply", False, is_internal=True))

    def test_two_different_changed_wakes_each_get_their_own_line(self):
        self.assertEqual(
            g.apply_wake_line_guard(wake_prompt("a pull request went through"), "[SILENT]", True,
                                    is_internal=True)[0],
            "a pull request went through")
        self.assertEqual(
            g.apply_wake_line_guard(wake_prompt("something went wrong"), "[SILENT]", True,
                                    is_internal=True)[0],
            "something went wrong")


class RealCoreSeamTests(unittest.TestCase):
    """Replay the exact call shape in gateway/run_turn.py + run_turn_persistence.py."""

    def _shape(self, inbound_text, history, model_reply, silent, is_internal=True):
        response, response_silent = model_reply, silent
        verdict = g.apply_wake_line_guard(inbound_text, response, response_silent,
                                          is_internal=is_internal)
        if verdict is not None:
            response, response_silent = verdict
        return response, response_silent

    def test_changed_wake_turn_sends_once_with_prior_history(self):
        response, silent = self._shape(wake_prompt("it is fixed"), PRIOR_HISTORY,
                                       "[SILENT]", True)
        self.assertEqual((response, silent), ("it is fixed", False))

    def test_unchanged_wake_turn_is_silent(self):
        response, silent = self._shape(wake_prompt(None), PRIOR_HISTORY,
                                       "a pull request went through", False)
        self.assertEqual((response, silent), ("", True))

    def test_next_user_turn_after_a_wake_is_untouched(self):
        response, silent = self._shape("what happened?", OLD_WAKE_ENDED_HISTORY,
                                       "here is the status", False, is_internal=False)
        self.assertEqual((response, silent), ("here is the status", False))

    def test_picture_turn_after_a_wake_is_untouched(self):
        """Newest user message with list parts must not be blanked or rewritten from history."""
        parts = [{"type": "text", "text": "what is in this picture?"},
                 {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
        response, silent = self._shape(parts, OLD_WAKE_ENDED_HISTORY,
                                       "that is a screenshot", False, is_internal=True)
        self.assertEqual((response, silent), ("that is a screenshot", False))
        response, silent = self._shape(None, OLD_WAKE_ENDED_HISTORY,
                                       "reply text", False, is_internal=True)
        self.assertEqual((response, silent), ("reply text", False))


def _patched_runner_method_source():
    """Build a runnable _setup_stream_consumer from gateway_run_turn_runner.patch itself.

    Parses the unified diff hunk, takes the post-image lines (context + added), and wraps
    them in a minimal TurnRunner-like method. After the hunk it raises _ReachedStreamSetup
    so a test can prove the wake early-return was NOT taken.
    """
    patch_text = (HERE / "gateway_run_turn_runner.patch").read_text(encoding="utf-8")
    post = []
    in_hunk = False
    for line in patch_text.splitlines():
        if line.startswith("@@"):
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            post.append(line[1:])
        elif line.startswith(" "):
            post.append(line[1:])
        elif line.startswith("-"):
            continue
    assert post, "gateway_run_turn_runner.patch hunk had no post-image lines"
    body = "\n".join(post)
    src = (
        "class _ReachedStreamSetup(Exception):\n"
        "    pass\n"
        "class _FakeTurnRunner:\n"
        "    def __init__(self, ctx):\n"
        "        self._ctx = ctx\n"
        "    def _setup_stream_consumer(self, platform_key):\n"
        "        ctx = self._ctx\n"
        + body + "\n"
        "        raise _ReachedStreamSetup()\n"
    )
    ns = {}
    exec(compile(src, "gateway_run_turn_runner.patch", "exec"), ns)
    return ns["_FakeTurnRunner"], ns["_ReachedStreamSetup"]


class PatchedRunnerStreamSkipTests(unittest.TestCase):
    """Exercise the real gateway_run_turn_runner.patch hunk (Sonnet 5.6 finding 5)."""

    def setUp(self):
        self.Runner, self.Reached = _patched_runner_method_source()

    def _ctx(self, **attrs):
        return types.SimpleNamespace(mute_notification_reply=False, **attrs)

    def test_wake_prompt_returns_no_stream_consumer(self):
        """A wake prompt must not create a stream consumer, so nothing streams to chat."""
        ctx = self._ctx(message=wake_prompt("a pull request went through"))
        # gateway.stream_consumer set to None makes any import attempt raise ImportError.
        with mock.patch.dict(sys.modules, {"gateway.stream_consumer": None}):
            result = self.Runner(ctx)._setup_stream_consumer("slack")
        self.assertEqual(result, (None, None, None, False))

    def test_wake_prompt_with_leading_whitespace_returns_no_stream_consumer(self):
        ctx = self._ctx(message="\n  [WAKE hidden timer 20:00 PT]\nWAKE_BOSS_LINE: NONE\n")
        self.assertEqual(self.Runner(ctx)._setup_stream_consumer("slack"),
                         (None, None, None, False))

    def test_missing_message_attribute_does_not_skip_streaming(self):
        """getattr default: a ctx without .message is not a wake and keeps normal streaming."""
        ctx = self._ctx()
        with self.assertRaises(self.Reached):
            self.Runner(ctx)._setup_stream_consumer("slack")

    def test_non_wake_message_does_not_skip_streaming(self):
        for message in ("hello boss", "", None, ["[WAKE hidden]"], "[WAKEUP] timer"):
            with self.subTest(message=message):
                ctx = self._ctx(message=message)
                with self.assertRaises(self.Reached):
                    self.Runner(ctx)._setup_stream_consumer("slack")

    def test_voice_silent_still_returns_no_stream_consumer(self):
        ctx = self._ctx(message="hello boss", voice_consult_silent=True)
        self.assertEqual(self.Runner(ctx)._setup_stream_consumer("slack"),
                         (None, None, None, False))


INSTALLED_RUNNER = Path("C:/hermes/payload/hermes-agent/gateway/run_turn_runner.py")


@unittest.skipUnless(INSTALLED_RUNNER.is_file() and shutil.which("patch"),
                     "installed core or patch tool not present on this host")
class InstalledCorePatchTests(unittest.TestCase):
    def test_patch_applies_cleanly_to_installed_runner(self):
        with tempfile.TemporaryDirectory() as td:
            dst = Path(td) / "gateway" / "run_turn_runner.py"
            dst.parent.mkdir(parents=True)
            shutil.copyfile(INSTALLED_RUNNER, dst)
            proc = subprocess.run(
                ["patch", "--binary", "-p1", "--dry-run", "-i",
                 str(HERE / "gateway_run_turn_runner.patch")],
                cwd=td, capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)


if __name__ == "__main__":
    unittest.main()
