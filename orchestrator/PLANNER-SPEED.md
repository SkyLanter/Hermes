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
(60s, 120s, 240s, 480s, 960s) before retrying a handoff. It now waits
`inbox_backoff_seconds(tries)` = 2s, 4s, 8s, 16s, then 30s (capped), so a transient
manager error no longer parks an instruction for up to 16 minutes.
The retry marker records `first_failed_at`. The handoff keeps retrying with the short
capped waits while less than `INBOX_RETRY_WINDOW_S` (1800 s, 30 minutes) has passed since
that first failure, so an ordinary provider outage of a few minutes is survived. Once the
window has elapsed the handoff is marked failed, a blocked plan is saved, and no more
retries happen.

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

`tests/test_planner_speed.py` (17 tests, all pass; full suite is 58 tests, all pass):

- results index equals `job_folder()` and scans the directory once per tick;
- cache hits and invalidation (changed/deleted files) for JSON, text and settings;
- tick timer phases, TICK log line, `tick-timing.json` history and averages;
- `forget()` forces a re-read after a known write; a folder made mid-tick is picked by the
  next tick's scan;
- short capped backoff values inside the 30-minute `INBOX_RETRY_WINDOW_S` window,
  a real failed-manager `process_inbox` retry marker, and give-up after the window
  (handoff moved to `.failed`, blocked plan saved, no more retries);
- `advance()` on 8 plans x 4 briefs: 1 dir scan, 1 settings load, each text read once;
- cached tick does >=10x fewer `iterdir` calls, fewer reads and runs faster than the
  old path on the same workload;
- old and new paths leave identical plan JSON (normalized for root path);
- end-to-end `main()` run: handoff picked up immediately, plan saved, brief queued,
  `tick-timing.json` written and `TICK` logged.

Run: `python -m unittest discover -s tests -v`
