# E-5 call budgets: what enforces what (proposed-live, NOT deployed)

Measured 2026-12-16 on hermes v1.0.4 (`hermes -p hermes-tune ...`), profile hermes-tune.
Job types and numbers: `tune\config-b\job-types.json`; code: `tune\tools-b\jobtypes.py`.

## Targets (per job type)

| difficulty | types | call_budget = max_turns | run_budget_s | 80% wrap-up point |
|---|---|---|---|---|
| easy | game-design, game-packaging, writing, research, review, default | 150 | 3600 | 120 calls |
| hard | game-build, game-polish, coding | 400 | 14400 | 320 calls |

## What works per run on the worker's `-z` command line today

`hermes -p hermes-tune -z PROMPT --usage-file usage.json` accepts only the top-level flags:
`-t`, `-s` (E-4), `-z` and `--usage-file`. Measured limits:

- `--max-turns N` and `--run-budget S` exist only on the `chat` subcommand parser. On the
  top-level form the CLI exits 2 (`'3' is not a hermes command`).
- `HERMES_MAX_ITERATIONS=3` in the environment is NOT honoured on the `-z -p` path: a 10-file
  read chain ran 11 API calls and finished all 10 files (tool output evidence\cap-env2.json).
  Reason (source `gateway/run.py` `_current_max_iterations`): the run reloads env/config
  authority, and with a profile home it takes `agent.max_turns` from that profile's
  config.yaml only.
- `hermes -p hermes-tune chat -q PROMPT --max-turns 3 --run-budget 120 --yolo -Q -t ...`
  DOES stop: the same 10-file chain ended at 3 files, exit code 1, reply "Stopped partway:
  ... 3 files read" (evidence\cap-tests2.json). But the chat form ignores `--usage-file`
  (no file written, tested twice), so the worker would lose `usage.json`.
- budget-guard plugin (hermes-tune\plugins\budget-guard\budget.yaml): global safety net only
  - task_max_api_calls: 1000, task_max_cost_usd: 5.0, warn_pct 80% is a daily-budget footer
  notice, not a per-task 80% notice. It reads no env vars and has no per-job-type setting,
  so budget.yaml was NOT edited.

## Option A (APPLIED + VERIFIED on the hermes-tune TEST profile, no worker change required)

Added to `C:\hermes\home\profiles\hermes-tune\config.yaml` under the existing `agent:` key:

```yaml
agent:
  max_turns: 400              # hard ceiling for every hermes-tune job (budget-guard 1000 stays the outer net)
  budget_warning_ratio: 0.8   # built-in checkpoint notice at 80% of max_turns
```

Backup before the edit (B3: moved out of the Syncthing-synced tree; it holds the original
credentials and lives only in a protected folder, ACL = NUC\skyla + SYSTEM):
`C:\Users\skyla\HermesProtectedBackups\config-20261216-235515\config.yaml`.
The old path `b\backups\config-20261216-235515\` now holds only a README pointer.
Only those two lines were added; every other byte is identical (diff in
`tune\profile-config\README.md`; redacted repo copy at `tune\profile-config\config.yaml`).
Rollback (B3 scheme - restores only from the protected original, never from a redacted tuning copy):

```bash
python "C:/AI/shared/hermes-tuning/tools/protected_backup.py" restore "C:/hermes/home/profiles/hermes-tune/config.yaml" "C:/Users/skyla/HermesProtectedBackups/config-20261216-235515/config.yaml"
```

Nothing was restarted. Proof measured 2026-12-16 (evidence in the B4b job folder):

1. Real profile loads the keys (read-only): `hermes -p hermes-tune config get agent.max_turns`
   -> `400`; `hermes -p hermes-tune config get agent.budget_warning_ratio` -> `0.8`.
2. Isolated copy (`HERMES_HOME=C:\AI\shared\hermes-tuning\b\cap-home`, profile `b4b`,
   `max_turns: 400`): tiny `-z "Reply with the single word OK." --usage-file ...` exited 0,
   reply `OK`, `api_calls: 1`. (The isolated home reads the live credentials in place via NTFS
   hardlinks for `auth.json` and `.env`; no secret was copied.)
3. Isolated copy with `max_turns: 5` (`budget_warning_ratio: 0.8`): a multi-step terminal prompt
   stopped with `api_calls: 5`, `turn_exit_reason: max_iterations_reached(5/5)`, exit code 2.
   The isolated `state.db` messages table contains the 80% notice inside the tool result of
   message id 17 (role tool, tool_name terminal):
   `[SYSTEM NOTICE — iteration budget checkpoint] You have used 4 of 5 iterations. Checkpoint
   durable progress now, then continue the task; do not stop solely because of this warning.`
   So the built-in 80% checkpoint warning DOES fire at `floor(max_turns * 0.8)`.

Limits of Option A: one profile ceiling (400) covers every job type, so easy types (150 target)
do not get a hard 150 stop. That is covered by the worker prompt line below plus `job-runbook`.

## Per-type budget line in the worker prompt (B4b hook, NOT deployed)

`tune\test-dispatcher\worker.py` (repo-B copy = current deployed worker + B4/B4b lines only)
appends one line after the brief, built with `jobtypes.call_budget()`:

```
[Call budget: 150 calls for this writing job. At 120 calls, checkpoint and wrap up: progress.md, result.md, done.json.]
```

Easy types -> 150/120, hard types -> 400/320. On any error (missing/broken job-types.json) the
hook logs `BUDGET ... fallback` and leaves the prompt unchanged. The hook is tested in
`tune\tools-b\tests\test_jobtypes.py` (17 tests).

## Option B (full per-type hard caps): worker runs the chat form

If Batch A is willing to change the launch line, the exact measured form is:

```
hermes -p hermes-tune chat --query-file <job>\work\prompt.txt --max-turns 150 --run-budget 3600 --yolo -Q -t <toolsets> -s <skills>
```

(`hermes chat --help` confirms `-q QUERY | --query-file PATH` plus `--max-turns N` and
`--run-budget SECONDS`; `--query-file` avoids the Windows command-line length limit, and
`--oneshot` makes it exit after the answer.) Per-type flags: `jobtypes.build_chat_args(type)`. Cost: usage.json
must then be derived from state.db (session row has api calls/tokens) or dropped from the
delivery manifest. Stop proof: exit 1 after exactly 3 reads, clean partial reply.

## Option C (upstream): accept --max-turns / --run-budget on the top-level `-z` form

Then `build_args` can append `--max-turns N` and the worker needs no change of shape.

## Merge-time steps (live)

1. Back up each job profile config first WITHOUT copying its secrets into `C:\AI\shared`
   (Syncthing-synced). Use `tools\protected_backup.py backup <profile>\config.yaml config-<time>`:
   it puts the byte-exact credential-bearing original in `C:\Users\skyla\HermesProtectedBackups\
   config-<time>\config.yaml` (ACL current user + SYSTEM only, outside the synced tree) and writes
   only `b\backups\config-<time>\config.redacted.yaml` + `POINTER.md` + `manifest.json`
   (protected path + sha256) into the tuning backups. Rollback = `protected_backup.py restore
   <profile>\config.yaml <protected path>`; the redacted copy is refused for restore.
2. Apply the same two keys under the existing `agent:` key of every profile the worker launches
   jobs in (the `job_profile` named in live worker.json, plus any profile used by a hard-job
   path): `max_turns: 400` and `budget_warning_ratio: 0.8`. Keep all other bytes identical.
3. Verify per profile: `hermes -p <profile> config get agent.max_turns` -> 400 and
   `hermes -p <profile> config get agent.budget_warning_ratio` -> 0.8. No restart needed for
   new job processes (each job launches a fresh `hermes`); a running gateway may keep its
   loaded config until restarted.
4. Deploy the worker change from `tune\test-dispatcher\worker.py` (only the B4 `-t/-s` lines,
   the B4b budget-line helper and the `build_hermes_cmd`/`build_job_prompt` lines). Verify dry-run:
   `python worker.py --print-cmd <brief.md>` shows `-t ...` and the `[Call budget: ...]` line
   in the `-z` prompt. Rollback = restore the backed-up worker.py / config.yaml.
5. Optional later: switch the worker to Option B for true per-type hard caps (needs state.db
   usage fallback) or apply Option C upstream.
