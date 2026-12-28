# Worker stall timeout + refusal-router max-wait patch (W-20261227-183833-85b61f)

Not merged. Live workers and the live refusal-router plugin are NOT protected until this is reviewed and rolled out.

Patch base: repo-B7 tune-B7 commit 3e34e1e (tune/test-dispatcher/worker.py, tune/proposed-live/worker-reconciled.py,
tune/proposed-live/dispatcher-merge-plan.md, tune/proposed-live/refusal-router-max-wait/, tests).

Apply on the tune repo (never directly to a live worker):
    git apply worker-stall-timeout.patch
or apply the single worker.py/worker-reconciled.py hunks to the live-build source and rebuild with
dispatcher-merge-plan.md section 12.

Contents:
- worker.py: stall timeout kills a stuck first model call (process tree) and relaunches with bounded retries;
  first-reply gate (only jobs with no model reply yet) that ignores Hermes's interrupt failure copy
  ("Your request was not processed...") left by a killed attempt, so a relaunched attempt stays guarded;
  persistent hold cycles across requeues ending in a terminal parked state (STALL-PARK, no requeue);
  adopted jobs killed and requeued; kill-failure and exit-race gates; live-only delta carried
  (ctx196/ctx196b/ollama/low reasoning/vercel provider pin); proc_tree job-object cleanup, and
  prepare_flags drops CREATE_BREAKAWAY_FROM_JOB when the current process is in a job that does not
  allow breakaway (test_reap_tree passes inside job objects).
- refusal-router max-wait patch (all_limited_max_wait_s, default 1800 s) and its test.
- test_worker_stall_timeout.py: 6/6 pass on the fixed worker (adds the interrupt-copy regression test),
  0/2 on the unfixed live worker.
- Real CLI + gateway sandbox proof (job o-a3fb78a8da9a-p4s5r1 evidence): real Hermes CLI through a real
  standalone gateway and the real refusal-router wait path (all providers limited) -> STALL detected,
  CLI killed, gateway turn interrupted (client_gone / router INTERRUPTED), job relaunched, then parked.
