# 01 — Acer: disable the Acer Care Center task before its 02:37 run

- Fix covered: 1 (Acer reboot block) — residual risk
- Machine: Acer only
- Status: PROPOSAL, not run by the A4 review

## What

Disable the scheduled task `AcerCMUpdateTask2.1.20072` (Acer Care Center / Amundsen, action `"C:\Program Files (x86)\Acer\Amundsen\2.1.20072\AWC.exe" /task`, daily trigger, next run 2026-12-17 02:37:54) after exporting its XML to a backup folder.

## Why

The Dec 16 fix disabled the five Acer update/scan tasks (AcerUpdIA, AcerUpdSmall, AcerWin11Upgrade4am, AcerWuScan, AcerWuSmall) and left Windows Update blocked by policy (AUOptions=2, NoAutoRebootWithLoggedOnUsers=1, active hours 17:00-11:00, wuauserv stopped). But `AcerCMUpdateTask2.1.20072` is still `Ready` and fires at 02:37:54 tonight from the OEM Care Center path. It is not Windows Update, but it is an unattended updater running inside tonight's window, so disabling it removes the last scheduled updater that could install a driver or prompt for a restart.

## Exact steps (at merge time, on Acer, elevated PowerShell)

1. Copy `01-acer-disable-cmupdate-task.ps1` to Acer (or run it from this repo path over the share).
2. Run:
   `powershell -NoProfile -ExecutionPolicy Bypass -File .\01-acer-disable-cmupdate-task.ps1`
   It exports the task XML to `C:\hermes\home\backups\acer\task-AcerCMUpdateTask2.1.20072.xml`, then calls `Disable-ScheduledTask -TaskName 'AcerCMUpdateTask2.1.20072'` and prints the new state.
3. Verify:
   `Get-ScheduledTask -TaskName 'AcerCMUpdateTask2.1.20072' | Select-Object TaskName,State`
   Expected: `Disabled`.

## Rollback

`Enable-ScheduledTask -TaskName 'AcerCMUpdateTask2.1.20072'` (or re-import the exported XML).

## Notes

- Needs an elevated session on Acer because the task was created by the OEM installer; the A4 review must not run it (read-only job).
- Optional, not scripted here: if a hard Windows Update pause is also wanted for the night, use Settings > Windows Update > "Pause updates for 1 week" (sets `UX\Settings\UxOption=1` + `PauseUpdatesExpiryTime`); the current block already keeps WU from installing/restarting tonight, as shown in `tune/reviews/cleanup-fixes-review.md` section 1.

STATUS (Retard, Dec 16 2026 ~10:40 PM PT): ALREADY APPLIED by the parent agent. AcerCMUpdateTask2.1.20072 is Disabled; its XML backup is at C:\Users\Public\task-backup on the Acer. Do not apply again at merge (the script exits early if already Disabled).
