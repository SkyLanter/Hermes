# EVIDENCE (NUC3), round 2, 2026-12-28 PT

Worker host: NUC3 (hostname checked in this job).
Branch: fix/wake-boss-line-delivery (PR #135), base merged with main dd7d5f6.
Time of run: 2026-12-28 13:00 to 13:35 PT.

## What round 2 changed (Sonnet 5.6 review findings 1, 2, 3, 5)

- Finding 1 (blocking): the guard read `history`, but at the delivery seam
  `history` is `prepared.history`, loaded BEFORE the current message
  (`gateway/run_turn.py:187`; `_run_agent(message=message_text, history=history)`;
  conversation loop never mutates history). So the wake prompt was NOT in `history`,
  and an older wake prompt in `history` could blank or replace the next real reply.
  Fix: `wake_line_guard.apply_wake_line_guard(inbound_text, response,
  intentional_silence, is_internal=False)` reads only the turn's current inbound text
  and the event's internal flag. `gateway_run_turn.patch` passes
  `inbound_text=message_text, is_internal=bool(getattr(event, "internal", False))`.
- Finding 2 (blocking): tests now model the real seam: prior-only history, current wake
  prompt as `inbound_text`, `is_internal=True`, plus a test that the next normal user
  message after a wake is untouched (`test_wake_line_guard.py` RealCoreSeamTests,
  `test_wake_event_report.py` test_15).
- Finding 3 (non-blocking, fixed): the guard requires `is_internal=True` AND the
  `[WAKE ` prefix, so a user message that starts with `[WAKE ` does not trigger it.
- Finding 4 (checked): a wake with `WAKE_BOSS_LINE: NONE` is blanked on purpose
  (unchanged state must not message Boss); the wake's required work still runs.
- Finding 5 (streaming): `gateway_run_turn_runner.patch` returns no stream consumer
  when `ctx.message` starts with `[WAKE `, so the hidden turn cannot stream text before
  the guard replaces or blanks it.

## Patch checks against copies of the installed core (C:/hermes/payload/hermes-agent)

    cp gateway/run_turn_persistence.py gateway/run_turn.py gateway/run_turn_runner.py <scr>/gateway/
    patch --binary -p1 < gateway_turn_persistence.patch   -> patching file gateway/run_turn_persistence.py
    patch --binary -p1 < gateway_run_turn.patch           -> patching file gateway/run_turn.py
    patch --binary -p1 < gateway_run_turn_runner.patch    -> patching file gateway/run_turn_runner.py
    python -m py_compile <patched files>                  -> ALL_COMPILE_OK
    python -c "import wake_line_guard ..."                -> ('it is fixed', False)

## Tests on the round 2 tree (before the round 2 commit)

    python -m unittest discover -s patches/hermes-agent/wake-boss-line-delivery -p "test_*.py"
    Ran 17 tests in 0.002s
    OK

    python -m unittest plugins.hermes-wake.tests.test_wake_event_report -v
    Ran 15 tests in 1.968s
    OK  (test_1 to test_15)

    python -m unittest discover -s plugins/hermes-wake/tests -p "test_wake*.py"
    Ran 211 tests in 35.243s
    OK (skipped=31)

    python -m unittest discover -s tests
    Ran 452 tests in 367.996s
    OK
    EXIT=0

## Repo lint and secret scan

    python .github/scripts/ci_lint.py .
    lint ok: 111 python files compiled, 10 yaml files parsed, 221 tracked files checked
    python .github/scripts/secret_scan.py
    secret scan ok: 221 tracked files, 221 text files scanned, 0 hits

## Live installed state (read-only check on this worker host NUC3, 2026-12-28 PT)

    C:/hermes/home/plugins/hermes-wake/plugin.yaml -> version: "0.2.1"
    grep -c boss_event_line C:/hermes/home/plugins/hermes-wake/wake_engine.py -> 0
    C:/hermes/payload/hermes-agent/wake_line_guard.py -> not present

So the live 2-minute wake on this host is unchanged; deployment is pending Boss's OK and is
blocked for this worker (no live Hermes edits, no gateway restart).
