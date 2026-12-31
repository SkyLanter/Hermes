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

## Main chat turn path speed (PR speed/wake-turn-path, staged only)

Measured on NUC3 with a 1000-folder results fixture, a 96 KB RESULTS-FOR-HERMES.md and the real
shared jobs folder (1069 folders); medians, best of 3 runs, `bench_turn_path.py`.

- Startup: `register()` no longer blocks on the baseline. `prime()` (wake note, collector
  subprocess with its network `gh` call, snapshot) now runs on the first pass of the wake loop
  thread, after the hooks are registered. The cheap nudge baseline (inbox listing and RESULTS
  headings) is still captured synchronously in `register()` through `prime_nudges()`, so a
  handoff that arrives while the background prime runs still fires on a later poll. On a quiet
  host ready time went 38.9 ms to 1.0 ms (builtin) and 863.8 ms to 1.7 ms (collector
  configured, where the collector takes about 0.9 s). `register()` still does the two small
  I/O reads in `prime_nudges()` (inbox directory scan and RESULTS headings scan); that is not
  free: 14.3 ms median on the bench fixture (min 1.5 ms), measured on a loaded host.
- If `prime_nudges()` raises in `register()`, the error is stored on the engine
  (`nudge_prime_error`) and `prime()` re-primes the nudge source and returns
  `nudge_prime_fallback: true` plus the error, so that fallback is never silent (tested in
  `tests/test_wake_speed.py`).
- Snapshot: each shared file is read once (device status fed both devices and router, RESULTS
  fed manager_results and results_head), and latest result lookups use one scandir pass plus
  tail-only result.md reads. builtin_snapshot 34.1 ms to 7.7 ms, latest results 29.0 ms to
  4.8 ms, prime 39.9 ms to 12.7 ms.
- Nudge poll (every 2 s in the main chat process): RESULTS headings are cached on
  (mtime_ns, size) and read once when the file changes. 3.11 ms to 0.50 ms per poll.
- A thread pool over independent reads was tried and rejected: 11.3 ms vs 7.7 ms sequential.
- `tests/test_wake_speed.py` covers startup, the nudge baseline surviving the background
  prime, the visible `prime_nudges()` failure fallback, read counts, tail-read parity with
  `_read_text`, latest-results parity and full snapshot parity against the pre-change reference.
- `bench_turn_path.py` has no import-time side effects (argv parsing and package imports run
  only from `main()`), so importing it never runs the benchmark or touches the fixture.

## Tests

From the package folder:
    python -m unittest discover -s tests -p "test_wake_*.py" -v
    cd collector && cargo test --offline
    python bench_turn_path.py out.json [collector.exe] [package_dir]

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
finished reports and due items. Tests: 42 cases in `tests/test_wake_signals.py`.

## Wake progress reporting to Boss without being asked

The wake is event-driven: it tells Boss one short plain line only when the state changed since
the last wake (a new problem, a fix started, something fixed, or an open PR reviewed, merged or
blocked). When nothing changed the timer path is suppressed as `no_change` and nothing is sent.
Why the old wake never reached the chat: its prompt told the turn to reply `[SILENT]` when it
felt nothing was worth telling, and the gateway drops machinery turns that end with that silence
token. The fix in code forbids the silence token, embeds the exact required plain line in the
prompt and meta (`boss_line`), and returns `suppressed: repeat_state` when the persisted
`last_report_marker` matches the last delivered state, so a repeated state stays silent across
restarts. Repeat suppression applies only to timer state wakes; nudge and restart wakes are
keyed by their own event id and always fire. Event lines come from a fixed phrase table
(`boss_event_line`), never raw report text, so ids, paths, costs and token counts cannot leak.
The phrases are: "something went wrong" for a problem or failed step, "I am fixing it" for a
fix started, "it is fixed", "a pull request was reviewed", "a pull request went through" (only
the word merged), "a pull request is blocked". Only finished outcomes count, so "needs",
"pending", "requested" and "will be" lines stay empty. Job handoff and result nudges produce no
Boss event line and the prompt then allows an [SILENT] reply. The repeat marker also hashes the
normalized snapshot, so two different states that share the same change text both fire. When
more than three phrases apply, failures and fixes are kept first. Tests:
`tests/test_wake_event_report.py`
(changed state emits the plain line, unchanged state emits nothing, marker persistence, no
leaks, distinct nudge events both fire) and `tests/test_wake_progress.py`.

Every fired wake still must tell Boss something, even when he did not ask:
- the wake prompt names the progress point and requires the reply to open with ONE short plain
  line about what changed or what the wake did (a merge, a verdict, a block, queue movement),
  with no ids, paths, costs or lists. It also forbids `[SILENT]` on that turn, so the hidden
  wake turn cannot end on the silence token the gateway drops for machinery turns.
- a refused or dropped sink no longer consumes the wake: `_fire` leaves the baseline and the
  nudge event pending (keeping the event's original kind), returns `suppressed: delivery_failed`
  with `delivery_error` and `retry_in`, and retries with a doubling backoff from
  `delivery_retry_seconds` (60 s, 120 s, 240 s, capped at 900 s). `CtxHost` records
  `last_error` and `refused` when a core lacks the hidden seam instead of treating the wake as
  delivered.
- `tests/test_wake_progress.py` is a contract test: its simulated wake turn reads the
  progress point from the prompt and echoes it, and the test asserts the prompt requires one
  plain line, forbids `[SILENT]` on that turn, and emits the line.

## Nudge poll cache caveat

The RESULTS headings cache in `FileNudgeSource` keys on `(mtime_ns, size)`. A same-length
rewrite that lands inside one filesystem timestamp tick could be missed; the inbox scan is
deliberately not cached so a new handoff always fires on the next poll.

## 2-minute wake acts on every wake (wake_act.py)

Every 2-minute timer tick runs `wake_act.WakeActor.tick(snapshot, note, now)` (enabled by
`wake_act_every_wake: true`, the plugin default in `__init__.py` and `settings.yaml`):

1. Reads the wake playbook (`wake_playbook`, default
   `C:/Users/skyla/Documents/HermesVault/03-NOTES/HERMES-WAKE-PLAYBOOK.md`, then
   `01-RULES/PROACTIVE-PLAYBOOK.md`); its excerpt goes in the hidden wake prompt.
2. Checks results (`RESULTS-FOR-HERMES.md` section states), the board (`JOBS.md` rows) and
   the queue (router queued count, waiting inbox handoffs, `resultwatch` job dir states).
3. Picks ONE next real action by priority: fix a down gateway, relaunch a blocked or stuck
   job, retry a failed job, fix a blocked board row, dispatch queued or waiting work, or
   start the next open todo when nothing is busy.
4. Runs the wired executor (`wake_act`, falling back to `hyper_act`), or returns an
   `ACT NOW` instruction for the hidden wake turn to perform when no executor is wired.
   The wake prompt says: act first, then message Boss ONE short plain line only on a real
   event; otherwise reply `[SILENT]`.

Silence rule: no candidate, a handled candidate whose condition still holds, or a failed
executor call leaves the tick suppressed (`no_change`, zero sink calls) and sends Boss no
message. A handled candidate is forgotten once its condition clears. A failing executor is
retried with backoff and, after 3 tries, reported once and skipped so lower-priority work
still runs. A no-executor action is marked handled only after the wake is delivered. Board
rows that need Boss are never acted on, and statuses match on whole words. The playbook
falls back to the default vault playbooks when the configured file is missing. Tests:
`tests/test_wake_act_every_wake.py` (9 cases: playbook read, results/board/queue checks,
each action kind, action-on-wake then silence when unchanged, instruction without executor,
delivery retry then handled, failed executor stays silent, no double report with
HyperProactive, plugin defaults are 120 s with act-every-wake on) and
`tests/test_wake_act_handled.py` (13 cases: handled retention, playbook fallback,
router-queue dispatch, Needs Boss and whole-word board match, busy from board/results,
executor backoff and report-once, confirm-delivered).
