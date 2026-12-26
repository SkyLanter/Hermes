# hermes-wake (staged package, NOT live)

Integrated Phase 2 staged package for the Hermes wake plugin (work W-20261225-201230-76026f).
Nothing here is installed or live: no file under C:/hermes/home or C:/hermes/payload was changed,
no vault note was created, no cron was touched. Staged on NUC3.

## What is inside

- `plugin.yaml`: manifest_version 2, kind standalone, hooks pre_llm_call, pre_gateway_dispatch,
  on_session_start, on_session_end.
- `__init__.py`: register(ctx). Loads config, builds a hidden-only sink, wires hooks (Boss message
  nudge, wake/cron self-ignore), starts a 300 s timer thread, stops on ctx.on_unload.
  Delivery is ONE path: ctx.inject_message(text, hidden=True). No post_message anywhere.
- `wake_engine.py`: host-agnostic engine.
  - 5-minute timer (interval 300 s) plus instant nudges: Boss message, orchestrator handoff file,
    new RESULTS-FOR-HERMES.md heading.
  - Smart filter: normalized snapshot diff; volatile keys ignored; no change -> suppressed
    no_change and zero sink calls; first look sets a baseline without waking.
  - Quiet hours 22:00-07:00 suppress timer wakes, except finished report and due-item exemptions.
  - Double-wake guard: one wake per 300 s window, duplicate event ids dropped forever, a
    distinct new nudge still fires in the same window, state survives restart.
  - Snapshot adapter: collector binary when present, builtin fallback otherwise (all 15 watcher
    fields present, missing sources reported not fatal).
  - Wake note adapter: strict hermes-wake/1 note via wake_note.py; missing note rebuilt clean,
    corrupt note backed up and rebuilt; wake appends a `(wake)` session block and writes atomically.
  - Prompt builder with the 4 note sections, watcher snapshot, changes, latest results.
- `wake_note.py`: strict Obsidian wake note module from piece p1s2 (NUC3), 42 tests.
- `collector/`: std-only Rust snapshot collector from piece p1s3 (NUC2), full watcher field set,
  26-row machine-checked coverage checklist, 8 Rust tests.
- `staged-diff.patch`: complete unified diff for C:/hermes/payload/hermes-agent: 11 core
  seam files (hidden flag end to end) plus every new `plugins/hermes-wake/` file (plugin
  code, collector, tests, docs). NOT applied. Applies cleanly with `patch --binary -p1`
  (dry-run and real apply verified on a shadow copy of the live tree on NUC3).
- `rollout-manifest.json` + `rollout-files.sha256`: refreshed inventory, `applied: false`.
- `tests/`: 70 plugin python unittest cases (42 note + 21 engine + 7 plugin-entry integration)
  plus test_wake_core_seam.py (core seam tests, run against a patched hermes-agent tree).

## Review round 1 fixes (Opus review)

1. staged-diff.patch now carries the plugin itself: every new plugins/hermes-wake file
   (code, collector, tests, docs) as new-file hunks.
2. inject_tui_message takes `hidden` explicitly and forwards it only when set; the TUI host
   accepts it.
3. hidden is forwarded on every gateway branch: session key, origin, keyless, local, admit.
4. inject_tui_session_message passes display_kind into _enqueue_prompt; hidden envelopes never
   merge with visible or existing text.
5. _enqueue_prompt returns dict | None; a hidden wake that returns None is logged and rejected,
   never drained as a visible turn.
6. session_auto_continue forwards display_kind only when the whole batch is exactly "hidden".
7. cli_tui_runtime_mixin reads display_kind before unwrapping .text.
8. is_machinery_display_kind covers hidden rows; callers audited and regression tests added.

## Bugs found and fixed during integration

1. First-look baseline order: the note is now read before the snapshot baseline, so a missing note
   rebuilt on prime no longer shows up as a fake "note appeared" change on the next tick.
2. Duplicate nudge inside one window returned None instead of a visible suppressed result;
   now returns `suppressed: duplicate_event` with hidden True.
3. Quiet-hours test note had a due-today todo, which legitimately exempted the quiet window;
   test fixture fixed (no due todos for the plain quiet-suppression case).
4. Note write-back self-trigger: the engine refreshes the note hash baseline after its own
   `(wake)` append so the next tick stays no_change (tested).

## Tests

From the package folder:
    python -m unittest discover -s tests -p "test_wake_*.py" -v
    cd collector && cargo test --offline

## Coverage proof

- `CHECKLIST-WATCHER.md` maps all 15 watcher fields to the collector snapshot path and the
  engine builtin snapshot key; `tests/test_wake_engine.py::test_watcher_fields_in_builtin_snapshot`
  and the Rust checklist test enforce it.
- `collector/CHECKLIST.md` (26 rows) is machine-checked by `cargo test --offline --test checklist`.

## Rollout

See `ROLLOUT-INSTALL.md`. Staged only, NOT APPLIED. Rollout needs Boss's OK.

## Signal snapshot + diff engine (wake_signals.py, replaces resultwatch.py)

`wake_signals.scan(cfg, now=None)` -> JSON wake decision (changed, wake, reason, signal_type,
summary, state_file) and persists the snapshot. CLI: `python wake_signals.py --config cfg.json`.
`wake_engine.builtin_snapshot` adds the signal state under `resultwatch`. Covers job folder
status.json and progress.md state/loop changes (`jobs_dir`), RESULTS-FOR-HERMES.md edits,
JOBS.md flags, FLEET.md devices (the Updated line and volatile counters are noise), PR state,
and limit changes. Quiet hours exempt broken changes (`quiet_exemption:broken`) as well as
finished reports and due items. Tests: 23 cases in `tests/test_wake_signals.py`.
