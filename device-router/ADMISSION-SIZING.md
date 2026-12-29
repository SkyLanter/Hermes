# Dispatcher admission sizing (RAM slots, 1.2 GB reserve)

## Bug: fleet stays far below the 92% RAM gate

Root cause on master before this fix (`device-router/dispatcher.py`):

- Line 55: `MAX_JOBS_PER_DEVICE = 14   # hard cap of concurrent jobs on one worker`
- Lines 955-959: `_job_cap()` returned `MAX_JOBS_PER_DEVICE if mj is None else min(int(mj), MAX_JOBS_PER_DEVICE)`.
- Lines 912-914 in `can_take()`: `if running >= mj: return False, f"max_jobs {mj}"`.

Admission was a fixed job count, not a RAM budget. A Hermes worker job uses about
0.15-0.40 GB RSS on a 15.5 GB box (measured: 10-18 job processes on NUC 2, mean around
0.35 GB including the Hermes Agent node process). Fourteen jobs therefore add roughly
4-5 GB, so a worker idles in the low 60s percent and the 92% gate is unreachable by
construction. Live evidence from NUC 2 at 15:07 PT (device-router-status.json):
`nuc2: 61.4% RAM, 16 jobs` and `nuc3: 61.0% RAM, 18 jobs`; live `worker.py --report`
at 15:40 PT: `ram 57.6%, running 10`. The 92% gate never bound.

Secondary gap: the 92% gate alone can leave less than the Boss-mandated 1.2 GB reserve
free on a small-RAM worker (8 GB at 92% leaves 0.64 GB), and no admission reservation
covered jobs launched moments ago whose memory had not yet appeared in the live reading.

## Fix (this branch)

`device-router/dispatcher.py`:

- `RAM_RESERVE_GB = 1.2` hard floor (config `reserve_gb` may raise it, never lower it).
- `DEFAULT_JOB_RAM_GB = 0.35` admitted RAM per job (config `job_ram_gb`).
- `report_mem_gb()` reads worker report bytes (`ram_total_gb`/`mem_total_gb`,
  `ram_avail_gb`/`mem_free_gb`) when present, else derives free GB from the live
  percent and `ram_total_gb` (device hint or 16 GB fallback).
- `admission_sizing(rep, ...)` returns slots:
  `floor_gb = max(1.2 GB reserve, total_gb * (100 - 92) / 100)`;
  `slots = floor((free_gb - floor_gb - reserved_gb) / job_ram_gb)`, and 0 at/over 92%.
- `D.reserved_gb` holds one `job_ram_gb` per launch until a later live reading shows
  the matching free-RAM drop (`D._set_report`), so a burst cannot overshoot the gate or
  the 1.2 GB reserve before memory appears.
- `can_take()` now refuses with `admission full: free X GB, floor Y GB (...)` instead of
  `max_jobs 14`. Config `max_jobs` remains an optional explicit ceiling; the fixed 14
  ceiling is removed.
- `has_live_worker(c, wait_for_finish=False)` keeps the #80 gate-only rule: any alive,
  eligible worker under its config cap counts, so the batch wait loop re-reads RAM after
  the sleep and retries the queued piece. With `wait_for_finish=True` (one-at-a-time wait
  loop after a launch) a worker counts only when running > 0 or a sized slot > 0, so an
  idle worker at/over the gate stops the wait loop instead of spinning for
  `dispatch_wait_max_s`.
- Failure paths (`launch()` push_brief failure, batch failure, failed worker read in
  `refresh_reports`, and `_set_report(name, None)`) call `_drop_report(name)`, which drops
  only the cached report and never pops `reserved_gb`.
- Reservations are held per job (`D.job_res_gb`: job id -> device + outstanding GB + launch time)
  and persisted in dispatcher-state.json (`save()`), rebuilt into `reserved_gb` on start.
  Persisted entries are sanitized on load: non-finite, negative or unparseable sizes are skipped
  and dropped from the ledger. Released three ways: (1) a free-RAM drop against a real usable
  report in `_set_report`, (2) when the job leaves running (`_release_job_reservation` on
  done, failed, needs-fix, requeued, stalled, cancelled, dropped, paused) or after
  `RESERVATION_TTL_S` = 60 s warm-up (`_reconcile_job_reservations` in `_sizing`; a missing,
  non-numeric or non-finite timestamp counts as expired), and (3) once a usable reading taken
  `JOB_WARMUP_S` = 4 s or more after the launch is stored: that reading already includes the
  job's real memory in free RAM, so its leftover reservation is released in full. A job that
  finishes early, uses less than its reservation, or gets replaced in churn never leaves a
  reservation stuck.
- Measured per-job sizing (`D._effective_job_ram_gb`, `D.observed_job_gb`): the admitted size
  starts at the configured/default ceiling (0.35 GB) and is calibrated DOWN to the measured
  per-job RAM on each worker. When no reservation is outstanding (steady state), `_set_report`
  compares free RAM and running job count with the previous such reading; the free-RAM drop per
  new running job is kept as an EWMA (`observed_job_gb`, persisted) and multiplied by
  `JOB_CAL_MARGIN` = 1.15, clamped to [0.05 GB, configured ceiling]. Readings during process
  start-up are skipped (memory still ramping in). This is the live RAM-gate retry fix: a fixed
  0.35 GB admitted size against real Hermes jobs using ~0.10-0.15 GB on NUC 3 stopped a burst
  5-9 points below the 92% gate (peak 84.5-88.6%) with 0.20 GB phantom held per job; with the
  calibration and warm-up release a burst fills to the 92% gate and holds there.
- The release baseline `D.last_free_gb` never rises while reservations are outstanding
  (`min(base, new_free)`), so a RAM rise followed by a fall cannot release the same
  reservation twice; the baseline resets once the reservation reaches zero. The baseline also
  records its total-RAM basis (`D.last_free_meta`): a percent-derived baseline is rescaled when
  the device total/hint changes, so both sides of the drop use the same total.
- `_set_report` derives the device `ram_total_gb` hint (arg or config) and passes the same
  hint to `report_mem_gb` for both the new report and the previous baseline, so percent-only
  reports release the right amount on 8 GB and 32 GB workers.
- `report_has_ram_reading()` requires a finite `ram` percent or an explicit free-bytes field
  (`ram_avail_gb`/`mem_free_gb`/`free_gb`). `report_mem_gb()` raises `ValueError` on a report
  with no usable reading; `admission_sizing()` returns slots 0 / `allowed` False (`usable`
  False) and `can_take()` refuses with `no usable RAM reading`, so a partial report cannot
  size a full burst. `can_take()` and `has_live_worker()` never parse the raw `ram` field:
  a report with free bytes and null/non-numeric `ram` sizes safely from the free bytes.
- `admission_sizing()` clamps `job_ram_gb` to at least 0.05 GB inside the function (bad or
  non-positive values fall back/clamp, never ZeroDivisionError).
- Input bounds: free-bytes fields are clamped to the worker's total RAM (`report_mem_gb`); when
  neither the report nor device config gives a total, the fallback is a conservative 8 GB (not
  16 GB); bool/non-finite/non-positive totals and `total_hint` are rejected (8 GB fallback);
  `reserve_gb` must be finite and positive (else the 1.2 GB floor) and is bounded by the
  worker's total RAM; `gate` must be finite in (0, 100] (else 92%); `job_ram_gb` non-finite,
  non-positive, bool or unparseable falls back to 0.35 GB (direct `admission_sizing` calls use
  the same parser); numeric strings parse; `reserved_gb` NaN/Inf counts as 0. `can_take()` uses
  the safe percent from `admission_sizing()`. `max_jobs` <= 0 or unparseable is a real zero cap
  (fail closed), never unlimited; only `max_jobs: null` means RAM-sized admission only.
- `has_live_worker()` with `wait_for_finish=False` returns True for an alive, eligible
  worker under its config cap (the #80 rule); with `wait_for_finish=True` it returns True
  only when a running job with a usable RAM reading can free RAM or a sized slot exists, so
  an idle worker at/over the gate or a worker with an unusable report returns False (round 2
  finding 3, round 4 finding 5).
- The one-at-a-time wait-loop fallback refresh uses the remaining deadline as `timeout_s`,
  `only_alive` + `wait_candidates`, skips and records failed ids, and rechecks PAUSED/STOP/enabled
  before every launch. It also runs once when a report was dropped by a failed push this tick,
  so the next queued piece can still launch in the same tick.
- Round 7 hardening: `last_free_gb`/`last_free_meta` are persisted in dispatcher-state.json and
  restored on start (validated); the previous-report baseline uses the total hint the cached
  report was recorded with (`report_hint`); a future-dated report `at` cannot release a
  warm-up reservation; `max_jobs: true/false` is a zero cap, not 1; the calibration anchor is
  refreshed when running jobs fall while reservations are outstanding (job churn); and
  `_consume_job_reservations` reconciles `reserved_gb` with the per-job ledger after consuming
  (orphaned aggregate dropped, bad ledger entries left untouched). A job leaving running
  (including the `collect()` done path) releases its reservation.

## Tests

- New: `device-router/tests/test_admission_sizing.py` (pure sizing calc, 1.2 GB reserve
  floor, reservations, report bytes, live dispatch above the old 14 cap; review-fix tests
  11-27 cover missing/unparseable ram, failure-path reservation retention, total hints on
  8/32 GB workers, wait_for_finish, job-exit release, quick-fail and small-drop ledger
  release, churn TTL expiry, config sanitize, restart persistence, oscillation baseline,
  input bounds; round 4 tests 28-32 cover invalid ledger timestamps, non-finite persisted
  reservations, total-hint rescale, running job with unusable report, and rise/fall/exit/fall
  release idempotence; round 5 tests 33-37 cover max_jobs zero cap, dropped-report baseline,
  bool totals/job_ram_gb, idle dropped worker wait, and exact gate-boundary slot counts;
  round 6 tests 38-41 cover malformed persisted device/gb, future timestamps, missing baseline
  metadata, and the non-positive job_ram_gb fallback; round 7 tests 42-48 cover bool max_jobs,
  future-dated report at, previous-report baseline hint, persisted baseline across restart,
  calibration anchor refresh on churn, ledger/aggregate reconcile, and the collect() done
  reservation release).
- Updated: existing tests that asserted the removed fixed 14 cap and "no reserve" rules
  (`test_parallel_dispatch.py`, `test_two_worker_memory_model.py`, `test_same_pass_launch.py`).
