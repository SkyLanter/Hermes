# Proposed live (merge-time, NOT run): laptop `hermes-slave` profile (R1-C C2)

Status: PROPOSED. This job only READ the laptops over SSH; nothing here was applied to Scar or Acer, and nothing in
this folder touches live `C:\AI\device-router` or `C:\hermes\home`.

## Question

Do the Scar and the Acer have a `hermes-slave` profile, which profiles do they have, where, and what does the laptop
worker launch today? If not, the merge plan must create it (exact steps + backup/rollback) or route laptop jobs to
the correct existing profile, with code, plan and docs consistent.

## Read-only evidence per laptop (ssh from NUC, 2026-12-17)

Raw transcript: `work\laptop-evidence-raw.txt` of job `20261217-071114-rework1-C` (40 lines, probe ran only
`Get-ChildItem`, `Get-Content`, `Get-CimInstance Win32_Process`, `Get-ScheduledTask`, `Get-FileHash`,
`Select-String` over SSH).

| item | Scar | Acer |
|---|---|---|
| profiles under `C:\hermes\home\profiles` | only `HARD` | only `HARD` |
| `profiles\hermes-slave` dir | absent | absent |
| default profile (`C:\hermes\home\state.db`) | present | present |
| `HARD` profile files | `.env`, `config.yaml` (233 lines, has `model:` and `refusal-router`), `profile.yaml`, `SOUL.md`, `state.db*`, `gateway.lock`, `gateway.parked`, `hwiki.json` | `.env`, `config.yaml` (242 lines, has `model:` and `refusal-router`), `profile.yaml`, `SOUL.md`, `state.db*`, `gateway.lock`, `gateway.parked`, `hwiki.json` |
| live `C:\AI\device-router\worker.py` | sha256 `021c3a474675`, 27870 B, 0 hits for `job_profile` | same sha256 `021c3a474675`, 27870 B, 0 hits for `job_profile` |
| launch line today (line 610) | `cmd = list(cfg["hermes_cmd"]) + (["-p", "hard"] if hard else []) + ["-z", build_job_prompt(...)]` | same line 610 |
| `worker.json` today | `hermes_cmd: ["...\WindowsApps\hermes.exe"]`, `hermes_home: "C:\hermes\home"`, **no `job_profile`** | `hermes_cmd: ["C:\hermes\payload\venv\Scripts\python.exe", "-m", "hermes_cli.main"]`, `env.PYTHONPATH: "C:\hermes\payload\hermes-agent"`, `hermes_home: "C:\hermes\home"`, **no `job_profile`** |
| running worker | `pythonw.exe C:\AI\device-router\worker.py` pid 26276 (hand-started) | same, pid 10320 |
| scheduled tasks | `HermesMerge-HermesGateway` absent, `HermesMerge-DeviceRouterWorker` absent, legacy `DeviceRouterWorker` absent; only `Hermes_Gateway_7f8abc43` Ready | same |
| `hermes.exe` on PATH | yes (`WindowsApps\hermes.exe`) | no (worker uses the payload venv `-m hermes_cli.main`) |

What that means today: with the old worker, hard laptop jobs run `-p hard` and **easy laptop jobs run with no `-p`
-> the default profile**, and there is no `hermes-slave` profile on either laptop. The laptops' `worker.py` is
byte-identical to the NUC live worker (`C:\AI\device-router\worker.py`, same sha256 `021c3a474675`), so the same
worker change that gives NUC `job_profile` support applies to the laptops (`..\slave-jobs\worker.py.patch`;
REWORK1 B owns the reconciled `worker.py` and C5).

## Decision

Create `hermes-slave` on each laptop by cloning the working job profile `HARD` (same machine, known-good
`config.yaml` with the refusal-router plugin and model DeepSeek V4.1 Flash 1214, `.env`, `SOUL.md`, `skills`,
`plugins`, `memories`, `hooks`, `platforms`, `skins`), and point the laptop `worker.json` at it
(`"job_profile": "hermes-slave"`). `HARD` is left untouched and keeps serving as the hard-profile reference; the
default profile is never used for jobs. This matches NUC, where `hermes-slave` is the job profile and `hermes-tune`
is the test-only exception.

Not copied into the clone: `state.db*` (sessions/memory DB), locks, `logs`, `sessions`, `cron` (jobs must not run
scheduled tasks under the laptop job profile), caches, `backups`, `telemetry`, `pairing`, `plans`, `projects.db`,
`plugin-data`, `runtime`, `workspace`, and old `*.bak-*` files.

Why not route laptop jobs to `HARD` instead: production queue workers must require `hermes-slave` (Astra review);
reusing `HARD` would make laptop jobs indistinguishable from the hard-profile reference and would leave the queue
worker on a non-production profile. Why not clone the default profile: it is Retarded Hermes's large personal
profile (1.5 GB state.db on the NUC; the laptop default has its own history) and must not become the job identity.

## Files in this folder

- `setup-laptop-slave-profile.ps1` - runs ON the laptop. Default = dry run (`WHATIF` lines, changes nothing).
  `-Apply` = backup + clone + `worker.json` update; `-Rollback [-RollbackStamp <stamp>]` = restore.
  Refuses when a `device-router\worker.py` process is running (unless `-AllowRunning`: merge window must stop the
  laptop worker first), refuses to overwrite a `hermes-slave` dir it did not create (marker `.tune-r1c-profile.json`),
  and is idempotent (second `-Apply` prints `SLAVE-EXISTS`).
- `test-laptop-profile.ps1` - NUC-only self-test in a throw-away `%TEMP%` sandbox (fake HermesHome + HARD +
  worker.json). Proves dry run, clone set, skipped files, `job_profile`, preserved keys, no BOM, idempotency,
  foreign-dir refusal, byte-exact rollback. Never touches `C:\hermes\home`, `C:\AI\device-router` or a laptop.
- `README.md` - this file.

## Exact steps at merge time (Retard, per laptop: Scar, then Acer)

On the laptop (local console/RDP; or `ssh scar "powershell -NoProfile -ExecutionPolicy Bypass -File <path>"` after
copying the two scripts to a temp folder; no password is typed or stored):

```powershell
# 0) pause queue / stop the laptop worker in the merge window (E-9 stops the old startup VBS; the hand-started
#    pythonw worker must be ended in the same window). Do not run -Apply while a job is in flight.
$p = 'C:\AI\shared\hermes-tuning\repo\tune\proposed-live\laptop-profile\setup-laptop-slave-profile.ps1'
powershell -NoProfile -ExecutionPolicy Bypass -File $p                          # dry run: WHATIF only
powershell -NoProfile -ExecutionPolicy Bypass -File $p -Apply                   # backup + clone + worker.json
powershell -NoProfile -ExecutionPolicy Bypass -File $p -Apply                   # second run: SLAVE-EXISTS (idempotent)
```

Expected `-Apply` output (exact lines):

```
STATUS host=SCAR hermes_home=C:\hermes\home source=HARD target=hermes-slave
STATUS target_exists=False created_by_this_script=False worker_json_exists=True job_profile=<missing>
APPLIED profile=C:\hermes\home\profiles\hermes-slave files=4 dirs=N worker_json_changed=True backup=C:\hermes\home\backups\laptop-slave-<stamp>
VERIFY job_profile=hermes-slave hermes_cmd_kept=True hermes_home_kept=True config_yaml=True env_file=True
```

Local-free proof (run on the NUC, no laptop access):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File C:\AI\shared\hermes-tuning\repo\tune\proposed-live\laptop-profile\test-laptop-profile.ps1
# expect: SELFTEST_OK ... lines then SELFTEST_ALL_PASS (exit 0)
```

After the reconciled worker is deployed (step 4 of the merge order), verify a laptop job logs `profile=hermes-slave`
(worker.log START line) and the heartbeat shows the new worker; `check-laptop-runners.ps1` (laptop-runners) stays
read-only.

## Backups

`-Apply` first writes `C:\hermes\home\backups\laptop-slave-<stamp>\` containing `worker.json` (pre-change copy) and
`manifest.json` (`schema: hermes-laptop-slave/1`, paths, `worker_json_sha256_before`, `created_profile`,
`worker_json_changed`). No `.env`/credential file is copied into a backup; the clone copies `HARD`'s `.env` from the
same machine and the script never prints its contents.

## Rollback

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File $p -Rollback -DryRun                       # shows what would change
powershell -NoProfile -ExecutionPolicy Bypass -File $p -Rollback -RollbackStamp <stamp>        # restore
```

`-Rollback` restores `worker.json` byte-for-byte from the backup (hash checked) and removes
`profiles\hermes-slave` only when the manifest says this script created it and the marker file is present (a foreign
`hermes-slave` dir makes the rollback refuse with exit 2 and is never deleted). Then restart the old worker as
before (or leave the queue paused until the merge is accepted).

## Open item (documented, not changed here)

`worker.json` on the two laptops differs (`hermes_cmd`/`env`): the script preserves every existing key, so each
laptop keeps its own launcher. The script does not install `hermes-slave` on the NUC (it already exists there).

## NUC verification (R1-C, 2026-12-17; laptops untouched - read-only only)

- `test-laptop-profile.ps1` (sandbox in `%TEMP%`, synthetic `HARD` profile): `SELFTEST_ALL_PASS` - dry run no-op,
  clone set + skipped files, `job_profile` set with keys kept and no BOM, second `-Apply` idempotent, foreign dir
  refused, rollback restores `worker.json` byte-for-byte (`rollback_worker_json_exact`) and removes the created
  profile, rollback refuses to delete a foreign dir.
- Dispatcher suites on the NUC: c1 36/36, c2 5/5, c3 20/20, r1 9/9, a 26/26, r1c 13/13.
- E-9 selftest (repo-D): `SELFTEST_ALL_PASS` including the legacy-name fixture (backup/replace/no-duplicate/rollback).
- Real read-only transport probe from the NUC using `dispatcher._remote_manifest` / `_remote_file_size`
  (evidence: job `work\transport-live-readonly.txt`): Scar missing dir `{}` in 1.2 s, `C:\AI\device-router`
  22 files in 1.0 s, heartbeat.json 77 B; Acer missing dir `{}` in 3.4 s, 28 files in 3.6 s, heartbeat.json 78 B.
  The probe ran with PATH trimmed to `C:\Windows\System32\OpenSSH` because the Hermes-bundled git `ssh.exe`
  under WindowsApps is Access-denied for a native python subprocess in this session; a production pythonw
  dispatcher uses the system OpenSSH `ssh.exe` (same one live `report()` uses).
- Not run here (prohibited by the job rules): `setup-laptop-slave-profile.ps1 -Apply` on a real laptop, and any
  change to the laptops' tasks/services. Those are merge-time steps owned by Retard.
