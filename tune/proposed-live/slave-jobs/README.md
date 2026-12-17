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

## Apply (Retard, merge time) - DO NOT patch live worker.py here

Batch C-3 moved the worker delivery into ONE authoritative step: `..\dispatcher-merge-plan.md` section 12 (build
the LIVE worker from `tune\proposed-live\worker-reconciled.py`, install the live tools dir
`C:\AI\device-router\tools` in 12.1b, NUC install + `worker.json` `job_profile` in 12.2, and the laptop profile,
tools, worker install, per-machine backup, hash verify, restart and rollback in 12.3-12.4).

The files in this folder are the REWORK1 B reference only: `worker.py.patch` must NOT be git-applied to the live
`C:\AI\device-router\worker.py` at merge, and this folder's `worker.json` must NOT be copied over a live one
(it would drop each machine's own `hermes_cmd`/`env` and bypass the section 12 backup/hash/rollback). The NUC
`worker.json` is updated by section 12.2; each laptop's `worker.json` is updated by
`setup-laptop-slave-profile.ps1 -Apply` in section 12.3.

## Verify after apply

- `--print-cmd` output contains `-p hermes-slave` and `tools_dir` equals `C:\AI\device-router\tools` (section 12.2
  probes this before installing; on a laptop section 12.3.3 probes the same).
- a temporary config without `job_profile` prints `job_profile is required ...` and exits 1.
- `worker.log` START lines show `profile=hermes-slave`; no new sessions in `C:\hermes\home\state.db`
  for new jobs; Hermes's slave sessions land in `profiles\hermes-slave\state.db`.

## Rollback

Use `..\dispatcher-merge-plan.md` section 9.5 (NUC `worker.py`, `worker.json` and the tools dir) and section 9.6
(laptops: stop the new worker, `setup-laptop-slave-profile.ps1 -Rollback -RollbackStamp <stamp>`, restore the
per-machine `<lbk>\worker.py` + `<lbk>\worker.json`, then E-9 rollback). Those steps restore the section 4 final
backup byte-for-byte and verify every hash. Do not hand-reverse `worker.py.patch` on live.
