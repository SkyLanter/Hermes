# Worker start: breakaway failure and non-elevated interactive launch

## Symptom

Worker jobs die within seconds with:

    Error: Gateway inaccessible: windows_breakaway_unavailable (WinError 5: Access is denied)

## Root cause

On Windows, Task Scheduler runs a task's process inside a job object that does not set
`JOB_OBJECT_LIMIT_BREAKAWAY_OK`. The device-router worker was started two ways, and both break:

1. **Startup folder launcher** (`scripts/admin/startup-vbs/AI-device-router-worker.vbs`)
   used an elevation verb, so the worker ran elevated. The Hermes gateway client refuses
   an elevated client (`client_elevated`).
2. **Limited scheduled tasks** (`HermesWorkerLimited`, `HermesWorkerDesk`) ran the worker
   non-elevated but inside the Task Scheduler job object. `worker.py` spawns the Hermes
   CLI with `CREATE_BREAKAWAY_FROM_JOB` (`0x01000000`). Inside a job that refuses
   breakaway, `CreateProcess` fails with WinError 5, and the gateway client reports
   `windows_breakaway_unavailable`.

Reproduced on NUC2 with a temporary Limited Interactive scheduled task probe: inside the
task's job object, a spawn with `CREATE_BREAKAWAY_FROM_JOB` fails with WinError 5 while
the same spawn without the flag succeeds.

## Fix

- `device-router/worker_launch.py`: `spawn_worker_child()` tries the breakaway spawn first
  and, on WinError 5 only, retries once without `CREATE_BREAKAWAY_FROM_JOB` so the job
  still starts inside the parent job. Other spawn errors are not retried.
- `scripts/admin/startup-vbs/AI-device-router-worker.vbs`: launches the worker with
  `ShellExecute` and the default `open` verb from the Startup folder, so the worker runs
  non-elevated (medium integrity) in the normal interactive desktop session, with no Task
  Scheduler job object. Its children can then use breakaway normally.
- `scripts/admin/worker-start/install-worker-start.ps1`: copies the non-elevated Startup
  launcher into the user's Startup folder and removes the `HermesWorkerLimited` and
  `HermesWorkerDesk` scheduled tasks. It does not stop or start a running worker.

After PR #67 (`device-router/worker.py`) merges, its two raw `subprocess.Popen` calls that
pass `CREATE_BREAKAWAY_FROM_JOB` should call `worker_launch.spawn_worker_child()` so a
worker that still lands in a restricted job starts jobs in-job instead of failing.

## Verification

    python device-router/tests/test_worker_breakaway.py

On Windows the test creates a real job object without breakaway and checks that the legacy
spawn fails with WinError 5 and `spawn_worker_child()` succeeds with mode `in_job`. On
non-Windows hosts the job-object cases skip; flag logic and launcher file checks still run.

## Language note

Python, VBScript and PowerShell are used because the worker start path is already Python
and the Startup/scheduled-task launchers are VBScript and PowerShell. A Rust binary would
add a new component to the Windows logon path without changing the job-object behavior.
