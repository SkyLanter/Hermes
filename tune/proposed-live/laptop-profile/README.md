# Proposed live (merge-time, NOT run): laptop `hermes-slave` profile (R1-C C2, R2-CRED rework)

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

Create `hermes-slave` on each laptop by cloning the non-secret parts of the working job profile `HARD` (same
machine, known-good `config.yaml` with the refusal-router plugin and model DeepSeek V4.1 Flash 1214, `SOUL.md`,
`skills`, `plugins`, `memories`, `hooks`, `platforms`, `skins`), and point the laptop `worker.json` at it
(`"job_profile": "hermes-slave"`). `HARD` is left untouched and keeps serving as the hard-profile reference; the
default profile is never used for jobs. This matches NUC, where `hermes-slave` is the job profile and `hermes-tune`
is the test-only exception.

**R2-CRED fix (Batch C blocking, Astra 1):** the old script copied `HARD\.env` into `profiles\hermes-slave\.env`,
which created a second stored copy of every credential on the same machine. The script now **never copies `.env`
or `auth.json`**. It links `profiles\hermes-slave\.env` to `profiles\HARD\.env` with an NTFS link (symbolic link
first, hardlink fallback when the session lacks symlink privilege) BEFORE copying anything else; the profile
therefore has one shared file identity for `.env` and **zero stored credential bytes of its own**. If the link
cannot be created the script removes the empty profile dir and exits 2 without touching `worker.json` - it never
falls back to a copy. `HARD\.env` is never modified by apply or rollback. See "Credential resolution (R2-CRED)".

Not copied into the clone: `.env` (linked, not copied), `auth.json` (never copied; triggers the `auth.json_absent`
check), `state.db*` (sessions/memory DB), locks, `logs`, `sessions`, `cron` (jobs must not run scheduled tasks
under the laptop job profile), caches, `backups`, `telemetry`, `pairing`, `plans`, `projects.db`, `plugin-data`,
`runtime`, `workspace`, and old `*.bak-*` files.

Why not route laptop jobs to `HARD` instead: production queue workers must require `hermes-slave` (Astra review);
reusing `HARD` would make laptop jobs indistinguishable from the hard-profile reference and would leave the queue
worker on a non-production profile. Why not clone the default profile: it is Retarded Hermes's large personal
profile (1.5 GB state.db on the NUC; the laptop default has its own history) and must not become the job identity.

## Credential resolution (R2-CRED; read-only on laptops, never printed values)

Evidence gathered 2026-12-17 from the laptops' own Hermes source over SSH (names/paths/hashes only; no secret
value read or printed) and cross-checked against the NUC Hermes v1.0.6 source (NUC is not elevated; no laptop
code was executed):

- Laptop Hermes code (same hashes on Scar and Acer): `hermes_cli/env_loader.py` sha256 prefix `DBCA9B2C5003928F`,
  `hermes_cli/auth.py` `F7E0EEC8ED54162D`, `hermes_cli/profiles.py` `5FCC87837B3F385D`. Scar source:
  `C:\Program Files\WindowsApps\NousResearchInc.HermesAgent_2026.8340.2061.0...\app\resources\agent-payload\hermes-agent`;
  Acer source: `C:\hermes\payload\hermes-agent`.
- `main.py` `_apply_profile_override()` (Acer line 498) sets `os.environ["HERMES_HOME"]` to
  `resolve_profile_env(profile_name)` = `<root>\profiles\<name>` when `hermes -p <name>` runs, before imports.
- `env_loader.py` sets `home_path = get_process_hermes_home()` and `user_env = home_path / ".env"`; a probe on
  both laptops reported `loader_loads_profile_only=True`, `loader_mentions_root_env=False`. A named profile does
  **not** read the root `C:\hermes\home\.env` or another profile's `.env`.
- `auth.py` resolves an API-key provider in this order: provider-owned secret resolution, then `model.key_env` /
  `api_key_env` looked up in the current profile's `.env` via `get_env_value_prefer_dotenv` (dotenv deliberately
  preferred over process env), then `provider.api_key_env_vars` in the profile `.env`, then the `auth.json`
  credential pool. Both laptops: `HARD\config.yaml` has `key_env: OPENKODO_API_KEY` and `HARD\.env` has 20 key
  names incl. `OPENKODO_API_KEY`, `OPENCODE_GO_API_KEY`; root `.env` has 29 key names (root superset incl.
  `SLACK_*`); root `auth.json` has providers `nous` plus the credential pool
  (`nous, anthropic, xai, gemini, openai-api, lmstudio, custom:strata, opencode-go, commandcode`); `HARD` has no
  `auth.json`. So the profile needs an `.env` **path** at `profiles\hermes-slave\.env` to resolve
  `OPENKODO_API_KEY`; Hermes has no env-file-path override or profile-to-profile `.env` inheritance.
- Therefore the closest safe option is the NTFS link: one stored secret file (`HARD\.env`), a second *name* in
  `hermes-slave` pointing at the same file. Symlink needs SeCreateSymbolicLinkPrivilege (unavailable on the NUC
  session: "Administrator privilege required"); hardlink works without it. `-EnvLinkMode Auto` (default) tries
  symlink then hardlink; `Symlink`/`Hardlink` force one mode; if the chosen mode fails the script refuses (exit 2)
  and cleans up. No new stored secret copy; no `auth.json` copied; the backup never contains `.env` or
  `auth.json`.
- Runtime rewrite check: Hermes `env_loader._sanitize_env_file_if_needed()` runs before the dotenv parse and
  rewrites `.env` with tmp + atomic replace only when `_dotenv_rewrite()` changes it (UTF-16 BOM/NUL bytes, missing
  final newline, or leading/trailing spaces on a non-comment line). An atomic replace of a symlink/hardlink would
  turn the profile `.env` into a regular secret copy. A read-only byte probe of `HARD\.env` on both laptops
  (counts only, no values) gave: 2205 bytes, 20 key lines + comments, valid UTF-8, no UTF-16/UTF-32 BOM, 0 NUL
  bytes, 29 LF / 29 CRLF, ends with a newline, 0 lines with leading/trailing whitespace => Hermes-normalized and
  sanitize-stable, so loading it through the link does not rewrite it. The script mirrors this check in PowerShell
  (`Test-EnvSanitizeStable`, accepts the laptops' CRLF), prints `source_env_hermes_stable=True` in STATUS, and
  refuses `-Apply` if the source `.env` is not normalized (a warning in dry run). After a future key rotation (HARD
  `.env` atomically replaced) a symlink keeps pointing at the new file, while a hardlink may split into a stale
  independent copy; re-run `-Apply` (it detects the split as kind=copy and refuses) or re-link with
  `-EnvLinkMode Symlink` from a privileged session. Never edit secrets through the `hermes-slave` path.
- Dry provider check (no network call): Hermes `resolve_profile_env` on the sandbox root returns
  `...\profiles\hermes-slave`, `load_hermes_dotenv()` loads the linked `.env`, `load_config()` shows
  `model.provider=custom:openkodo`, and `resolve_declared_api_key_provider("openkodo")` returns the test
  sentinel key with `source=OPENKODO_API_KEY` and base URL `https://api.openkodo.ai/v1`. This runs on the NUC
  Hermes v1.0.6 runtime because laptop code is read-only here; the laptop files are the same logic by source
  inspection/hash, and the real `-Apply` + worker smoke test is a merge-time step for Retard.

## Files in this folder

- `setup-laptop-slave-profile.ps1` - runs ON the laptop. Default = dry run (`WHATIF` lines, changes nothing).
  `-Apply` = backup + clone (linked `.env`, no secret copy) + `worker.json` update; `-Rollback [-RollbackStamp
  <stamp>]` = restore. Refuses when a `device-router\worker.py` process is running (unless `-AllowRunning`: merge
  window must stop the laptop worker first), refuses to overwrite a `hermes-slave` dir it did not create (marker
  `.tune-r1c-profile.json`), refuses an existing created profile whose `.env` is a regular copy (run `-Rollback`
  then `-Apply`), and is idempotent (second `-Apply` prints `SLAVE-EXISTS` and verifies the link).
- `test-laptop-profile.ps1` - NUC-only self-test in a throw-away `%TEMP%` sandbox (fake HermesHome + HARD +
  worker.json + synthetic placeholder keys, never real secrets). Proves dry run, clone set, skipped files,
  `.env` is a link to `HARD\.env` (not a copy), no `auth.json`/credential values in the profile, backup has no
  secret bytes, real Hermes loader resolves the openkodo provider key through the link (dry, no network call),
  `job_profile`, preserved keys, no BOM, idempotency, foreign-dir refusal, old copied-`.env` refusal, forced
  Hardlink/Symlink modes, byte-exact rollback, and `HARD\.env`/`auth.json` unchanged after rollback. Never touches
  `C:\hermes\home`, `C:\AI\device-router` or a laptop.
- `README.md` - this file.

## Exact steps at merge time (Retard, per laptop: Scar, then Acer)

On the laptop (local console/RDP; or `ssh scar "powershell -NoProfile -ExecutionPolicy Bypass -File <path>"` after
copying the two scripts to a temp folder; no password is typed or stored):

```powershell
# 0) pause queue / stop the laptop worker in the merge window (E-9 stops the old startup VBS; the hand-started
#    pythonw worker must be ended in the same window). Do not run -Apply while a job is in flight.
$p = 'C:\AI\shared\hermes-tuning\repo\tune\proposed-live\laptop-profile\setup-laptop-slave-profile.ps1'
powershell -NoProfile -ExecutionPolicy Bypass -File $p                          # dry run: WHATIF only
powershell -NoProfile -ExecutionPolicy Bypass -File $p -Apply                   # backup + clone + link .env + worker.json
powershell -NoProfile -ExecutionPolicy Bypass -File $p -Apply                   # second run: SLAVE-EXISTS (idempotent)
```

Expected `-Apply` output (shape; stamp/dirs counts depend on the laptop):

```
STATUS host=SCAR hermes_home=C:\hermes\home source=HARD target=hermes-slave env_link_mode=Auto source_env_hermes_stable=True
STATUS target_exists=False created_by_this_script=False worker_json_exists=True job_profile=<missing>
APPLIED profile=C:\hermes\home\profiles\hermes-slave files=4 dirs=N env_link=hardlink env_link_ok=True env_copied=False worker_json_changed=True backup=C:\hermes\home\backups\laptop-slave-<stamp>
VERIFY job_profile=hermes-slave hermes_cmd_kept=True hermes_home_kept=True config_yaml=True env_link=hardlink env_link_ok=True env_copy_absent=True auth_json_absent=True
```

`env_link=symlink` or `hardlink` depending on privilege; both are links to `HARD\.env`. `env_copied=False` and
`env_copy_absent=True` prove no secret copy. If an existing `hermes-slave` from the old R1-C script has a copied
`.env`, `-Apply` refuses (exit 2, "not a link ... run -Rollback then -Apply"); `-Rollback` restores `worker.json`
and removes that created profile (including its copied `.env`), then `-Apply` relinks.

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
`worker_json_changed`, `env_link_mode`, `env_link_target`, `env_copied: false`). No `.env`/credential file is
copied into a backup, the clone links `HARD\.env` from the same machine instead of copying it, and the script
never prints file contents. The manifest is set to `created_profile: true` before the profile dir exists, a
marker is written as soon as the dir exists (link mode `pending`), and both are updated with the real link mode
right after the link is made (before the other copies) so `-Rollback` can clean up even a crash/partial state.

## Rollback

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File $p -Rollback -DryRun                       # shows what would change
powershell -NoProfile -ExecutionPolicy Bypass -File $p -Rollback -RollbackStamp <stamp>        # restore
```

`-Rollback` restores `worker.json` byte-for-byte from the backup (hash checked) and removes
`profiles\hermes-slave` only when the manifest says this script created it and the marker file is present (a foreign
`hermes-slave` dir makes the rollback refuse with exit 2 and is never deleted). A symlinked `.env` is deleted as a
link only (`[IO.File]::Delete`, target untouched); a hardlinked `.env` just loses the `hermes-slave` name. The
script checks `HARD\.env`'s hash before/after removal and fails loudly if it changed or disappeared. Then restart
the old worker as before (or leave the queue paused until the merge is accepted).

## Open item (documented, not changed here)

`worker.json` on the two laptops differs (`hermes_cmd`/`env`): the script preserves every existing key, so each
laptop keeps its own launcher. The script does not install `hermes-slave` on the NUC (it already exists there).
Laptops are READ-ONLY in this job: the real `-Apply` and a real job smoke test remain Retard's merge-time steps.
Whether the laptops' merge session has symlink privilege is unknown, so `Auto` uses hardlink on them if symlink is
refused; both are single-file links with no secret copy.

## NUC verification (R2-CRED rework, 2026-12-17; laptops untouched - read-only only)

- `test-laptop-profile.ps1` (sandbox in `%TEMP%`, synthetic `HARD` profile with placeholder keys and CRLF `.env`
  like the laptops): `SELFTEST_ALL_PASS` (47 `SELFTEST_OK` checks, exit 0), including:
  `dryrun_source_env_stable`, `apply_env_is_link_to_HARD_not_a_copy`, `apply_env_copy_absent_verify`,
  `apply_auth_json_not_copied`, `apply_no_credential_values_copied`, `apply_no_auth_secret_files_in_profile`,
  `apply_source_env_unchanged`, `apply_backup_contains_no_secret_values`, `apply_manifest_env_link_only`,
  `apply_marker_env_link_no_secret`, `drycheck_payload_found`, `drycheck_loads_profile_env_through_link`,
  `drycheck_provider_resolves_key`, `drycheck_no_real_call`, `drycheck_source_env_unchanged`, `second_apply_rc0`,
  `second_apply_env_link_ok`, `second_apply_no_change`, `rollback_worker_json_exact`, `rollback_profile_removed`,
  `rollback_keeps_source_env`, `rollback_keeps_foreign_dir`, `hardlink_mode_apply`,
  `hardlink_rollback_keeps_source_env`, `symlink_mode_link_or_clean_refusal`, `old_copied_env_profile_refused`,
  `old_copied_env_no_job_profile_refused`, `unstable_source_env_refused`, `sandbox_cleaned`.
  In the NUC session (not elevated) `Auto` chose `hardlink`; the forced-`Symlink` case is accepted either as a
  real symlink on a privileged run or a clean refusal with unchanged `worker.json` and no profile dir.
- Earlier R1-C NUC suite results (unchanged by this rework, re-run after the fix): dispatcher suites c1 36/36,
  c2 5/5, c3 20/20, r1 9/9, a 26/26, r1c 13/13; `test_batch_r1c.py` package assertions still pass.
- Real read-only laptop probes (see evidence table) were run from the NUC over SSH on 2026-12-17; no secret value
  was read, printed or stored.
- Not run here (prohibited by the job rules): `setup-laptop-slave-profile.ps1 -Apply` on a real laptop, any
  change to the laptops' tasks/services, and any real provider API call. Those are merge-time steps owned by Retard.

### Interrupted setup

Setup writes JSON through a temporary file in the same directory and publishes it
with `Move-Item -Force`. The profile marker records completion only after worker
and credential verification. A repeat `-Apply` checks the worker selection, profile
structure, source normalization and shared link again. For an incomplete profile
or an older marker without completion evidence, run `-Rollback` using the matching
backup before applying again.
