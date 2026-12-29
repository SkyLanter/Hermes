# Planner speed (orchestrator tick speed-up)

What this branch changes in `orchestrator/orchestrator.py` and the new
`orchestrator/planner_speed.py`:

## 1. Batched reads per tick (TickCache)

Before, one `advance()` pass repeated work for every plan and every brief:

- `job_folder()` ran `results_root.iterdir()` once per brief, so a job with N briefs
  scanned the shared results directory N times (plus once per plan in `inline_results`).
- `advance()` called `review_gate.load_settings()` once per plan.
- `status.json`, `result.md` and `brief.md` were re-read several times per brief
  (status, content check, placement check, signals, inline results).
- `save_plan()` re-read the plan file just written this tick, and the busy check
  re-read every other plan file for every plan that finished.
- `send_reports()` loaded reviewer settings again for every plan.

Now one tick creates one `planner_speed.TickCache` and every read goes through it:

- `results_index(results_root, stems)` scans the results directory ONCE per tick and
  resolves every brief stem with the same "folder name ends with '-' + stem, newest
  name wins" rule as `job_folder()`.
- JSON and text reads are cached by `(mtime_ns, size)`, so a repeated read is a stat,
  and a file changed or deleted during the tick is re-read correctly.
- `reviewer.json` loads once per tick (`cache.load_settings`).
- `save_plan(path, plan, old=...)` takes the pre-tick snapshot, no re-read.
- The busy check reuses the plan list already loaded at the start of `advance()`.

`FAST_PLANNER` (module constant, default `True`) can be set to `False` to run the old
uncached path; the tests use it for an apples-to-apples before/after comparison.

## 2. Ticked timing (TickTimer)

Each planner pass runs under `planner_speed.TickTimer` and finishes with
`planner_speed.finish_tick(od, timer, log, cache)`:

- logs one line, for example
  `TICK 12.3ms inbox=1.0ms advance=9.5ms summary=0.4ms reports=0.2ms (avg 11.0ms over 20) reads=... hits=... scans=1 settings=1`
- writes `orchestrator/tick-timing.json`: `ticks`, `total_ms`, `phases_ms`,
  `recent_ms` (last 20 ticks), `avg_ms`, `at` (local time with offset) and the tick
  cache counters (`dir_scans`, `json_reads`, `json_hits`, `text_reads`, `text_hits`,
  `settings_loads`, `settings_hits`).

This works in the normal mode and in both proactive critical sections.

## 3. No long inbox backoff

After a manager failure the orchestrator used to wait `60 * 2 ** (tries - 1)` seconds
(60s, 120s, 240s, 480s, 960s) before retrying a handoff. In proactive mode the retry mark
now uses `retry_delay` for the first three tries (base 0.35s doubling to a 2.0s cap, up
to 0.25s jitter, hard ceiling 5.0s; see section 6), so a short manager error retries
within a couple of seconds. After that the wait grows (60s, 120s, 240s, then 300s) and
the mark is retired after `MANAGER_RETRY_MAX_TRIES` (12) attempts or 10 minutes
(`MANAGER_RETRY_WINDOW_S`), so a few-second outage no longer permanently blocks a job
and a long outage still escalates once to a blocked plan and a `.failed` handoff.
`planner_speed.inbox_backoff_seconds` (2s, 4s, 8s, 16s, then 30s) is kept for its
existing tests; `process_inbox` no longer calls it.

## Tradeoffs (accepted)

- One results scan per tick means a result folder created in the middle of a tick is
  seen on the next tick, not mid-tick. Each orchestrator pass makes a new `TickCache`
  (each pass of the proactive inbox drain loop reuses one cache for its retry checks
  and the single `advance()` after it), so the delay is one pass, and the old per-brief
  scan only helped briefs processed after the folder appeared in the same pass.
- Cache keys are `(mtime_ns, size)`. A same-size rewrite inside one filesystem timestamp
  quantum could be served from the cache for the rest of that short tick; known writes
  (`save_plan`) call `cache.forget()` and atomic writes change `mtime_ns`.

## Measured before/after (actual run, NUC2, Dec 26 2026 PT)

Same fresh workload for both variants: 20 plans x 5 briefs (100 briefs), 600 result
folders, 5 runs each, timing `advance()` only:

| variant | mean ms | median ms | iterdir calls | read_text calls |
|---|---|---|---|---|
| old (origin/main) | 2389.2 | 2377.1 | 100 | 920 |
| new (this branch) | 208.0 | 204.1 | 1 | 320 |

About 11.5x faster on the advance phase; directory scans drop from 100 to 1 per tick
and file reads from 920 to 320. The bench that produced these numbers was a one-off
script in the PR #18 job work folder and is not shipped in this repo; the in-repo
speed test `tests/test_planner_speed.py` checks the same scan and read reductions on
every test run.

## Tests

`tests/test_planner_speed.py` (17 tests, all pass; full suite on this branch is 316 tests,
all pass; the branch also contains tests merged from main, so the total is more than the
PR #24 additions listed below):

- results index equals `job_folder()` and scans the directory once per tick;
- cache hits and invalidation (changed/deleted files) for JSON, text and settings;
- tick timer phases, TICK log line, `tick-timing.json` history and averages;
- `forget()` forces a re-read after a known write; a folder made mid-tick is picked by the
  next tick's scan;
- short capped backoff values, a real failed-manager `process_inbox` retry marker, retries
  past the old 6-try cap inside `MANAGER_RETRY_WINDOW_S`, and give-up at
  `MANAGER_RETRY_MAX_TRIES` / after the window (handoff moved to `.failed`, blocked plan
  saved, no more retries);
- `advance()` on 8 plans x 4 briefs: 1 dir scan, 1 settings load, each text read once;
- cached tick does >=10x fewer `iterdir` calls, fewer reads and runs faster than the
  old path on the same workload;
- sequential and parallel paths write the same plan JSON per work id (normalized for root path) with the fake manager that ignores recent_work;
- end-to-end `main()` run: handoff picked up immediately, plan saved, brief queued,
  `tick-timing.json` written and `TICK` logged.

Run: `python -m unittest discover -s tests -v`

## 4. Fast inbox watch tick (PR #24)

`orchestrator/inbox_tick.py` drops the pickup wait from the old 60 s scheduled tick to
a sub-second watch plus a reconciliation sweep:

- `orchestrator.py --watch` runs the watcher: `--watch-poll` sets the filesystem poll
  (default 0.2 s), `--tick-interval` sets the reconciliation sweep cadence (default 1.0 s),
  and `--sweep-interval` overrides the sweep separately when given. Each tick runs
  in-process via `tick_once()` so no fresh interpreter start is paid per tick.
- Refuses to run when `ALLOW-PROACTIVE` is on (the proactive brain keeps its own loop).
- Singleton watcher byte lock, `inbox_watch.stop` file and SIGINT/SIGTERM stop flag.
- `process_inbox` takes an atomic per-handoff `O_CREAT|O_EXCL` claim. A claim whose
  holder PID is dead is reclaimed at once, and a claim older than `CLAIM_STALE_S = 1800`
  is reclaimed too; a claim held by a live process is not actionable (no busy loop).
  Duplicate work ids are planned once.
- Watcher cadence: the 1 s reconciliation sweep also ticks while a plan is RUNNING or a
  report is due (`orchestrator.pending_work`), so finished results advance the next phase
  and summaries run even with an empty inbox. An unsent, due item in `orchestrator/reports`
  also triggers a tick, but nothing in this tree sends it. The pending check runs only
  when a tick could follow (snapshot changed or sweep due), never on every 0.2 s poll.
  BLOCKED plans are revisited at a slow cadence (`BLOCKED_TICK_INTERVAL_S = 30`,
  `blocked_interval`), never every second: one stuck blocked plan no longer ticks and logs
  once a second.
- Partial handoffs: an inbox `*.json` that does not parse and is 0..1 s old is waited on
  before every tick (watch, sweep and startup), so a growing or startup-time partial file
  is never rejected. A negative age (mtime in the future from a fast clock) is not
  partial and never stalls ticks.
- A leftover `inbox_watch.stop` file is cleared when a new watcher takes the singleton
  lock; a tick error logs its output tail next to `rc=`.

## 5. Bounded parallel manager planning (PR #24)

- Up to `PLAN_CONCURRENCY = 4` independent inbox jobs are planned at once through a
  `ThreadPoolExecutor` (`--plan-concurrency N`, 1 = sequential). Each call writes its
  own prompt file `orchestrator/prompts/<work_id>.txt`.
- Each plan is saved, moved to `processed/` and dispatched (`on_plan`) the moment it is ready:
  in the parallel path in completion order (a fast job is dispatched while a slow manager
  call is still running), and with `--plan-concurrency 1` plan by plan before the next
  manager call, so `recent_work` sees the earlier plans of the same batch. Parallel workers
  read one `recent_work` snapshot before any in-batch plan is saved (same contract as before:
  the per-item plan JSON is identical, only in-batch visibility differs; covered by a
  manager-aware test). Duplicate work ids are still planned once. A per-item manager failure
  in the pool goes straight to `_manager_failed` (no second manager round, so total attempts
  stay within MANAGER_TRIES); only a pool setup failure, where no manager call ran yet,
  falls back once per item to the sequential `ask_manager` path. `on_plan()` still fires
  after each plan. A save or move error is isolated per item: the plan file is already the
  decision, so a failed `os.replace` (antivirus or sync lock) logs `MOVE-ERR`, leaves the
  handoff in the inbox for the next tick (which sees the plan exists and only moves it),
  and never re-asks the manager or marks the job failed.
- Manager prompt: template 5679 to 4246 chars (25.2% cut), full prompt with a realistic
  handoff 9631 to 5965 chars (38.1% cut). `recent_work` keeps the last 10 plans x 120
  chars (was 20 x 160); instruction JSON is compact.
- Measured in `tests/test_manager_parallel_planning.py` (NUC2, Dec 27 2026): 4 jobs x
  2.0 s manager call, 8.554 s sequential vs 2.331 s parallel = 3.67x (last run; varies by ~5%).

## 6. Fast capped retry backoff (PR #24)

- `retry_later` in `orchestrator/orchestrator.py` writes a report retry mark (0.5, 1,
  2, 4 s, then doubling to the 6 h cap `REPORT_RETRY_MAX_S`); `due` and `pending_work`
  honour it. These are tested helpers only: nothing in production calls `retry_later`,
  and `send_reports` only appends to the vault note and queues merged-PR items into
  `orchestrator/reports`; nothing in this tree delivers them. `tests/base_orchestrator.py`
  is an older baseline with its own 60 s-based `retry_later`.
- Proactive manager-outage retry mark: the first three tries use `retry_delay` (base
  0.35 s, doubling to a 2.0 s cap, up to 0.25 s jitter, hard ceiling 5.0 s;
  `retry-config.json` values are clamped to the 5.0 s ceiling). Later tries wait 60, 120,
  240, then 300 s, with up to 12 outer tries inside a 10 minute window
  (`MANAGER_RETRY_WINDOW_S`); after that one blocked plan and `.failed` handoff are
  recorded. The blocked plan is saved before the handoff is moved. A failed plan save
  with no plan file is routed through the same bounded handling, never re-asked on
  every sweep. Dedup is by work id only: same-goal or same-fingerprint handoffs with
  different ids in one batch are planned separately. `planner_speed.inbox_backoff_seconds`
  is kept for its existing tests.

## Tests for PR #24 additions

- `tests/test_inbox_tick.py` (36 tests): watch pickup, sweep and startup recovery,
  atomic claim (empty in-progress claim not stolen, 8 concurrent reclaimers one winner),
  orphan dead-PID claim recovery, live claim not actionable and stale live-PID claim
  actionable again, singleton lock, safe shutdown, `--watch` CLI stop file, malformed
  retry payload, zero tick interval clamp, in-process tick timeout, partial write settle,
  `tick_once` proactive and bad-concurrency refusals, `--vault` with `--watch` refusal,
  in-process tick serialization per root (no overlapping tick_once), bounded tick history,
  env applied in-process, fallback to subprocess after an in-process failure,
  max_ticks counted on a monotonic total past the history cap, stop re-check before a tick,
  invalid UTF-8 inbox file rejected while the watcher survives, blocked plan slow cadence,
  pending check only when a tick is due, future-mtime malformed file does not stall,
  change during the settle poll not lost, invalid file rejected after the 1 s window
  with a long sweep, busy (124) tick backoff, env None unsets and restores, second root
  refused while another root's tick is alive, locked rejected handoff move logs MOVE-ERR
  and does not drop a valid plan in the same batch.
- `tests/test_manager_parallel_planning.py` (24 tests): prompt sizes, same plan JSON per
  work id in sequential vs parallel, speedup, bounded concurrency, duplicate work id,
  per-item failure, pool fallback, atomic claim, CLI end to end, per-item prompt cleanup,
  sequential saves before the next call, parallel saves the fast plan while a slow call runs,
  pool item failures spend one manager round, parallel workers share one recent_work snapshot,
  a failed replace after save never re-plans (pool and fallback paths, move can fail
  twice), shared snapshot test with more jobs than workers, dedup is by work id only
  (same goal text with different work ids, same goal with different context, and a shared
  fingerprint across different work ids each produce one plan per work id), failed plan
  save bounded and never re-asks the manager.
- `tests/test_retry_backoff.py` (12 tests): defaults and caps, config clamp, malformed
  non-dict config falls back to defaults, high-tries overflow clamp, report retry ladder,
  fast proactive mark, bounded retries escalate once, non-proactive blocks, outage
  survives minutes after fast tries, outage gives up after the time window.
- Full suite: `PYTHONPATH=tests/stubs python -m unittest discover -s tests -p "test_*.py"`
  ran 370 tests on NUC2 at 2026-12-28, OK. An earlier run hit one Windows temp-file unlink
  race in `tests/test_hyper_proactive.py` (`test_watch_inbox_real_time_arrival`, passes
  alone; the test file is not changed by this PR).
  `python -m unittest discover -s orchestrator/tests` ran 374 tests with
  1 pre-existing order-dependent error (test_pr_review_loop review_runner stub pollution)
  that also fails on origin/main alone. Prompt keeps main's swarm split (Never collapse a
  job into one giant piece), INDEPENDENT CHECK PIECE and FILE OWNERSHIP rules plus the PR's
  trimmed wording (readiness, no-same-file, needs 1-based phase rules).
