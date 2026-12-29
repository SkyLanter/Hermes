# Approve-once drift-checking goals (PR #3, staged)

Status: staged on PR #3 branch `todo/omh-big-steals`. Staged only, no live change. Nothing in this change touches a running
machine, a cron job, the vault, the queue or a skill on disk. PR #3 stays open and unmerged.

Piece: approve-once drift-checking goals, one of the three OMH 7.0.0 big steals in PR #3.

Sources (spec):
- `C:/Users/skyla/tune-snap-dec23/omh7-swarm/reports/w1-nuc2-omh-impl-goals-impl.md`, Patches 1 to 3
  (the drop-in `outcome_watch.py`, the approve-once registry, the replaced `watched-outcome` skill).
- `C:/Users/skyla/tune-snap-dec23/omh7-swarm/reports/w1-nuc2-omh-15-goals-approve-once-drift.md`
  (no-model look, multi-reading settle, judge by the number).
- `C:/Users/skyla/tune-snap-dec23/omh7-swarm/reports/w1-nuc2-omh-deep-goals-silent-cron-deep.md`
  (approve-once hash check, drift line only on change, no-model tick).
- The design report for job W-20261226-010938-db5544 was not present on worker host NUC2 when this job ran.

## What it steals from OMH 7.0.0

1. Approve once, bound to the terms. One `approval` fingerprint covers the metric command, target,
   direction (`most`), keep flag, folder, budget and metric timeout (`timeout_s`). Any edit to one of those seven breaks the yes: the next look marks
   `needs_approval` true and skips the check until Boss says yes again. Wording edits and other fields do
   not break the yes.
2. No-model look. `outcome_watch.py` runs the approved read-only check command, reads the bare number on
   its last line, and writes state. No model call, no chat output.
3. Two-look drift. One out-of-range look alone opens nothing. Two consecutive out-of-range looks open one
   fix row in `Hermes\BOSS-QUEUE.md` and add one line to today's daily note. A failed or non-numeric check
   resets the streak to zero.
4. One fix row per watch. While `fix_ref` is set, no second row opens, even if the value drifts again later.
   The runner never edits or truncates existing queue rows.
5. Silent local behavior. All output goes to `C:/hermes/home/cache/scratch/outcome-watch.log`. The runner
   never starts a NUC 1 worker; the orchestrator picks up the queue row through the normal handoff path.

## Files in this change

| File | Purpose | Live target when Boss allows |
| --- | --- | --- |
| `scripts/outcome_watch.py` | The approve-once drift watcher (stdlib Python) | `C:/hermes/home/scripts/outcome_watch.py` |
| `skills/watched-outcome/SKILL.md` | Watched-outcome skill v2.0.0 (no per-look model routine) | `C:/hermes/home/skills/watched-outcome/SKILL.md` |
| `tests/test_outcome_watch.py` | Repo-side unit tests, temp copies only | none (repo only) |
| `design/approve-once-drift-goals.md` | This design note | none (repo only) |

Language note (Rust rule): the watcher is Python 3 stdlib, no third party package. That is technically
necessary because Hermes cron runs `script` jobs (`no_agent=True`) as Python scripts with the device
Python (the existing `proactive_state.py` is Python), and the approved drop-in patch in the spec is
Python for that runner. A Rust binary would need a per-device build and install step for a short script
and would not be a drop-in.

## Behavior spec

Registry: `C:\Users\skyla\Documents\HermesVault\06-SYSTEM\watched-outcomes.json`, a JSON list. Starts as `[]`.
One entry per watched goal:

```json
{
  "id": "tests-green",
  "goal": "Keep the project test suite green",
  "metric": "python -m pytest -q",
  "target": 0,
  "most": true,
  "keep": true,
  "folder": "C:/path/to/project",
  "budget": 0,
  "approved": true,
  "approval": "<16 hex fingerprint>",
  "timeout_s": 600,
  "drift_streak": 0,
  "fix_ref": ""
}
```

- `most: true` means at most the target (drift when the value is above it); otherwise at least the target.
- Metric command rules: one read-only command, run with the goal `folder` as the working folder, the
  number is the last non-blank stdout line; commas are accepted (`1,234`); `nan` and `inf` are refused.
  Exit code other than 0 is an error (`check exit N`).
- Fingerprint: sha256 of the compact sorted JSON of `metric`, `target`, `most`, `keep`, `folder`, `budget`,
  first 16 hex chars. Numbers are normalized so `0` and `0.0` match; a missing `budget` matches `0`.
- One look over the registry, per entry:
  - no `id`: skipped and logged;
  - not approved, or `approval` does not match the current terms: `needs_approval` true, command not run;
  - approved: run the command. Error: set `last_error`, reset `drift_streak` to 0. Value out of range:
    `drift_streak` goes up by one; at two or more with no `fix_ref`, open the fix row and set `fix_ref`.
    Value in range: `drift_streak` 0; if `fix_ref` is set it is kept and logged, no row is removed.
  - registry rewritten atomically (`tmp` then `os.replace`); log gets one line per entry per look.
- Queue row format (append only, own line, leads with newline if the file does not end with one):
  `- [ ] outcome-watch-<id>: <goal> (check `<metric>` gives <value>; approved target <= <target>; keep it there; folder `<folder>`). Open one fix job through the normal handoff path. Do not change what is measured.`
- Daily line: `- Watched outcome <id> drifted (value <value>); fix row outcome-watch-<id> queued locally.`
- CLI: `outcome_watch.py` or `outcome_watch.py run` does one look silently; `outcome_watch.py fingerprint FILE|-`
  prints `<id>\t<fingerprint>` per entry for setup after Boss says yes.
- Exit codes: 0 ok (including registry missing), 1 registry unreadable or not a list, 2 usage error.
- Env overrides (`OUTCOME_WATCH_REGISTRY`, `OUTCOME_WATCH_QUEUE`, `OUTCOME_WATCH_DAILY_DIR`,
  `OUTCOME_WATCH_LOG`, `OUTCOME_WATCH_HOME`, `OUTCOME_WATCH_VAULT`) exist so tests never touch live files.

## Rollout (staged, not applied; needs Boss's OK)

1. Copy `scripts/outcome_watch.py` to `C:/hermes/home/scripts/outcome_watch.py`.
2. Create `C:/Users/skyla/Documents/HermesVault/06-SYSTEM/watched-outcomes.json` with `[]`, then add the
   first goal with `approved` false and ask Boss one plain question.
3. After Boss says yes, run `python C:/hermes/home/scripts/outcome_watch.py fingerprint <registry>` and copy
   the id's fingerprint into `approval`, set `approved` true.
4. Create one local cron job: script `outcome_watch.py`, schedule `every 30m`, `no_agent=True`,
   `deliver=local`. Do not create a second job.
5. Copy `skills/watched-outcome/SKILL.md` to `C:/hermes/home/skills/watched-outcome/SKILL.md`.
6. Run the script once by hand and read the log line; confirm no queue row and no chat output while in range.

No step above was run in this job.

## Conflict-check

- DeepSeek V4.1 Flash only / context 1M: OK. No model or provider setting is touched; the watcher calls no model.
- NUC 1 head no workers; NUC 2/3/4 workers: OK. The watcher only appends a queue row; it starts no worker.
- Scar/Acer synced 5/5, off rotation: OK. No routing change; the queue and registry are synced vault files.
- Obsidian main memory, PROACTIVE-PLAYBOOK.md #1: OK. Registry, queue and daily note live in the vault;
  the playbook is not modified.
- SOUL.md locked (untouched): OK. No SOUL path in the script or skill.
- Silent local cronjobs: OK. `no_agent=True`, `deliver=local`; the script never prints to stdout in run mode.
- Rapid-fire handoffs preserved: OK. Queue rows are append only and never replace or cancel pending work.
- Reviewer slot: OK. No reviewer file or logic touched.
- Auto-Obsidian update on change: OK. Drift appends to `Hermes\BOSS-QUEUE.md` and the daily note.
- Overall: NO CONFLICT.

## Tests

Command: `python tests/test_outcome_watch.py` from the repo root. Word-for-word result is recorded in the
job result.md. Covered checks:

- fingerprint: 16 hex, stable, binds each of the seven terms (including the direction and timeout_s), ignores wording and other fields, normalizes
  equivalent numbers and flags, CLI prints object, list and stdin;
- default paths are the staged live targets (`06-SYSTEM\watched-outcomes.json`, `Hermes\BOSS-QUEUE.md`,
  `01-DAILY`, `cache\scratch\outcome-watch.log`);
- approval gate: unapproved goal never runs its command, editing any one of the seven terms breaks the
  yes, re-approving runs again;
- in-range run is silent and updates state; one drift look opens nothing; two looks open exactly one row
  and one daily line; four looks still one row; back in range keeps `fix_ref`; drift again still one row;
- failing check resets the streak; non-numeric and empty output are errors; last non-blank line, commas
  and negative numbers parse; at-least direction; command runs in the goal folder;
- queue append preserves existing rows byte for byte; missing registry is a silent no-op; bad registry
  returns 1; entry without id is skipped; missing folder, missing metric or a bad target is an error;
  stdout stays empty;
- skill and design files exist with the required rules; no placeholder or secret-like text in the new files.

## Review fixes

- Metric command split: on Windows a backslash is a path separator, so the split keeps backslashes
  (sentinel swap before shlex, restore after) instead of POSIX shlex eating them.
- Queue row: goal text, metric and folder are flattened to one line (newlines, tabs and control
  characters become spaces), so a goal title cannot inject a second row.
- One run at a time: `run` takes an exclusive lock file `<registry>.lock` next to the registry,
  waits up to 30 s, takes over a lock older than the stale window (crashed run) and removes the
  lock in a `finally` only when it still holds its own token. The stale window is
  `max(900 s, 2 x longest timeout_s + 60 s)` and `timeout_s` is capped at 1800 s. A second run
  that cannot get the lock logs and returns 1. Takeover also compares the moved lock's inode and
  mtime with the stat taken before the rename and puts a fresh lock back if another run replaced
  it (fix round 4).
- The tzdata-free Pacific fallback (`PacificFallback`) compares DST boundaries in UTC (10:00 UTC
  second Sunday of March, 09:00 UTC first Sunday of November) and implements `fromutc`, so the
  switch hour is no longer compared in naive local time.
- `fix_ref` is deliberately kept after the goal comes back in range (no second fix row for the
  same drift); the skill and tests state this.

## Not changed

No live file, cron job, vault note, queue row, config or skill was modified. No machine was restarted. No
branch other than `todo/omh-big-steals` was touched. PR #3 is not merged.

## Numbers ledger

| Number | Value | Source (`scripts/outcome_watch.py` unless noted) |
| --- | --- | --- |
| Terms bound to one approval | 7 (`metric`, `target`, `most`, `keep`, `folder`, `budget`, `timeout_s`) | `BOUND_KEYS` |
| Fingerprint length | first 16 hex chars of sha256 over sorted compact JSON of the bound terms | `fingerprint()` |
| Out-of-range looks to open a fix row | 2 consecutive | `run` loop; tested |
| Fix rows per watch | 1 while `fix_ref` is set | tested |
| Metric timeout | 600 s default (`timeout_s`) | `measure()` |
| Exit codes | 0 ok (missing registry is a silent no-op), 1 registry unreadable, 2 usage | docstring, `main` |
| Registry path | `C:\Users\skyla\Documents\HermesVault\06-SYSTEM\watched-outcomes.json` | `paths()` |
| Queue path | `C:\Users\skyla\Documents\HermesVault\Hermes\BOSS-QUEUE.md` | `paths()` |
| Daily note folder | `C:\Users\skyla\Documents\HermesVault\01-DAILY` | `paths()` |
| Log path | `C:\hermes\home\cache\scratch\outcome-watch.log` | `paths()` |
| Rollout cron schedule | every 30 min, `no_agent=True`, `deliver=local` | section Rollout |
| Repo tests | 32 | `tests/test_outcome_watch.py` |
| DST fallback | US Pacific, UTC-8 standard, UTC-7 from 2nd Sunday of March 02:00 to 1st Sunday of November 02:00 | `_Pacific._dst` |

## Risks and rollback

- Windows without the `tzdata` package: fixed in f0c4d11 with the `_Pacific` fallback. A P3 note
  stands: the boundary test now compares DST boundaries in UTC, so the one hour around the 02:00 switch cannot be
  off by an hour.
- `shlex.split` runs in POSIX mode on Windows, so a backslash path inside `metric` is mangled (review
  P2). The skill tells goal authors to use forward slashes. Fix list: split with
  `posix=(os.name != "nt")` or accept an argv list.
- A concurrent second run has no lock (review P3). Only one 30 min local cron job is ever created, and
  the registry is rewritten atomically (tmp then `os.replace`), so the loss window is one run.
- `fix_ref` is never cleared after recovery by design: one fix row per watch. Logged on each later
  in-range look; clearing it would be a separate decision for the orchestrator.
- Queue rows are append only; a missing registry is a silent no-op; bad registry returns 1.
- Rollback: set the entry `approved` false or delete it from the registry; remove the one cron job if
  it was created. No code path starts a worker, prints to chat or touches `SOUL.md`.

## Review response (PR #3 body review at f0c4d11)

| Sev | Finding | Status |
| --- | --- | --- |
| P2 | POSIX `shlex.split` mangles Windows backslash paths in `metric` | Fixed: Windows splitter keeps backslashes |
| P3 | `fix_ref` never cleared after recovery | Documented, deliberate (one row per watch) |
| P3 | Unescaped newlines in the queue row | Fixed: one_line flattens control characters in goal, metric and folder |
| P3 | No lock between runs | Fixed: acquire_lock file lock, 900 s stale takeover (above the 600 s default measure timeout), removed in finally |
| P3 | DST fallback boundary uses naive local time | Fixed: PacificFallback compares DST boundaries in UTC |
| - | `tzdata` missing on Windows | Fixed in f0c4d11; test suite runs 34 OK |

## Second review fixes (DeepSeek 1214, 2026-12-28)

| Sev | Finding | Status |
| --- | --- | --- |
| P2 | Lock takeover at 600 s could run a second watcher at the same time (stale_s equalled the 600 s measure timeout) | Fixed in ab1a52b: stale takeover is 900 s and the takeover re-checks the moved lock's age before replacing |
| P3 | `timeout_s` was not in `BOUND_KEYS`, so changing it after approval did not break the yes | Fixed: `timeout_s` bound (default 600); test_fingerprint_is_stable_and_binds_each_of_the_six_terms now covers it |
| P3 | `NUMBER_RE` rejected scientific notation and percent signs | Fixed: accepts `1e3`, `1.5e-2`, `12.5%`; MetricNumberTests added |

## Acceptance criteria

- [x] Approve-once fingerprint binds all 7 terms; editing any one breaks the yes until Boss says yes again.
- [x] No model call, no chat output, no worker start; silent log line per entry per look.
- [x] Two consecutive out-of-range looks open exactly one fix row and one daily line; a failing or
      non-numeric check resets the streak.
- [x] Queue append preserves existing rows byte for byte.
- [x] 34 repo tests pass on Windows without `tzdata`.
- [x] Staged only, no live change; PR #3 open, draft, held, not merged; `SOUL.md` untouched.
- [ ] P2 Windows path split and the queue newline guard before any live rollout.

## Fix round 3 (DeepSeek 1214 review at cabcdde)

- Metric guard: `check_metric_command` is allowlist based and matches `handover_mode.check_command`
  (wrappers, aliases with an extension, inline flags, `python -m` deny list, `test` file operand,
  writing git subcommands all refused). A refused metric sets `last_error` and never runs.
- `timeout_s` is clamped to 1..1800 s (`MAX_TIMEOUT_S`); the lock stale window is computed from the
  registry's longest timeout and the lock is refreshed before each metric.
- Lock token: the lock file holds `<pid>:<uuid>`; `release_lock` removes it only for the owning
  pid; takeover compares the token before and after the rename.
- Registry merge: watcher-owned fields are written back only for entries whose approval and terms
  did not change during the run; a goal added or re-approved mid-run is kept.
- NaN or infinite target/budget is an error, not a drift.
- Repo tests: 39 (`tests/test_outcome_watch.py`).
