# Worker job child breakaway: gateway spawn fix (`windows_breakaway_unavailable`)

## Symptom

Worker jobs fail while starting the Hermes gateway:

    Error: Gateway inaccessible: windows_breakaway_unavailable (WinError 5: Access is denied)

## Root cause (measured on NUC2, Windows 11, Dec 27 2026)

The device-router worker (`worker.py`) starts each Hermes job CLI with
`CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP | CREATE_BREAKAWAY_FROM_JOB`
(`0x08000000 | 0x00000200 | 0x01000000`). Under the Task Scheduler
`HermesWorkerLimited` task that spawn succeeds, but the breakaway child lands in the
outer logon-session job object. Measured on NUC2: that outer job has limit flags `0`
and does **not** set `JOB_OBJECT_LIMIT_BREAKAWAY_OK`.

When the Hermes CLI job then starts its gateway daemon, the gateway client detaches it
with `windows_detach_popen_kwargs()` which also uses `CREATE_BREAKAWAY_FROM_JOB`.
From a job without `BREAKAWAY_OK`, `CreateProcess` refuses that flag with
`WinError 5: Access is denied`, which Hermes reports as
`windows_breakaway_unavailable`.

Reasons the simple alternatives do not fix it at the source:

- Retrying the gateway spawn without the breakaway bit (a fallback) starts the gateway
  inside a job it can never leave; every later detached spawn (restart watcher, update
  relaunch) fails the same way.
- Removing `CREATE_BREAKAWAY_FROM_JOB` from the worker's own spawn does not help: a
  plain child of the Task Scheduler job silently breaks away into the same
  no-breakaway outer job.

## Fix

`device-router/worker_job_spawn.py` exports `spawn_job_child(argv, **popen_kwargs)`:

1. creates a worker-owned job object with `JOB_OBJECT_LIMIT_BREAKAWAY_OK` (`0x0800`)
   and **no** `KILL_ON_JOB_CLOSE`, so long jobs still outlive a worker restart;
2. starts the Hermes job CLI suspended with `CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP`
   (no `CREATE_BREAKAWAY_FROM_JOB`), binds it to that job with
   `AssignProcessToJobObject`, then resumes it with `NtResumeProcess`.

The Hermes job CLI now runs in a job that permits breakaway, so its gateway spawn with
`CREATE_BREAKAWAY_FROM_JOB` succeeds and the gateway detaches normally. The worker
itself stays non-elevated.

On non-Windows platforms `spawn_job_child` is a plain `subprocess.Popen` pass-through.

### Wiring into `worker.py` (after PR #67 lands `device-router/worker.py`)

Copy `device-router/worker_job_spawn.py` next to `worker.py` (`C:\AI\device-router\`)
and replace the two raw spawns that pass `CREATE_BREAKAWAY_FROM_JOB`:

```python
from worker_job_spawn import spawn_job_child

# in start_job() (was worker.py lines 1437-1438):
p = spawn_job_child(cmd, cwd=str(d / "work"), env=env, stdout=out, stderr=err,
                    stdin=subprocess.DEVNULL)

# in the B5 fallback relaunch (was worker.py lines 1227-1228):
p2 = spawn_job_child(cmd, cwd=meta["cwd"], env=meta["env"], stdout=out, stderr=err,
                     stdin=subprocess.DEVNULL)
```

Do not pass `creationflags`: `spawn_job_child` sets the flags (it also strips
`CREATE_BREAKAWAY_FROM_JOB` if given, because the child must land inside the worker job).

## Verification

    python device-router/tests/test_worker_job_spawn.py -v

Observed on NUC2 (Windows 11, non-elevated `skyla` user, Dec 27 2026):

- legacy flags inside a no-breakaway job: `WinError 5: Access is denied`
  (the pre-fix `windows_breakaway_unavailable` failure);
- `spawn_job_child` child job flags `0x800`; the child's own spawn with
  `GATEWAY_DETACH_FLAGS` succeeds;
- end-to-end: the child (elevated=false) called
  `spawn_unmanaged_gateway` for an isolated home and the gateway reached
  `gateway_state=running` with a live pid.

On non-Windows CI runners the Win32 probes skip; constant and pass-through tests run.

## Language note

Python is used because `worker.py` and its tests are Python; a Rust binary would add a
new component to the logon path without changing the job-object behavior.
