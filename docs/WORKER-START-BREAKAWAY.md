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
  **Scope note: this helper is not wired into `worker.py` yet.** `worker.py` is not in this
  branch (PR #67 owns it), so nothing calls `spawn_worker_child()` in the real worker path
  and the in-job retry fallback is inactive until PR #67 wires it. This PR does not fix the
  in-job spawn path on its own; the active fix here is the non-elevated Startup launcher.
- `scripts/admin/startup-vbs/AI-device-router-worker.vbs`: launches `worker.py` directly
  with `pythonw.exe` through `ShellExecute` and the default `open` verb from the Startup
  folder, so the worker runs non-elevated (medium integrity) in the normal interactive
  desktop session, with no Task Scheduler job object. Its children can then use breakaway
  normally. The launcher has one branch only and does nothing unless both `pythonw.exe`
  and `worker.py` exist.
- `scripts/admin/worker-start/install-worker-start.ps1`: copies the non-elevated Startup
  launcher into the user's Startup folder and lists the `HermesWorkerLimited` and
  `HermesWorkerDesk` scheduled tasks for Boss. It does NOT unregister them by default.
  Unregistering needs both the explicit `-BossApprovedRemoveTasks` switch and a non-empty
  `-ApprovalRow` naming the `Hermes\APPROVALS.md` row that records Boss's OK. It does not
  stop or start a running worker. Before copying, it reads the `pythonw.exe` and
  `worker.py` paths from the launcher and prints a `WARNING: launcher path missing ...`
  line for each path that does not exist, so a missing interpreter or worker is visible
  instead of silently disabling startup. When a legacy task is found it prints a
  `WARNING: legacy scheduled tasks still registered ...` line: if those tasks are enabled,
  the next logon can start a second, task-based worker alongside the Startup launcher and
  the two workers can compete for jobs. Boss removes those tasks himself, or approves
  removal with `-BossApprovedRemoveTasks` plus an `-ApprovalRow`.

## Not wired into worker.py yet

`spawn_worker_child()` is unit tested and ready, but the real worker path does not call it
yet: `device-router/worker.py` is not part of this PR (it is being added in PR #67), and
this branch has no other place that spawns worker job children with
`CREATE_BREAKAWAY_FROM_JOB`. Until PR #67 (or a follow-up) imports `worker_launch` in
`worker.py` and routes its two raw `subprocess.Popen` calls through
`worker_launch.spawn_worker_child()`, the in-job retry fallback is not active. Treat this PR
as the non-elevated Startup launcher fix plus a tested helper, not as an in-job spawn fix.

The test `ClaimAccuracy.test_worker_py_wires_spawn_worker_child_when_present` enforces this:
if `device-router/worker.py` is present on the branch it must call `spawn_worker_child()`;
while it is absent, this doc must keep stating that the helper is not wired yet.

## Verification

    python device-router/tests/test_worker_breakaway.py

On Windows the test creates a real job object without breakaway and checks that the legacy
spawn fails with WinError 5, `is_in_job()` reports True inside the job, and
`spawn_worker_child()` succeeds with mode `in_job`. It also
runs the Startup launcher `.vbs` with `cscript.exe` against a stub `pythonw` stand-in and a
stub `worker.py` in a temp folder, and checks the launch arguments, the working directory,
that it fires once (append-only launch record), and that nothing launches when `worker.py`
is missing. The installer tests cover the default list-only path, the missing-task branch,
the missing-path warning, and the switch plus approval-row guard. On non-Windows
hosts the job-object and `cscript` cases skip; flag logic and launcher file checks still run.
CI runs this file on `ubuntu-latest` (static and flag checks) and on a `windows-latest` job
(`worker start breakaway tests (windows)`) so the job-object, `cscript` and installer tests
run on Windows too.

## Language note

Python, VBScript and PowerShell are used because the worker start path is already Python
and the Startup/scheduled-task launchers are VBScript and PowerShell. A Rust binary would
add a new component to the Windows logon path without changing the job-object behavior.
