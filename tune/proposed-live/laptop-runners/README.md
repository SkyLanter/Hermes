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

The authoritative single sequence is `..\dispatcher-merge-plan.md` section 13 (job R2-PLAN): laptop-side work is
section 12.3 (profile, tools and worker install per laptop) and 12.4 (E-9 tasks + worker start); the ONE unpause
point is section 8.2. Do not unpause after step 1-4 below in isolation. In short:

1. Pause the queue and stop the live router first (plan sections 3-4, final backup).
2. Section 12.1b stages and installs the live tools dir; section 12.2 installs the NUC worker; on each laptop
   section 12.3 stops the old worker, runs `setup-laptop-slave-profile.ps1 -Apply`, installs the same tools dir
   and worker build with per-machine backups and hash checks, then section 12.4 registers the E-9 tasks
   (`HermesMerge-HermesGateway`, `HermesMerge-DeviceRouterWorker`) and starts the worker.
3. Dispatcher build + config reconcile + start (plan sections 5-7), then the controlled tiny-stub smoke and the
   single unpause in plan sections 8.1-8.2 and the laptop smoke in 8.4.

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
