# Smart triage layer for hermes-wake (wake_triage.py)

Additive layer in front of the wake decision. It makes the wake smarter so it
saves tokens: wake only for meaningful changes, merge several changes into one
wake, drop repeats for 24 hours, respect quiet hours, and stay silent on trivia.

Nothing in `wake_engine.py` is edited. The layer is a new module and is attached
to an engine instance with `wake_triage.wrap_engine(engine)` (opt-in; staged,
NOT live). It is designed to sit next to the in-flight `wake_signals.py` piece.

## What wakes and what stays silent

Meaningful (from `classify`):
- failures: job failed, device offline, blocked, broken, error (severity 3, urgent)
- job state transitions: queued -> running, running -> done, open -> merged (severity 2)
- milestones: progress crossing 25, 50, 75 or 100 percent (severity 2)
- deadlines: a due item or a low quota, urgent when due within an hour or quota <= 10%
- direct: handoff, result, restart, Boss message, quiet-hour exemptions

Trivia (never wakes, counted in `stats["trivia"]`): heartbeats, timestamps, sha256
or byte churn, unchanged polls, state refresh with no state change, progress jitter
below a milestone, router queue jitter, unknown kinds unless `force=True`.

## Behaviors

- coalesce: accepted events are buffered for `coalesce_seconds` (default 90) and
  delivered as ONE wake carrying every change. An urgent event (severity >= 3)
  flushes the buffer at once, still as one merged wake.
- dedupe_24h: a signature (category + key + target) that was delivered in a wake
  within the last 24 hours is suppressed, unless the severity goes up (escalation)
  or `force=True`. The window is stamped when the wake is delivered, so a buffered
  or dropped event never poisons it, and repeats do not extend the window. The
  dedupe rule and its memory are owned by the job report gate
  (`helpers/job_report_gate.py`, `ReportGate.check_alert` and `record_alert`).
  This layer keeps no dedupe store: `GateDedupe` only asks the gate before
  buffering and tells it when a wake is delivered. The gate state file is
  `report-gate-state.json` beside the triage state file. When the gate module is
  not present on the branch, dedupe is off and every other behavior still runs.
- quiet hours (default 22:00-07:00 PT): non-urgent events are held and delivered
  as one coalesced wake at the first poll after quiet hours end. An urgent failure
  still wakes during quiet hours when `quiet_allow_urgent` is on (default); set it
  off to hold everything until morning.
- state: buffer and stats persist to a JSON file (atomic replace) and survive a
  restart. `wrap_engine` defaults it next to the engine state file
  (`wake-triage-state.json`). Dedupe memory lives only in the gate state file, so
  it also survives a restart and is shared with the other gate callers (job
  reports and alerts).

## Attach it

```python
import wake_triage
layer = wake_triage.wrap_engine(engine, coalesce_seconds=90)
```

`wrap_engine` replaces `_fire`, `_suppressed` and `poll` on that one engine
instance only. It never changes the module and never touches another instance.
`WakeTriage` can also be used directly (`submit`, `submit_many`, `poll`,
`flush`, `export_state`, `import_state`).

## Config keys (defaults in `wake_triage.DEFAULTS`)

`coalesce_seconds` 90, `dedupe_seconds` 86400, `quiet_start_hour` 22,
`quiet_end_hour` 7, `quiet_allow_urgent` True, `urgent_severity` 3,
`deadline_urgent_seconds` 3600, `max_buffer` 64,
`low_quota_percent` 10.0, `note_tz_offset` -8, optional `state_path`.
`dedupe_seconds` is passed to the gate as hours (24 by default).

## Tests

From `plugins/hermes-wake`:

    python -m unittest discover -s tests -p "test_wake_triage.py" -v

`tests/test_wake_triage.py` holds 43 cases: 500 trivia events over 500 polls with
zero wakes, progress jitter, single transition wakes after the coalesce window,
six changes coalesced into one wake, urgent failure flushing the buffer as one
wake, 24h dedupe plus escalation and post-window re-wake, quiet hours held and
released at 07:00 as one wake, urgent override on and off, state persistence
across restart, the change-line adapter, and end-to-end runs through the real
`WakeEngine` (noise silent, failure wakes hidden, coalesced wake, quiet hours,
dedupe, quiet exemption, nudge respects quiet hours, and a full buffer cap keeping
  the highest severity events). The dedupe cases use the real job report gate
and skip when `helpers/job_report_gate.py` is not on the branch yet; the
ownership cases (no local dedupe store, delegation to the gate) always run.

Python is used because Hermes plugins load through Python `register(ctx)` and
this layer runs inside the Python `wake_engine`; standard library only.
