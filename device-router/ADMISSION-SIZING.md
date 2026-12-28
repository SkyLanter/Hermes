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
- `has_live_worker()` waits only when a running job can free RAM or a sized slot exists;
  a worker with no running jobs at/over the gate stops the wait loop (also fixes the
  previously failing `test_03` in `test_same_pass_launch.py`).
- Failure paths (`launch()` push_brief failure, batch failure, failed worker read in
  `refresh_reports`, and `_set_report(name, None)`) call `_drop_report(name)`, which drops
  only the cached report and never pops `reserved_gb`. Reservations are released only by an
  observed free-RAM drop against a real, usable report (measured against the last usable
  reading in `D.last_free_gb`, kept across dropped or unusable reports).
- `report_has_ram_reading()` requires a finite `ram` percent or an explicit free-bytes field
  (`ram_avail_gb`/`mem_free_gb`/`free_gb`). `report_mem_gb()` raises `ValueError` on a report
  with no usable reading; `admission_sizing()` returns slots 0 / `allowed` False (`usable`
  False) and `can_take()` refuses with `no usable RAM reading`, so a partial report cannot
  size a full burst.
- `admission_sizing()` clamps `job_ram_gb` to at least 0.05 GB inside the function (bad or
  non-positive values fall back/clamp, never ZeroDivisionError).

## Tests

- New: `device-router/tests/test_admission_sizing.py` (pure sizing calc, 1.2 GB reserve
  floor, reservations, report bytes, live dispatch above the old 14 cap).
- Updated: existing tests that asserted the removed fixed 14 cap and "no reserve" rules
  (`test_parallel_dispatch.py`, `test_two_worker_memory_model.py`, `test_same_pass_launch.py`).
