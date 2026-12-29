# Wake Boss line delivery guard (core seam)

Reviewer note 1 asked for the code path from the wake turn's end to the chat send, and
for the required plain line to go out from code instead of depending on the hidden
turn repeating it. This folder carries the core side: a small stdlib module plus patches
that make the gateway send the wake's required Boss line once, whatever the hidden turn
replied.

## Root cause, quoted from the installed core

Installed core: `C:\hermes\payload\hermes-agent`, package `hermes_agent-1.0.6`
(read on worker host NUC2 on 2026-12-28, re-checked on NUC3 the same day, PT).

1. The wake's hidden turn is scheduled as an internal machinery turn:
   - `hermes_cli/plugins_context.py:694-697`
     `def inject_message(self, content: str, role: str = "user", *, session_key: str | None = None, origin: Mapping[str, Any] | None = None) -> bool:`
     There is NO `hidden` keyword in this core. The plugin's `ctx.inject_message(text, hidden=True)`
     raised `TypeError` and the engine recorded `delivery_failed` forever. Fixed on the plugin
     side in the same branch (`CtxHost.inject_hidden` falls back to the plain call).
   - `gateway/run_plugin_injection.py:337` (and 480, 508): plugin injection becomes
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
3. The current inbound text is NOT in `history` at the delivery seam
   (`gateway/run_turn.py:187`: `history, message_text = prepared.history, prepared.message_text`;
   `_run_agent` receives `message=message_text, history=history`; the conversation loop never
   mutates the history list). So the wake prompt is only in the turn's current `message_text`,
   and a later turn's `history` contains the old wake prompt. The guard therefore reads
   `inbound_text` (this turn's `message_text`) plus the event's `internal` flag, and never
   searches `history` (fix round 2, Sonnet 5.6 review finding 1).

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
  - `parse_wake_line(prompt)` reads the machine-readable line the wake prompt carries on
    its own line: `WAKE_BOSS_LINE: <plain line>` or `WAKE_BOSS_LINE: NONE`.
  - `apply_wake_line_guard(inbound_text, response, intentional_silence, is_internal=False)`:
    - only an internal turn whose CURRENT inbound text starts with `[WAKE ` is touched
      (a normal user message, even one that starts with `[WAKE `, is untouched);
    - wake with a required line -> returns `(line, False)`: the final chat text is exactly the
      required line once, even when the model answered `[SILENT]`, an empty string, an altered
      sentence, or the exact line followed by a marker. It replaces, never appends, so the
      line cannot be sent twice;
    - wake with no required line -> returns `("", True)`: silent, no send, even if the model
      wrote something;
    - every other turn -> returns `None`, turn untouched.
- `gateway_turn_persistence.patch`: unified diff against the installed
  `gateway/run_turn_persistence.py` (v1.0.6). Adds `inbound_text` and `is_internal` keyword
  parameters to `_hmwa_shape_agent_response` and applies the guard right after the
  response/silence normalization (after line 193, before the session_id propagation) and
  before the LOCAL settlement block, so both the messaging chat send and the local receipt
  see the guarded `(response, silent)` pair.
- `gateway_run_turn.patch`: unified diff against the installed `gateway/run_turn.py`. The
  call site at line 238 now passes `inbound_text=message_text` and
  `is_internal=bool(getattr(event, "internal", False))`.
- `gateway_run_turn_runner.patch`: unified diff against the installed
  `gateway/run_turn_runner.py`. `_setup_stream_consumer` returns no stream consumer when
  `ctx.message` is a `[WAKE ` prompt, so the hidden wake turn cannot stream text to the chat
  before the guard replaces or blanks it (Sonnet 5.6 review finding 5).
- Plugin side (same branch, `plugins/hermes-wake/wake_engine.py`): `_build_prompt` writes the
  `WAKE_BOSS_LINE:` marker line; `tests/test_wake_event_report.py::DeliveryToChatTest` runs
  the real wake prompt as `inbound_text` (prior-only history) and asserts the chat send gets
  the line exactly once for a changed state ending in `[SILENT]`, no send when unchanged, and
  a later user message untouched (`test_15`).

Notes on behaviour:
- A wake with `WAKE_BOSS_LINE: NONE` (unchanged state, or a repeated non-timer state) is
  blanked on purpose: Boss gets no message when nothing changed. Required work in the wake
  still runs before the silent reply.
- A wake with a line always sends the exact line from code; the model's own reply text is
  replaced, never merged, so an altered or silent reply cannot drop or duplicate it.

## Deploy (pending, needs Boss OK; not done by any worker)

    copy plugins/hermes-wake/{__init__.py,wake_engine.py,plugin.yaml,...} to the shared
    C:/hermes/home/plugins/hermes-wake/
    copy wake_line_guard.py to C:/hermes/payload/hermes-agent/wake_line_guard.py
    cd C:/hermes/payload/hermes-agent && patch --binary -p1 --dry-run < gateway_turn_persistence.patch
    cd C:/hermes/payload/hermes-agent && patch --binary -p1 < gateway_turn_persistence.patch
    cd C:/hermes/payload/hermes-agent && patch --binary -p1 < gateway_run_turn.patch
    cd C:/hermes/payload/hermes-agent && patch --binary -p1 < gateway_run_turn_runner.patch
    restart of the gateway is a Boss decision; no worker restarts anything.

Deploy order: copy the updated plugin BEFORE applying the core patch (or apply both
together with no gap). The old core ignores the WAKE_BOSS_LINE marker line, so wakes
still work with the new plugin installed on the old core. The reverse order is unsafe:
with the guard active and the old plugin still sending prompts without WAKE_BOSS_LINE,
parse_wake_line returns (True, "") and the guard blanks every wake until the plugin is
copied.

Rollback: reverse the three patches (`patch -R -p1`) and delete `wake_line_guard.py`; restore
the previous plugin files.

## Tests

    python -m unittest discover -s patches/hermes-agent/wake-boss-line-delivery -p "test_*.py" -v

25 stdlib tests in `test_wake_line_guard.py`, including `RealCoreSeamTests` which replays the
real seam call shape with prior-only history, the next user turn after a wake, and a
non-string (list of parts / None) inbound turn after a wake, and
`PatchedRunnerStreamSkipTests` which runs the real `gateway_run_turn_runner.patch` hunk
with a wake prompt and asserts no stream consumer is returned (plus missing/non-wake
`ctx.message` cases). `InstalledCorePatchTests` dry-runs the patch against the installed
runner when present on the host. See
`EVIDENCE-NUC2.md` (round 1) and `EVIDENCE-NUC3-ROUND2.md` (round 2) for the real outputs,
including `patch -p1` against copies of the installed modules and `py_compile` of the patched
copies.