# Orchestrator hyper-proactive tick (orch_loop.py)

Replaces the once-a-minute `HermesOrchTick` scheduled task. The Windows task scheduler
cannot fire faster than 1 minute, so a handoff could wait up to 60 seconds before it was
planned. `orchestrator/orch_loop.py` is a small always-on process that stays awake and
ticks the orchestrator itself.

## What runs

| Part | Where | Trigger | Job |
|---|---|---|---|
| Loop | `Hermes_OrchLoop_Autostart.vbs` in the user Startup folder | logon | `pythonw orch_loop.py --root C:\AI\orchestrator-home --idle-interval 8 --manager-timeout 300 [--live-queue]` |
| Fallback watchdog | task `HermesOrchLoopFallback` | every 1 minute | `pythonw orch_loop.py --watchdog <same args>` |
| Old tick | task `HermesOrchTick` | disabled, kept | re-enable by hand if both above are ever removed |

## Loop behavior

- Inbox watch: reads `orchestrator/inbox` names, mtime and size every 0.4 s (a stdlib
  directory poll, not an OS change-notification handle). A new or changed `*.json` starts a
  tick after a 0.25 s debounce (so a half-written atomic file is never read). Measured in
  the test: a handoff was planned **1.08 s** after landing. A file that arrives while a tick
  is already running leaves a wake pending, so it is planned on the next wake (about
  debounce + watch poll) instead of waiting for the idle interval.
- Idle tick: even with an empty inbox it runs a tick every `--idle-interval` seconds
  (default 8, clamped to 5..10), so queued work, finished pieces and reports advance
  without waiting for a minute. It also runs one tick immediately at startup.
- Each tick is a separate `orchestrator.py` subprocess with the same flags the loop got
  (`--live-queue`, added automatically when `ALLOW-LIVE-QUEUE` exists in the root;
  `--manager-cmd`, `--manager-timeout`, `--vault`). A crash or hang in a
  tick (timeout 900 s) never takes the loop down, and the existing orchestrator OS lock
  keeps only one tick active at a time.
- Heartbeat: `orchestrator/orch-loop-heartbeat.json` (`pid`, `updated`, `state`, `ticks`,
  `last_tick_rc`, `last_trigger`) is rewritten every 0.8 s and also while a tick runs, so
  the watchdog can tell a busy loop from a dead one.
- Single instance: the loop holds an OS lock on `orchestrator/orch-loop.lock` for its
  whole life; a second loop exits at once.
- Log: `orchestrator/orch-loop.log` (`orch loop started`, `LOOP wake tick #n rc=0`,
  `LOOP idle tick #n rc=0`, `WATCHDOG ...`).

## Safe fallback

`--watchdog` checks the heartbeat and the pid. If the heartbeat is fresh (<= 30 s) and
the pid is alive it logs `loop alive ... nothing to do` and exits in milliseconds. If the
loop is dead or stale it runs one orchestrator tick itself (so a waiting handoff is still
planned) and then spawns a fresh detached loop with the same arguments.

If the watchdog task itself is disabled or the machine policy blocks it, re-enable the
old minute tick: `Enable-ScheduledTask -TaskName HermesOrchTick`.

## Install (orchestrator host, NUC 1, elevated PowerShell)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\admin\orchestrator-loop\install-orch-loop.ps1 -Root C:\AI\orchestrator-home
```

The installer checks `orch_loop.py` and `orchestrator.py` exist, reads the old
`HermesOrchTick` action arguments and carries over `--root`, `--manager-cmd`,
`--manager-timeout`, `--vault` and `--live-queue` when present, prints both command lines,
writes `Hermes_OrchLoop_Autostart.vbs` into the Startup folder, registers
`HermesOrchLoopFallback` (every minute, reusing the old task's principal so a headless host
keeps an interactive or SYSTEM logon type), and reads the task and a `py_compile` check back.
Old arguments are split with Windows quoting rules, so a `--manager-cmd` value with escaped
quotes (for example a JSON array) round-trips intact. Only after both checks pass does it
disable `HermesOrchTick`; if any earlier step fails it restores the previous VBS and fallback
task and re-enables the old tick if it was already disabled by an earlier run, so a failed
re-run never leaves the host without a trigger.
`-Remove` undoes it and re-enables the old task. Idle interval is clamped to 5..10 s.
Neither a re-run nor `-Remove` stops a loop that is already running: new code or arguments
take effect after that process exits or at next logon (and `-Remove` leaves the running loop
until then). `orch-loop.log` is append-only with no rotation; rotate it by hand if it grows.

## Live activation

Merging to `main` is not activation. The installer must be run on the orchestrator host
(NUC 1), which starts the loop at next logon or with `wscript <vbs>` and makes the watchdog
task live. From a worker (NUC 2 or NUC 3) the live task and process cannot be changed or
verified; record activation and the live check as a follow-up on NUC 1.

## Language rule

Python, on purpose. The tick is `orchestrator.py`, a Python program whose `process_inbox`
and `advance` functions are the thing that must run; a Rust wrapper could only spawn that
Python process each time and would add a build step and a binary to NUC 1 without changing
behavior. The standard Windows API call for the pid liveness check uses `ctypes`, and the
file watch is a stdlib directory scan, so there are no new third-party dependencies.

## Test proof

```bash
python -m unittest tests.test_orch_loop -v
```

11 tests, all real subprocesses plus an in-process wake test: new handoff planned in under 15 s
(measured 0.61 to 1.08 s), handoff arriving during a tick wakes the loop, idle tick fires with
no handoff, second loop exits on the lock, watchdog no-op with a fresh heartbeat, watchdog runs
a tick and plans a waiting handoff when the loop is dead, watchdog respawns a dead loop, inbox
signature, pid check, live-queue pass-through, and the idle interval clamp 5..10.

## Numbers ledger

| Number | Value | Source |
|---|---|---|
| idle tick interval default | 8 s (clamp 5..10) | `orch_loop.py` `DEFAULT_IDLE_S`/`MIN_IDLE_S`/`MAX_IDLE_S` |
| inbox watch poll | 0.4 s | `WATCH_POLL_S` |
| wake debounce | 0.25 s | `DEBOUNCE_S` |
| heartbeat write throttle | 0.8 s | `HEARTBEAT_WRITE_S` |
| heartbeat stale limit (watchdog) | 30 s | `HEARTBEAT_MAX_AGE_S` |
| tick timeout | 900 s | `TICK_TIMEOUT_S` / `--tick-timeout` |
| watchdog task period | 1 minute | `install-orch-loop.ps1` |
| measured handoff wake latency | 0.61 to 1.08 s | `tests/test_orch_loop.py` proof line on NUC2 |
| handoff latency gate | < 15 s | `test_new_handoff_planned_within_15s` |
