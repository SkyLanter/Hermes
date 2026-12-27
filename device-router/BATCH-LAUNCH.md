# Batch launch pass in device-router

Piece o-20a2fc4a6c9f-p1s2 (W-20261226-154312-2a1573). Goal: the dispatcher must launch many queued pieces per
pass in parallel instead of one piece every few seconds, and keep launching while a real RAM reading is under 92%.

## What changed in device-router/dispatcher.py

- `dispatch_ready()` no longer launches one piece at a time. Each pass builds assignments for every eligible
  queued piece across the eligible workers (respecting the live RAM reading under the 92% gate, the hard
  14-job per-worker cap, the head guard, and Scar/Acer refusal) and sends the whole batch through
  `launch_batch()` in one concurrent pass.
- `launch_batch()` runs every brief push in parallel threads (ThreadPoolExecutor, cap 32, at most
  MAX_PUSH_PER_DEVICE = 6 concurrent pushes per worker so OpenSSH MaxStartups 10 is not flooded) so
  the batch costs one push latency instead of N. Each push runs `push_brief` sequentially inside
  its own thread: scp the tmp brief, then one ssh move command, so a worker sees at most 6 open ssh
  connections from pushes at once. Successful pushes are committed one by one through
  `_commit_launch` with a per-item error guard: a commit error logs COMMIT-ERR, does the same
  bookkeeping (attempt, counted_attempts, running state, history, last_launch), calls `jstatus`
  and saves, so the piece stays running and is never re-dispatched, while the rest still commit.
  A failed push leaves its job queued, drops that worker's reading, and excludes the worker from
  the post-batch RAM refresh in the same pass (its reading is re-read on the next wait pass or the
  next tick); the failed job itself is not retried in a tight loop inside the same tick. START
  notifications are sent after the commits one at a time, never from concurrent threads (`slack()`
  shares session/retry state); a failed notice is logged and never blocks the batch.
- No RAM projection, no pending projection, no reserve: the batch uses the real reading already taken, and
  the worker's RAM is read once per worker after the whole batch (in parallel), never once per piece.
- If the real reading after a batch is still under 92% (and the worker still has cap room with queued work
  left), the next batch launches immediately in the same tick. Once a real reading is at or above 92%, that
  worker takes no more pieces until a later fresh reading drops below 92% (the existing bounded wait loop
  re-reads RAM so the next batch leaves as soon as room opens).
- `launch()` keeps its old single-job behavior by sharing `_prepare_launch()` and `_commit_launch()` with the
  batch path. `refresh_reports()` reads all devices in parallel too (one thread per device).

- `_batch_failed` is reset at the top of `launch_batch()`, before the early return when nothing was prepared.

## Tests added/updated (device-router/tests/test_parallel_dispatch.py)

- 55: 20 pieces x 0.2s push complete in one pass under 1.5s with max concurrent pushes >= 4 (no sequential
  per-piece throttle; one-by-one would be 4s).
- 56: 30 queued pieces across nuc2 and nuc3 -> 28 launch in one batch pass (14 each), 2 stay queued, RAM is read
  exactly twice per worker (before and after the batch).
- 57: a failed push inside a batch does not block the other pieces and does not count as an attempt.
- 58: the dispatcher log carries one combined `BATCH-PASS launched N/M` line naming both workers (START notices are sent one at a time: slack() is not called from threads).
- 59: dispatch_ready has no per-piece sleep and no "one piece at a time" break.
- 60: at most MAX_PUSH_PER_DEVICE = 6 concurrent pushes per worker (below OpenSSH MaxStartups 10).
- 61: a commit error is isolated per item, the piece stays running, the bookkeeping is persisted and it is never pushed twice; every pushed piece, including the commit-error fallback, still gets its START notice.
- 62: _batch_failed is reset at the top of launch_batch even when nothing was prepared.
- 63: all-refused prepares or only-failed-pushes return at once (no 5 s deadline spin).
- 64: a START notice that raises slack() on a one-piece batch is logged as SLACK-ERR and the pass still completes its refresh.
- 23 and 27 updated to the batch contract: one reading after the batch; a reading at 93% after a batch stops
  further launches (20 queued -> 14 launched, 6 stay queued).

Run:

    python device-router/tests/test_parallel_dispatch.py

Run-log proof for this piece (captured in the job work folder, not committed; scenario A: 28 pieces across nuc2 + nuc3 in one pass
(28 concurrent pushes with 0.15s simulated SSH latency finish in under 1s, versus 4.2s one by one), then
readings 93%/94% stop launches; scenario B: nuc3 at 95% at tick start,
batch 1 fills nuc2 with 14, re-read shows nuc3 at 60%, batch 2 launches 6 in the same tick).

Full file run: `Ran 64 tests in ...` / `OK` (tests 1 to 64, with 55 to 64 covering the batch
pass; 61 checks the real commit path for the other items and the persisted fallback for the
failing item; 57 also checks the failed worker's reading is dropped and not re-read in the same
pass; 64 checks a slack error on a one-piece batch never escapes). The whole device-router/tests
folder runs 83 tests, OK.
