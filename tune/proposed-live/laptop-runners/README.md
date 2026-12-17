# laptop-runners (Batch C2) - merge-time package, NOT run in the test job

Makes the Scar and Acer device-router workers survive reboots and SSH sessions ending, and lets the live
dispatcher restart a dead laptop worker over SSH. Everything in this folder is a merge-time change for
`C:\AI\device-router` on the NUC and for Scar/Acer; the test job does not run any of it.

Files:

| File | Purpose |
|---|---|
| `install-laptop-runner-task.ps1` | Run ON Scar and ON Acer. Registers per-user task `DeviceRouterWorker`: at logon + every 5 min, IgnoreNew, restart on failure, runs `pythonw.exe C:\AI\device-router\worker.py` detached. Backs up any existing task XML first. |
| `uninstall-laptop-runner-task.ps1` | Run ON Scar and ON Acer. Stops/unregisters the task, restores the backed-up XML if there was one, optional `-StopWorker`. |
| `check-laptop-runners.ps1` | Run on the NUC. Read-only SSH check: worker process, heartbeat age, task state, last worker.log line. Exit 0 when both laptops have a live worker and fresh heartbeat. |
| `restart-dead-worker.patch` | Unified diff against live `C:\AI\device-router\dispatcher.py` (generated from a copy). Adds `auto_restart_worker` (default **false**), `restart_cooldown_s` (300), `restart_task_name` (`DeviceRouterWorker`) and `maybe_restart_worker()`: when a remote device's report is missing or says `worker_alive=false`, the dispatcher runs `ssh <host> schtasks /Run /TN DeviceRouterWorker` at most once per cooldown. Never touches the local NUC worker; skipped while `PAUSED`/`STOP` exist. |

## Why (diagnosis, 2026-12-16, read-only)

- NUC -> Scar SSH: 10/10 read-only commands succeeded; NUC -> Acer: 10/10 succeeded. The old
  `exec request failed on channel 0` in `C:\AI\shared\hermes-tuning\audit\out-laptops.txt:1251` did not
  reproduce.
- Workers at 22:51 PT: Scar pid 26276 (started 18:38:44), Acer pid 10320 (started 18:38:59), both
  `pythonw.exe C:\AI\device-router\worker.py`, heartbeats fresh, `worker_alive: true`, `running: 0`.
- Both 18:38 workers were started by hand/SSH (`parent` ssh-session PIDs 19500/8620 already gone). No
  `DeviceRouterWorker` task exists on either laptop - so a reboot or logoff leaves the runner down.
- Live `dispatcher.py` `report()` (lines 105-113) runs `worker.py --report` over SSH each tick; it reads the
  laptop's `C:\AI\device-router\heartbeat.json` (`worker_alive` = heartbeat age < 30 s). The live dispatcher
  has NO code to start/restart a laptop worker (searching live `dispatcher.py` for `schtasks`,
  `Start-Process`, `subprocess.Popen` or `restart` finds nothing), and `device_check` line 587 rejects a
  device whose report has `worker_alive=false` (`return False, "worker not running"`), so a dead laptop simply
  stays offline until someone starts it manually.

## Merge-time steps (in order)

### 0. Backups (NUC + laptops)

On the NUC:
```powershell
$ts = Get-Date -Format 'yyyyMMdd-HHmmss'
Copy-Item C:\AI\device-router\dispatcher.py ("C:\AI\device-router\backup\dispatcher.py." + $ts)
Copy-Item C:\AI\device-router\config.json   ("C:\AI\device-router\backup\config.json." + $ts)
```
On Scar and Acer (via SSH, read-only copy):
```powershell
ssh scar "Copy-Item C:/AI/device-router/worker.py C:/AI/device-router/worker.py.bak"
ssh acer "Copy-Item C:/AI/device-router/worker.py C:/AI/device-router/worker.py.bak"
```
- `install-laptop-runner-task.ps1` backs up any existing `DeviceRouterWorker` task XML to
`C:\AI\device-router\task-backup\DeviceRouterWorker.<stamp>.xml` before changing anything.
  The three .ps1 files were syntax-checked on the NUC with `[scriptblock]::Create` (all `SYNTAX_OK`), and the
  task object built with the same New-ScheduledTask* calls without registering it showed: 2 triggers
  (at-logon + once) both repeating `PT5M` indefinitely (`Duration=''`), `MultipleInstances=IgnoreNew`,
  `RestartCount=3` / `RestartInterval=PT1M`, execution limit `PT0S` (unlimited), `Hidden=True`,
  `LogonType=Interactive`, `RunLevel=Limited`. The install itself was not run (merge-time only).

### 1. Install the runner task on both laptops (one at a time)

Copy the two .ps1 files to the laptop (e.g. to `C:\AI\device-router\`) or run them over SSH:
```powershell
scp tune\proposed-live\laptop-runners\install-laptop-runner-task.ps1 scar:C:/AI/device-router/
scp tune\proposed-live\laptop-runners\install-laptop-runner-task.ps1 acer:C:/AI/device-router/
ssh scar "powershell -NoProfile -ExecutionPolicy Bypass -File C:/AI/device-router/install-laptop-runner-task.ps1 -Start"
ssh acer "powershell -NoProfile -ExecutionPolicy Bypass -File C:/AI/device-router/install-laptop-runner-task.ps1 -Start"
```
`-Start` runs the task once. If the old SSH-started worker is still alive, `worker.py` sees its live
`worker.pid` and the task's copy exits at once (no duplicate). To hand the worker over to the task cleanly,
either wait for it to die and let the 5-min repeat start it, or stop the old worker explicitly and run
`schtasks /Run /TN DeviceRouterWorker`. The installer prints `BACKUP=...`, `TASK_REGISTERED ...`,
`TASK_STARTED` / `NOTE_WORKER_ALREADY_RUNNING`, `INSTALL_DONE`.

### 2. Patch the live dispatcher (NUC, while the dispatcher is stopped by whoever restarts it)

```powershell
cd C:\AI\device-router
git apply --check C:\AI\shared\hermes-tuning\repo\tune\proposed-live\laptop-runners\restart-dead-worker.patch
git apply C:\AI\shared\hermes-tuning\repo\tune\proposed-live\laptop-runners\restart-dead-worker.patch
python -m py_compile C:\AI\device-router\dispatcher.py
```
(Alternative: `patch --binary -p1 < ...\restart-dead-worker.patch` from `C:\AI\device-router`; plain `patch -p1`
without `--binary` refuses CRLF context lines. `git apply` is the recommended command.)

Then enable the feature in `C:\AI\device-router\config.json` (leave it off until step 1 is done on both
laptops):
```json
"auto_restart_worker": true,
"restart_cooldown_s": 300,
"restart_task_name": "DeviceRouterWorker"
```
Defaults are false / 300 / `DeviceRouterWorker`, so the patch alone changes no behaviour. Restart the live
dispatcher as usual at merge time (only after both laptop tasks exist).

### 3. Verify on the NUC (read-only)

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File <this folder>\check-laptop-runners.ps1
```
Expect for each laptop: `reachable : YES`, `worker process : pid=...`, `heartbeat : age=<90s`,
`task : state=Running last_result=0 next_run=...`, `verdict : OK`, final line `ALL LAPTOP RUNNERS OK`.
The check script uses `C:\Windows\System32\OpenSSH\ssh.exe` explicitly (a PowerShell `ssh` lookup on the NUC
can hit an app-bundled ssh.exe that fails with Access denied) and sends its remote read-only probe with
`powershell -EncodedCommand` so quoting and stdin line handling cannot break it.
Dispatcher log check after a restart attempt (only when a worker was actually dead):
`Select-String -Path C:\AI\device-router\dispatcher.log -Pattern "WORKER-RESTART"`.

### Test-job verification (already run, no live changes)

From `C:\AI\shared\hermes-tuning\repo` on branch `tune`:
```powershell
python tune\test-dispatcher\tests\test_batch_a.py
python tune\test-dispatcher\tests\test_batch_c1.py
python tune\test-dispatcher\tests\test_batch_c2.py
python tune\tools\overflow-sim.py
powershell -NoProfile -ExecutionPolicy Bypass -File tune\proposed-live\laptop-runners\check-laptop-runners.ps1
```
`overflow-sim.py` is deployed to the test tools folder with
`powershell -NoProfile -ExecutionPolicy Bypass -File tools\deploy-test.ps1 -Part tools`
(`C:\AI\shared\hermes-tuning\tools\overflow-sim.py`). The patch was checked from a copy in the job folder:
`git apply --check` and `patch --binary -p1` both apply it cleanly to a copy of live `dispatcher.py`.

## Known limits (honest)

- The install and uninstall scripts were NOT executed in the test job (merge-time only, laptops are read-only):
  they were syntax-checked with `[scriptblock]::Create` and the task object was built on the NUC without
  registering it (values recorded under step 0). Registering/starting the task is the first real test at merge.
- Reboot/logoff survival cannot be tested without rebooting, so the post-reboot steps above are the merge-time
  check list.
- `restart-dead-worker.patch` was applied and compiled only on a COPY of live `dispatcher.py` in the job folder
  (also `git apply --check` clean); it was not applied to live. It is off by default (`auto_restart_worker: false`)
  until the config is changed at merge.
- The laptop workers found at diagnosis time were started over SSH (no scheduled task), so without this package
  a reboot or logoff leaves them down until restarted by hand.

## Rollback

1. Dispatcher: stop it, restore `backup\dispatcher.py.<ts>` over `C:\AI\device-router\dispatcher.py`,
   remove `auto_restart_worker` from `config.json` (or leave it; the old code ignores unknown keys), restart.
2. Laptops: on each laptop
   `powershell -NoProfile -ExecutionPolicy Bypass -File uninstall-laptop-runner-task.ps1`
   (restores the pre-install task XML if one existed; otherwise leaves no task). Add `-StopWorker` only if
   you also want the task-started worker process stopped (it checks the pid in `worker.pid` has `worker.py`
   on its command line first). Put the old `worker.py.bak` back only if `worker.py` itself was changed
   (this package does not change it).

## Post-reboot check steps (cannot be tested tonight - no reboots allowed)

After the next planned reboot (or logon) of Scar / Acer, from the NUC:

1. `ssh scar "hostname; Get-Date"` and `ssh acer "hostname; Get-Date"` (reachable again).
2. Run `powershell -NoProfile -ExecutionPolicy Bypass -File <this folder>\check-laptop-runners.ps1`.
   Expect on both laptops: `TASK_STATE=Running`, `TASK_LAST_RUN` at logon (or within the last 5 min),
   `TASK_LAST_RESULT=0`, a `worker.py` process with `WORKER_STARTED` after boot, `heartbeat age < 90s`.
3. On each laptop confirm the trigger fired at logon with no user console window open:
   `ssh scar "Get-ScheduledTaskInfo -TaskName DeviceRouterWorker | Format-List LastRunTime,LastTaskResult,NextRunTime"`.
4. Queue or wait for one job routed to a laptop and confirm the live dispatcher reports it and the job
   completes (`worker.py --report` over SSH shows `worker_alive: true`, `running: 0` after it finishes).
5. Failure drill (optional, merge time): have the laptop's worker stopped (not while a job runs), wait one
   dispatcher tick, then check `dispatcher.log` for `WORKER-RESTART <name> rc=0 ... OK` and that
   `check-laptop-runners.ps1` shows a fresh worker PID within ~15 s (task run + worker start + heartbeat).
   Confirm no second attempt inside `restart_cooldown_s`.
