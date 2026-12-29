# Parallel wave dispatch in device-router (default)

Piece o-20a2fc4a6c9f-p3s6 (W-20261226-154312-2a1573) applied the review fixes D1-D10. Parallel launch is now the
default and the 92% real-RAM gate is the only limit.

## Behavior in device-router/dispatcher.py

- `dispatch_ready()` loops in waves. Each wave picks at most one queued piece per eligible worker (both NUC 2 and
  NUC 3 at once, via `_pick_in_batch` so the second worker is chosen with the same load balancing), pushes those
  pieces in parallel through `launch_wave()` (`ThreadPoolExecutor`; at most `MAX_PUSH_PER_DEVICE = 6` pushes per
  worker at a time for the SSH transport only), and then re-reads the REAL RAM of every worker that just got a
  launch (`refresh_reports(c, names)`) before that worker can be picked for the next wave.
- While the fresh reading is under 92% the next wave leaves at once (no sleep, no poll gap). A real reading at or
  above 92.0 stops that worker for the rest of the pass. Workers are filled in parallel until the real 92% gate
  is hit on each one. Throughput contract: one piece per worker per wave, waves back to back, so both workers
  launch together and each launch is gated by its own fresh reading (no reading is shared across launches).
  `MAX_PUSH_PER_DEVICE = 6` is a transport ceiling for multi-piece `launch_batch()` calls, not a job limit.
- No job-count cap: `MAX_JOBS_PER_DEVICE` is gone. Boss's rule (Dec 26): the only limit is the real 92% RAM
  reading. An explicit per-device config `max_jobs` (default `None`) is honoured only if set. No RAM reserve, no
  pre-estimate, no pending projection, no avoid lock. The dispatcher runs `tick()` serially in one process, so
  two dispatch passes never overlap and the same queued piece is never picked twice.
- STOP, PAUSED, `enabled: false` and live config are re-checked before every wave (before every launch).
- A failed push leaves its job queued, drops that worker's reading and skips that job for the rest of the tick;
  the other worker keeps launching and the remaining queued jobs are tried at once. A commit error after a
  delivered brief is isolated and persisted, so the job is never pushed twice.
- START Slack notices are queued during the pass and flushed once after all launches (never between launches or
  before a RAM read), so a slow Slack call cannot delay the next launch or the gate check.
- `launch_batch()` remains as a thin back-compat wrapper around `launch_wave()` and flushes its START notices
  itself. The old one-at-a-time path `_dispatch_one_at_a_time()` is removed. The old `batch_launch` config key is
  gone from `DEFAULT_CFG` and ignored if an old config.json still carries it: parallel waves always run.

## Tests (device-router/tests/test_parallel_dispatch.py)

- test_27: 20 queued, initial read 50, after launch 1 -> 60, after launch 2 -> 93 (stops); launches stop after 2
  even with no job cap.
- test_28 / test_29: no hard 14-job cap; all 18 or 16 queued pieces launch under the gate.
- test_44: 30 queued across nuc2 and nuc3 -> 15 each, 0 queued, 30 pushes.
- test_55: 20 pieces, 0.1s simulated push; both workers overlap (max in flight 2, one per worker per wave) and the
  RAM gate is read after each launch. No wall-clock assertion (overlap is the proof).
- test_56: 30 queued -> 15 each; 16 RAM reads per worker (start + one after every launch).
- test_57: a failed push on one worker never blocks the other worker's pieces; the failed job stays queued.
- test_58: one `PARALLEL-WAVE launched N/M ... across {...}` log line per wave.
- test_60: push concurrency stays under the transport cap and both workers push in parallel.
- test_61: commit error isolated and persisted, START notice still sent.
- test_63: all-refused prepares or only-failed-pushes return at once (no deadline spin).
- test_64: a START Slack error is logged as SLACK-ERR after the launches and the pass still completes.
- test_65: `DEFAULT_CFG` has no `batch_launch` key (old config value ignored); parallel waves are the default
  with a fresh reading after every launch. test_65b: old `batch_launch: false` config still runs parallel waves.
  test_65c: direct `launch_batch` flushes its START notice. test_65d: a prepare failure on one job does not
  abort the remaining queued jobs in the same tick. test_65e: skewed load (nuc2 0 running, nuc3 5 running)
  still gives one piece to each worker in the same wave. test_65f: direct `launch_batch` with two pieces on one
  worker launches both and flushes both START notices.
- test_30: an explicit config `max_jobs` is honoured; test_29: `max_jobs: null` means no job cap.
- test_86 / test_87 / test_88: STOP, `enabled: false` and PAUSED appearing mid-pass stop further launches at once.
- test_89: failed pushes are tried once per job per tick, no tight retry loop.

Run:

    python device-router/tests/test_parallel_dispatch.py
    python -B -m unittest discover -s device-router/tests -p "test_*.py"
