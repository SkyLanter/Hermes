# Proposed live (merge-time, NOT run by this job): laptop runners + dead-worker restart

Status: PROPOSED. Nothing here was applied to a laptop (laptop access in this job was READ-ONLY).

## One task name, one installer (R1-C C3)

The single laptop task name is **`HermesMerge-DeviceRouterWorker`**. It is registered by
`repo-D\merge-scripts\E-9-laptop-autostart` (`E-9-apply.ps1`, together with `HermesMerge-HermesGateway`).
This package no longer ships an installer of its own: the earlier C2 `install-laptop-runner-task.ps1` /
`uninstall-laptop-runner-task.ps1` (which registered the legacy name `DeviceRouterWorker`, a legacy name kept
only for E-9's rename handling) were removed so there is one owner and no duplicate task.

E-9 handles a laptop that still has the legacy name: if the legacy task exists and the HermesMerge task does not,
E-9 backs up the legacy task XML to `backups\merge-<ts>\E-9\tasks\`, registers the HermesMerge task from the same
program/arguments, verifies it, then unregisters the legacy task (no duplicates; rollback restores it).

## Files in this package

- `check-laptop-runners.ps1` - READ-ONLY check over SSH from the NUC (process, heartbeat, task state, log tail).
  Reports the `HermesMerge-DeviceRouterWorker` task; changes nothing, starts/stops nothing.
- `restart-dead-worker.patch` - OPT-IN (`"auto_restart_worker": false` by default) dispatcher patch: when a
  remote laptop report is missing or `worker_alive=false`, run `schtasks /Run /TN HermesMerge-DeviceRouterWorker`
  over SSH at most once per `restart_cooldown_s`. Never touches the NUC worker and never runs while PAUSED.
  The default task name is `HermesMerge-DeviceRouterWorker` (`restart_task_name`), matching E-9.
- `README.md` - this file.

## Laptop Hermes profile (R1-C C2)

Laptop jobs must run in the `hermes-slave` profile (never the default profile). Neither laptop has it today:
see `..\laptop-profile\README.md` for the read-only evidence per laptop, the decision (clone `HARD` ->
`hermes-slave`), the exact merge-time steps, backups and rollback (`setup-laptop-slave-profile.ps1`).
The dispatcher side is unchanged by this: the worker (REWORK1 B reconciled `worker.py`, same as
`..\slave-jobs\worker.py.patch`) reads `job_profile` from `worker.json` and refuses a missing/`default` value.

## Merge order (Retard)

1. Pause the queue; stop the laptop workers (merge window).
2. E-9-laptop-autostart on Scar and on Acer (registers `HermesMerge-HermesGateway` and
   `HermesMerge-DeviceRouterWorker`; backs up/replaces a legacy-name task).
3. `laptop-profile\setup-laptop-slave-profile.ps1 -Apply` on Scar and on Acer (creates `hermes-slave` from
   `HARD`, backs up `worker.json`, adds `"job_profile": "hermes-slave"`).
4. Deploy the reconciled worker + the dispatcher build (Batch A + this batch), then unpause and run the
   smoke jobs listed in the main merge plan.

## Post-reboot check steps

1. `powershell -NoProfile -ExecutionPolicy Bypass -File check-laptop-runners.ps1` (from the NUC) - exit 0,
   both hosts show a worker pid, heartbeat age <= 90 s and task `HermesMerge-DeviceRouterWorker` Ready.
2. `Get-ScheduledTask -TaskName 'HermesMerge-DeviceRouterWorker'` on the laptop: State Running, last result 0.
3. Confirm the heartbeat `worker.log` START line shows `profile=hermes-slave`.

## Rollback

- Dispatcher restart patch: keep `"auto_restart_worker": false` (or remove the key) - nothing restarts.
- E-9: `E-9-rollback.ps1` (repo-D) unregisters the HermesMerge tasks and restores the backed-up legacy task
  and startup VBS.
- Profile: `setup-laptop-slave-profile.ps1 -Rollback -RollbackStamp <stamp>` removes the created
  `hermes-slave` profile dir and restores the backed-up `worker.json` byte-for-byte.

## Backups

- E-9 keeps its own backups under `backups\merge-<ts>\E-9\` (task XML + manifest).
- `setup-laptop-slave-profile.ps1` writes `C:\hermes\home\backups\laptop-slave-<stamp>\` with
  `worker.json` (pre-change copy), `manifest.json` (hashes, created flags) before changing anything.
- Never copy `.env` / credential files into a backup: the clone reads `HARD`'s `.env` in place; only the
  new profile directory holds its own copy (same machine, same user), and no secret value is printed.
