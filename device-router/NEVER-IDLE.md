# Dispatcher never idle while work is queued

`device-router/dispatcher.py` main loop (`run_loop` + `loop_delay`):

| State | Sleep after a tick |
|---|---|
| Any queued piece or queue brief | `poll_queued_s` (default 0.05 s) |
| Running work, empty queue | `poll_busy_s` (default 1 s) |
| Truly empty queue | short backoff: `poll_idle_min_s` (0.25 s) doubling up to `poll_s` (5 s) |
| Kill switch (config disabled, STOP or PAUSED) | back off like an empty queue |

Why: the old loop slept `poll_busy_s` (1 s) while queued pieces waited and `poll_s` (5 s) when idle, so a
piece sat queued after capacity freed. Now queued work is re-checked on a 0.05 s yield (plus the live RAM
read time), so the next piece leaves as soon as a worker has room. `dispatch_ready` still re-reads the live
RAM after each launch and waits up to `dispatch_wait_max_s` for room when a live under-cap worker is full.

The kill switch path backs off instead of spinning so PAUSED/STOP never hot-loops queued jobs.

Tests: `python -m unittest tests/test_dispatcher_never_idle.py -v` (also run by CI job
`python tests (device-router)`). Env overrides `DEVICE_ROUTER_BASE`, `DEVICE_ROUTER_SHARED`,
`DEVICE_ROUTER_JOBS_LOCAL` and `DEVICE_ROUTER_HERMES_HOME` exist only so tests use temp folders.
