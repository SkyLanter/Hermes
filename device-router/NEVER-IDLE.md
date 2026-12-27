# Dispatcher never idle while work is queued

`device-router/dispatcher.py` main loop (`run_loop` + `loop_delay`):

| State | Sleep after a tick |
|---|---|
| Any queued piece or queue brief | `poll_queued_s` (default 0.05 s) |
| Queued, 60 consecutive ticks with no job state change | at least `0.25 s` until a state change |
| Running work, empty queue | `poll_busy_s` (default 1 s) |
| Truly empty queue | short backoff: `poll_idle_min_s` (0.25 s) doubling up to `poll_s` (5 s) |
| Kill switch (config disabled, STOP or PAUSED) | back off like an empty queue |

Why: the old loop slept `poll_busy_s` (1 s) while queued pieces waited and `poll_s` (5 s) when idle, so a
piece sat queued after capacity freed. Now queued work is re-checked on a 0.05 s yield (plus the live RAM
read time), so the next piece leaves as soon as a worker has room. `dispatch_ready` still re-reads the live
RAM after each launch and waits up to `dispatch_wait_max_s` for room when a live under-cap worker is full.

The kill switch path backs off instead of spinning so PAUSED/STOP never hot-loops queued jobs.

No-progress cap: if 60 consecutive queued ticks (about 3 s at 0.05 s) leave every job's state and
start time unchanged (for example a queued piece no device can take because a worker is offline), the
outer yield rises to 0.25 s until a state change happens. That keeps an unplaceable queue from spinning
the tick about 20 times a second for hours. Measured steady tick cost on NUC2 with one queued piece and
no worker reports: 4.5 to 8.7 ms per `D.tick()` (the first tick after start was 12.2 s while it scanned
and probed; later ticks settled to about 5 ms). A live full worker is already covered by
`dispatch_ready`'s own 0.25 s re-read inside its 5 s wait loop, not by the outer sleep.

Live activation: the change takes effect only after the device-router dispatcher process is restarted on
its host. A worker does not restart services on its own (that needs Boss's OK through the head), and the
dispatcher host is not reachable from the worker's job folder. Until that restart the running dispatcher
keeps its old loop; verification of the live process is a follow-up on the dispatcher host. After rollout,
check the live `config.json` on that host: `poll_s`, `poll_busy_s`, `poll_queued_s` and `poll_idle_min_s`
there override these defaults (an old `poll_s` of 15 would still slow an empty-queue idle poll).

Tests: `python -m unittest tests/test_dispatcher_never_idle.py -v` (also run by CI job
`python tests (device-router)`). Env overrides `DEVICE_ROUTER_BASE`, `DEVICE_ROUTER_SHARED`,
`DEVICE_ROUTER_JOBS_LOCAL` and `DEVICE_ROUTER_HERMES_HOME` exist only so tests use temp folders.
