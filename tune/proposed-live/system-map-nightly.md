# Proposed live: system-map nightly refresh (NOT scheduled)

Status: proposal only. Nothing is scheduled, no cron entry and no scheduled task is created by
Batch B. Apply at merge, after Boss approves.

## What runs nightly (on the NUC, local)
1. `C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe C:\AI\shared\hermes-tuning\tools-B\system_map\gen_system_map.py`
   rewrites the FACTS block in the deployed system-map skill and in the vault SYSTEM-MAP note.
   It reads only the live configs (profiles, refusal-router, live/test dispatcher configs,
   device-router status; key names only, never values). Exit 1 when it reports DRIFT.
2. `gen_system_map.py --check` after the deploy step; exit 0 means every copy matches the configs.
3. Deploy the refresh into the places the live skills/vault use (at merge the deploy target is
   the live skill folder and the live vault `06-SYSTEM\SYSTEM-MAP.md`; in the test copy it is
   `C:\hermes\home\profiles\hermes-tune\skills\tuning\system-map\` and
   `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\06-SYSTEM\SYSTEM-MAP.md`).

## Merge-time schedule (write only after approval)
Windows Task Scheduler task on the NUC, daily at 03:30 local, run as the current user, no admin:

    schtasks /Create /TN "Hermes system-map nightly" /SC DAILY /ST 03:30 /F ^
      /TR "powershell -NoProfile -ExecutionPolicy Bypass -File C:\hermes\home\jobs\games\system-map-nightly.ps1"

The wrapper script is a proposed-live file; it would run the three steps above and append the
one-line result (OK / DRIFT count / STALE count) to
`C:\AI\shared\hermes-tuning\b\reports\system-map-nightly.log`.

## Why nightly
- Config edits are rare (router.yaml hot-reloads on save), so a daily refresh plus
  `gen_system_map.py --check` before each review is enough. If DRIFT shows up, the
  hand-written rules in the system-map skill need the same edit as the config.
- Cheap: the generator is local, reads a handful of small YAML/JSON files, makes no model
  calls and never prints secrets.
- Stop it any time with `schtasks /Delete /TN "Hermes system-map nightly" /F`.
