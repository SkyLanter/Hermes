# Proposed live change: queue jobs run in Hermes's slave (hermes-slave), never the default profile

Status: PROPOSED, NOT APPLIED. Retard applies this at merge time. This job did not touch
`C:\AI\device-router`, `C:\hermes\home\profiles\hermes-slave`, or the slave process.

## Live audit (read-only, 2026-12-16)

What live `C:\AI\device-router\worker.py` does today (line 610):

```python
cmd = list(cfg["hermes_cmd"]) + (["-p", "hard"] if hard else []) + ["-z", build_job_prompt(d, brief_text), "--usage-file", ...]
```

- hard jobs (brief says `difficulty: hard` or hard keyword) run with `-p hard`
- easy jobs run with NO `-p` -> default profile = Retarded Hermes
- live `worker.log` confirms: easy jobs logged `profile=default` (e.g. 11:17, 12:22), hard jobs `profile=hard`.

Session counts (sqlite URI `mode=ro`, counts/time/cwd only, no contents):

| profile state.db | size | sessions | cwd contains `<jobkey>` | today sessions / jobs-cwd / oneshot |
|---|---|---|---|---|
| `C:\hermes\home\state.db` (default) | 1542.1 MB | 1052 | 439 | 118 / 56 / 96 |
| `C:\hermes\home\profiles\hard\state.db` | 36.2 MB | 14 | 12 | 14 / 14 / 14 |
| `C:\hermes\home\profiles\hermes-slave\state.db` | 0.6 MB | 3 | 0 | 0 / 0 / 0 |

So live queue jobs have run in the default profile (most historical job sessions) and in `hard`
(today), never in `hermes-slave` (0 job sessions).

Retarded Hermes memory files vs job times:
- default profile `memories\MEMORY.md` and `memories\USER.md` mtime: 2026-12-16 17:08:02 (same mtimes
  under `profiles\hard\memories`). Live jobs ran 10:47-15:04; live worker started at 17:33 and 18:28
  with no job START after 15:04. The 17:08 mtime therefore did not come from a job run; no job was
  active at that time. (The files cannot show whether an earlier job appended before 17:08 because
  they were overwritten afterwards - flag to Retard, not proven either way.)

## What the patch does

`worker.py.patch` (against a copy of live `C:\AI\device-router\worker.py`, 698 lines) applies the
same tested change as the test worker (`tune\test-dispatcher\worker.py`):

1. `job_profile` is read from `worker.json` and every job runs with `-p <job_profile>`.
2. A missing, empty or `"default"` `job_profile` is refused before the brief is moved or anything is
   launched: the worker logs `CONFIG-FAIL`, refuses all new starts (briefs stay queued in the inbox)
   and keeps reaping already running jobs - never a silent fallback to the default profile.
3. `worker.py --print-cmd <brief.md> [--config worker.json]` dry-run prints the exact hermes argv
   (no folders created, no brief moved, nothing launched).
4. Cheap report: `session_activity` reads only `sessions.last_activity_at` (one aggregate query per
   DB, no `messages` scan of the 1.5 GB `state.db`); finished jobs skip all DB/disk activity scans.
5. START log now shows the real profile (`profile=hermes-slave`) and state JSON stores it.

`worker.json` in this folder is the proposed live config (`"job_profile": "hermes-slave"`).

## Laptops (R1-C C2, read-only evidence 2026-12-17)

Both laptops (Scar, Acer) run the same `worker.py` (sha256 `021c3a474675`, 27870 B, identical to the NUC live
`C:\AI\device-router\worker.py`) and today launch hard jobs with `-p hard` and easy jobs with no `-p` (default
profile). Their `C:\hermes\home\profiles` contains only `HARD` - no `hermes-slave` profile exists on either
laptop. Decision: create `hermes-slave` on each laptop by cloning `HARD`, and set `worker.json`
`"job_profile": "hermes-slave"` (exact steps, backup and rollback: `..\laptop-profile\README.md`, script
`setup-laptop-slave-profile.ps1`). The same `worker.py.patch` (or the REWORK1 B reconciled `worker.py`) applies to
the laptop files because they are byte-identical to the NUC live file. Laptop `worker.json` files keep their own
`hermes_cmd`/`env` keys (Acer uses `C:\hermes\payload\venv\Scripts\python.exe -m hermes_cli.main` with
`PYTHONPATH`); the setup script preserves them.

## Apply (Retard, merge time)

```powershell
$d = 'C:\AI\device-router'
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
Copy-Item "$d\worker.py" "$d\worker.py.bak-$stamp"
Copy-Item "$d\worker.json" "$d\worker.json.bak-$stamp"
$patch = 'C:\AI\shared\hermes-tuning\repo\tune\proposed-live\slave-jobs\worker.py.patch'
& 'C:\hermes\home\tools\git-2.56.1+1-win32-x64\cmd\git.exe' -C $d apply --unsafe-paths $patch
Copy-Item 'C:\AI\shared\hermes-tuning\repo\tune\proposed-live\slave-jobs\worker.json' "$d\worker.json"
# dry-run check (prints the command only, launches nothing)
& 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe' "$d\worker.py" --print-cmd 'C:\AI\device-router\inbox\some-brief.md'
# then restart the live worker the usual way so it loads the new code/config
```

## Verify after apply

- `--print-cmd` output contains `-p hermes-slave` for hard and easy briefs.
- a temporary config without `job_profile` prints `job_profile is required ...` and exits 1.
- `worker.log` START lines show `profile=hermes-slave`; no new sessions in `C:\hermes\home\state.db`
  for new jobs; Hermes's slave sessions land in `profiles\hermes-slave\state.db`.

## Rollback

```powershell
$d = 'C:\AI\device-router'
Copy-Item "$d\worker.py.bak-<stamp>" "$d\worker.py" -Force
Copy-Item "$d\worker.json.bak-<stamp>" "$d\worker.json" -Force
# restart the live worker
```

Or reverse the patch: `git -C C:\AI\device-router apply -R --unsafe-paths <patch>` after restoring the
backups if needed.
