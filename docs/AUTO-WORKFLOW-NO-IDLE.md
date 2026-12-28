# Automatic workflow end to end: no idle worker while pieces wait

The whole pipeline runs with no manual step:

board item / handoff -> orchestrator plan -> brief in `queue\` -> device-router intake and
dispatch -> worker result -> Hermes self-review gate -> orchestrator records the piece ->
`RESULTS-FOR-HERMES.md` report.

## Gap closed: free slots from the router status

`orchestrator/hyper_proactive.py` read the device-router status file as "one slot per ready
worker" no matter how many jobs that worker already had:

- `worker_preflight` returned only the names of online workers, and counted a worker at or
  above the 92% RAM gate as ready.
- `dispatch_ready` set `room_limit = len(workers)` when no explicit slot budget was passed, so
  a plan with 4 ready pieces and 2 nearly empty workers (14 free slots each) queued only 2
  briefs per tick and left the rest waiting in the plan until one of the two finished. A full
  worker (14 jobs) also still counted as a slot.

Now `worker_preflight` parses each status line (`"50.9% RAM, 12 jobs"`):

- `device_load(line)` -> `(ram_pct, jobs or None)`; `free_slots_for(line)` -> `14 - jobs`
  (0 at or above the 92% RAM gate, 1 when the line has no job count).
- `workers` keeps only online workers under the 92% RAM gate; `free_slots` carries the free
  job count per worker (the head NUC 1, Scar and Acer are never counted).
- `dispatch_ready` uses the sum of `free_slots` for the ready workers when no explicit slot
  budget is given, so every ready piece that fits goes to the queue in the same tick. An
  explicit `slots=` budget (the live planner budget) still wins. A full worker gives 0 slots.

Slot accounting in the free-slot path counts only work the status job count does not already
include: fresh live queue files still sitting in the shared queue folder (from any plan) plus
the dispatcher status `queued` count (jobs taken in but not launched yet). Plan briefs marked
queued whose job is already running are inside the status job count and are not subtracted
again. A queue file is real waiting work while its stem belongs to a live brief in some plan
(not passed, not retired by a retry/relaunch, not exhausted) AND it is younger than
`QUEUE_SETTLE_S`: intake has not passed it over yet. An older file was passed over by intake,
so it is a stale orphan that holds no slot and gets overwritten with `write_brief` (and its
slot decremented) when the piece is due; a file with no live brief never holds a slot either.
`QUEUE_SETTLE_S` is shared with `device-router/queue_settle.py` so the dispatcher intake
window and the orchestrator threshold can never drift apart.

Also fixed: `dispatcher.pull_results` for a local device read the hard-coded
`C:\AI\jobs-local` path instead of the `DEVICE_ROUTER_JOBS_LOCAL` override, so a test
dispatcher could pull another folder's results. Production behavior is unchanged (the
override is unset there and resolves to the same folder).

## Proof

```
python -m unittest tests/test_hyper_proactive.py -v
python -m unittest tests/test_pipeline_e2e_no_idle.py -v
```

`tests/test_pipeline_e2e_no_idle.py` runs one new plan (4 work pieces + 1 phase-2 check piece)
through the real `orchestrator.advance`, the real `device-router/dispatcher.py` (`D().tick()`
intake, push_brief into the dispatcher inbox, collect, self-review gate) and
`orchestrator.write_summary`, with temp folders and a fake worker report/result only:

1. `advance` returns 4: all four ready pieces are queued in one tick (before the fix it
   returned 2 and the test fails with `AssertionError: 2 != 4`).
2. One dispatcher tick intakes the 4 briefs and launches all 4 (2 on each worker).
3. The fake workers write `output.txt` and a `Verdict: PASS` result with a self-score of 9.2
   and 5 loops; the next dispatcher tick collects and the self-review gate moves all 4 jobs to
   `ready-for-qa` with a `review.md` verdict.
4. The next `advance` queues the phase-2 check piece at once; after it passes, `advance`
   marks the plan `done` (5/5) and `write_summary` reports `## W-E2E-1: done (5/5)` /
   `Verdict: PASS`.

## Live activation: TRACKED FOLLOW-UP, not done end to end

Publishing this change to `main` is not activation. This section is an open follow-up on
the orchestrator host (NUC 1); do not call the change live until the check below passes
there. A worker cannot update or verify the NUC 1 files.

The orchestrator on NUC 1 runs `orch_loop.py --root C:\AI\orchestrator-home` and spawns
`orchestrator.py` as a fresh subprocess per tick (idle tick every 8 s). `orchestrator.py`
does `import hyper_proactive`, so the updated `hyper_proactive.py` takes effect on the
first tick that starts after the file on disk is replaced. No restart of Hermes is needed
for this module; the loop process itself does not change.

### Rollout steps on NUC 1 (after the PR is published to main)

1. Copy the shared constant file first, unconditionally, to BOTH trees (before
   `hyper_proactive.py`: `hyper_proactive.py` loads it at import time, so a missing file makes
   every orchestrator tick fail):
   - `device-router/queue_settle.py` -> `C:\AI\device-router\queue_settle.py` (beside the dispatcher)
   - `device-router/queue_settle.py` -> `C:\AI\orchestrator-home\device-router\queue_settle.py`
   `hyper_proactive.py` loads the shared constant from `<parents[1]>\device-router\queue_settle.py`
   (that is `C:\AI\orchestrator-home\device-router\queue_settle.py` when the root is
   `C:\AI\orchestrator-home`). Keep both copies identical; the check compares the two values.
2. Copy the updated modules into place:
   - `device-router/dispatcher.py` -> `C:\AI\device-router\dispatcher.py`
   - `orchestrator/hyper_proactive.py` -> `C:\AI\orchestrator-home\orchestrator\hyper_proactive.py`
3. Wait one idle interval (about 8 s) so a tick finishes after the file update.
4. Copy `scripts/admin/orchestrator-loop/check_free_slots_rollout.py` to
   `C:\AI\device-router\check_free_slots_rollout.py` (or run it from a repo checkout on
   NUC 1), then run the rollout check on NUC 1:

```
python C:\AI\device-router\check_free_slots_rollout.py --root C:\AI\orchestrator-home --dispatcher-dir C:\AI\device-router
```

(or from this repo: `python scripts\admin\orchestrator-loop\check_free_slots_rollout.py`,
which defaults to the same two folders).

### What the check verifies and the expected output

The check is read-only. It passes only when every line is `OK:` and the last line is
`ROLLOUT: LIVE`, exit code 0:

```
host: NUC  ...  root: C:\AI\orchestrator-home  dispatcher: C:\AI\device-router
OK: live hyper_proactive.py has free_slots_for and the shared QUEUE_SETTLE_S import (...)
OK: shared constant file resolves beside the live orchestrator tree (...\device-router\queue_settle.py)
OK: live free_slots_for matches the 14-slot/92% gate math: got [2, 0, 14, 0, 0], want [2, 0, 14, 0, 0]
OK: live dispatcher has the shared constant file with QUEUE_SETTLE_S (...\queue_settle.py: 3.0)
OK: live dispatcher.py imports QUEUE_SETTLE_S from queue_settle (...)
OK: orchestrator and dispatcher settle thresholds agree: 3.0 == 3.0
OK: loop heartbeat is fresh: age 0.6 s (<= 30 s), state 'watching', ticks N, last_tick_rc 0
OK: next tick picked up the updated file: last_tick_finished <epoch> > hyper_proactive.py mtime <epoch> (delta ... s)
OK: loop log present (...\orch-loop.log)
ROLLOUT: LIVE (live files updated and a tick picked them up with rc 0 on this host)
```

Exit 1 (`ROLLOUT: NOT LIVE`) with `FAIL:` lines means the change is not live yet: the live
files differ, the shared constant does not resolve or disagrees, the loop heartbeat is
stale, `last_tick_rc` is not 0, or no tick has finished after the file update. `last_tick_rc`
of 0 with `last_tick_finished` after the file mtime is the proof of next-tick pickup.

The check was also run against a temp fixture (repo copies, fake heartbeat and log) on
NUC 3 at 2026-12-28 04:05 PT: good fixture returned `ROLLOUT: LIVE` (exit 0), a heartbeat
whose tick finished before the file mtime returned `ROLLOUT: NOT LIVE` (exit 1), and a
missing shared constant file returned `ROLLOUT: NOT LIVE` (exit 1).

### Observed result on the worker host (NUC 3)

Run at 2026-12-28 04:04 PT on the worker that wrote this note (NUC 3, Windows):

```
python scripts/admin/orchestrator-loop/check_free_slots_rollout.py --root C:\AI\orchestrator-home --dispatcher-dir C:\AI\device-router
NOT ON ORCHESTRATOR HOST: C:\AI\orchestrator-home\orchestrator\hyper_proactive.py not found on this host
Run this check on NUC 1 (the orchestrator host) after the merged files are copied there.
ROLLOUT: UNKNOWN (must be checked on the target machine; not live until it passes there)
```

Exit code 2. `C:\AI\orchestrator-home` and `C:\AI\orchestrator` do not exist on NUC 3, so
the worker host cannot update or verify the live orchestrator. The rollout check must be
run on NUC 1 after the files are copied there, and this change is not live until it
reports `ROLLOUT: LIVE`.
