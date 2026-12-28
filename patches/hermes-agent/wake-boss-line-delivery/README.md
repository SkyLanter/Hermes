# Wake Boss line delivery guard (core seam)

Reviewer note 1 asked for the code path from the wake turn's end to the chat send, and
for the required plain line to go out from code instead of depending on the hidden
turn repeating it. This folder carries the core side: a small stdlib module plus a patch
that makes the gateway send the wake's required Boss line once, whatever the hidden turn
replied.

## Root cause, quoted from the installed core

Installed core: `C:\hermes\payload\hermes-agent`, package `hermes_agent-1.0.6`
(read on this worker host NUC2 on 2026-12-28, PT).

1. The wake's hidden turn is scheduled as an internal machinery turn:
   - `hermes_cli/plugins_context.py:694-697`
     `def inject_message(self, content: str, role: str = "user", *, session_key: str | None = None, origin: Mapping[str, Any] | None = None) -> bool:`
     There is NO `hidden` keyword in this core. The plugin's `ctx.inject_message(text, hidden=True)`
     raised `TypeError` and the engine recorded `delivery_failed` forever. Fixed on the plugin
     side in the same branch (`CtxHost.inject_hidden` falls back to the plain call).
   - `gateway/run_plugin_injection.py:336-337` (and 479, 507): plugin injection becomes
     `MessageEvent(text=content, message_type=MessageType.TEXT, source=source, internal=True, ...)`.
2. A machinery turn's silence marker drops the reply before chat send:
   - `gateway/response_filters.py:35-44`: `LIVE_GATEWAY_SILENT_MARKERS = frozenset({"[SILENT]", "SILENT", "NO_REPLY", "NO REPLY", ...})`
   - `gateway/response_filters.py:133`: `def is_intentional_silence_response(response)` matches
     an exact whole-response marker (or its own first/last line) against that set.
   - `gateway/response_filters.py:381-388` and `391-404`: `silence_allowed` returns True for a
     `MACHINERY_DISPLAY_KINDS` turn (or `reply_expected is False`).
   - `gateway/run_turn_persistence.py:121`:
     `_intentional_silence = self._is_intentional_silence(agent_result, response)`
   - `gateway/run_turn_persistence.py:136-144`: an intentional silence that is allowed leaves
     `_intentional_silence = True`; `gateway/run_turn_persistence.py:187-193` blanks the
     response (`if not _intentional_silence:` is skipped) so nothing is delivered.
   - `gateway/run_turn_persistence.py:188`: `response = strip_trailing_silence_marker(response)`
     only runs when the turn is NOT silent, so a bare marker stays empty and a text ending in
     `[SILENT]` is trimmed only when the turn was classified as speaking.

Other conditions that discard machinery-turn output in this core:
- `gateway/run_turn_persistence.py:145-153`: a silence marker on a turn where silence is NOT
  allowed is replaced by the "unexpected silence" notice instead of the reply.
- `gateway/response_filters.py:149-158` `strip_trailing_silence_marker`: a marker on its own
  closing line is cut off a real reply.
- `gateway/run_turn_persistence.py:164-176`: empty or failed turns are normalized to the
  empty-response text (or dropped for bot peers).
- `agent/turn_empty_response.py:35,263`: machinery turns that add no text persist `[SILENT]`
  and exit with `notification_no_reply`.

## Fix

- `wake_line_guard.py` (new module, copy to `<hermes-agent>/wake_line_guard.py`, next to
  `hermes_dir_acl.py`): stdlib only.
  - `parse_wake_line(prompt)` reads the machine-readable line the wake prompt now carries on
    its own line: `WAKE_BOSS_LINE: <plain line>` or `WAKE_BOSS_LINE: NONE`.
  - `wake_prompt_from_history(history)` finds the wake prompt in the turn history by the
    `[WAKE ` prefix, so non-wake turns are never touched.
  - `apply_wake_line_guard(history, response, intentional_silence)`:
    - wake with a required line -> returns `(line, False)`: the final chat text is exactly the
      required line once, even when the model answered `[SILENT]`, an empty string, an altered
      sentence, or the exact line followed by a marker. It replaces, never appends, so the
      line cannot be sent twice.
    - wake with no required line -> returns `("", True)`: silent, no send, even if the model
      wrote something.
    - non-wake turn -> returns `None`, turn untouched.
- `gateway_turn_persistence.patch`: unified diff against the installed
  `gateway/run_turn_persistence.py` (v1.0.6), applied at the delivery seam in
  `_hmwa_shape_agent_response` right after the response/silence normalization (after line 193,
  before the session_id propagation), and before the LOCAL settlement block, so both the
  messaging chat send and the local receipt see the guarded `(response, silent)` pair:

      from wake_line_guard import apply_wake_line_guard
      _wake_verdict = apply_wake_line_guard(history, response, _intentional_silence)
      if _wake_verdict is not None:
          response, _intentional_silence = _wake_verdict

- Plugin side (same branch, `plugins/hermes-wake/wake_engine.py`): `_build_prompt` writes the
  `WAKE_BOSS_LINE:` marker line; `tests/test_wake_event_report.py::DeliveryToChatTest` runs the
  real wake prompt through the guard and asserts the chat send gets the line exactly once for
  a changed state ending in `[SILENT]`, and no send when unchanged.

## Deploy (pending, needs Boss OK; not done by this worker)

    copy wake_line_guard.py to C:/hermes/payload/hermes-agent/wake_line_guard.py
    cd C:/hermes/payload/hermes-agent && patch --binary -p1 --dry-run < gateway_turn_persistence.patch
    cd C:/hermes/payload/hermes-agent && patch --binary -p1 < gateway_turn_persistence.patch
    copy plugins/hermes-wake/{__init__.py,wake_engine.py,plugin.yaml,...} to the shared
    C:/hermes/home/plugins/hermes-wake/
    restart of the gateway is a Boss decision; this worker never restarts anything.

Rollback: reverse the patch and delete `wake_line_guard.py`; restore the previous plugin files.

## Tests

    python -m unittest discover -s patches/hermes-agent/wake-boss-line-delivery -p "test_*.py" -v

12 stdlib tests in `test_wake_line_guard.py`; see `EVIDENCE-NUC2.md` for the real outputs,
including `patch --dry-run` against a copy of the installed module and `py_compile` of the
patched copy.
