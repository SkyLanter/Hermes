"""Delivery guard for hidden wake turns: send the required Boss line from code.

The hermes-wake plugin injects a hidden prompt that carries a machine-readable line on its
own line:

    WAKE_BOSS_LINE: <one short plain line>

or ``WAKE_BOSS_LINE: NONE`` when this wake has no Boss line (unchanged state).

Before this guard the only path to Boss was the hidden turn's own reply text, which is
dropped by the gateway whenever the model answers with the silence marker (``[SILENT]``,
``SILENT``, ``NO_REPLY``, ``NO REPLY``): gateway/response_filters.py
``is_intentional_silence_response`` matches it and
``run_turn_persistence.py::_hmwa_shape_agent_response`` blanks the response for an
internal (machinery) turn, so nothing is delivered.

``apply_wake_line_guard`` is called from that same delivery seam, after silence/response
normalization and before the response leaves for the chat. It reads the CURRENT inbound
text of the turn (``prepared.message_text``) and the event's internal flag. It must NOT
look at ``history``: at this seam ``history`` is the transcript from BEFORE the current
message, so the wake prompt is not in it, and the last user entry in it can be an old
wake prompt from an earlier turn.

- an internal turn whose current inbound text starts with the wake prefix and carries a
  required line always yields exactly that line, whatever the model wrote (silent marker,
  empty, altered, or the exact line): the line goes out once and never twice;
- an internal wake turn with NO required line yields no response and is marked silent: no
  send;
- any other turn (not internal, or not a wake prompt) is returned as ``None``: untouched.

Stdlib only, no imports from the rest of the core, so it can be copied next to
``hermes_dir_acl.py`` at the hermes-agent root.
"""
from __future__ import annotations

WAKE_PROMPT_PREFIX = "[WAKE "
BOSS_LINE_TAG = "WAKE_BOSS_LINE:"
BOSS_LINE_NONE = "NONE"
MAX_LINE_CHARS = 240
SILENCE_MARKERS = frozenset({"[SILENT]", "SILENT", "NO_REPLY", "NO REPLY"})


def parse_wake_line(prompt):
    """Return ``(is_wake, required_line)`` parsed from a wake prompt.

    ``required_line`` is ``""`` for a wake with no Boss line (marker missing or NONE).
    Non-wake prompts return ``(False, "")``.
    """
    if not isinstance(prompt, str) or not prompt.lstrip().startswith(WAKE_PROMPT_PREFIX):
        return False, ""
    for raw in prompt.splitlines():
        s = raw.strip()
        if s.startswith(BOSS_LINE_TAG):
            val = s[len(BOSS_LINE_TAG):].strip()
            if not val or val.upper() == BOSS_LINE_NONE:
                return True, ""
            return True, val[:MAX_LINE_CHARS]
    return True, ""


def apply_wake_line_guard(inbound_text, response, intentional_silence, is_internal=False):
    """Return ``(response, intentional_silence)`` for a wake turn, else None (untouched).

    ``inbound_text`` is the CURRENT turn's inbound message text (whole text or first text
    part), and ``is_internal`` is the gateway event's internal/machinery flag. Only an
    internal turn whose inbound text starts with the wake prefix is touched.

    With a required line the final chat text is exactly that line and the turn is not
    silent, even when the model replied with a silence marker, an empty string or a
    different sentence. With no required line the turn is silent and sends nothing.
    """
    if not is_internal:
        return None
    is_wake, line = parse_wake_line(inbound_text)
    if not is_wake:
        return None
    if line:
        return line, False
    return "", True
