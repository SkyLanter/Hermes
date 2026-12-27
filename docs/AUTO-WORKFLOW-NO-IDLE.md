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

## Live activation

Merging to `main` is not activation. The orchestrator on NUC 1 loads `hyper_proactive.py`
when its tick subprocess starts (`orch_loop.py` spawns `orchestrator.py` per tick), so the
change takes effect on the next tick after the file is updated on NUC 1. A worker cannot
update or verify the NUC 1 files; that rollout check is a follow-up on NUC 1.
