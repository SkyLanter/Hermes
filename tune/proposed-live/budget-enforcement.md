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
`-t` and `-s` (used by E-4) and `--usage-file`. Measured limits:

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

## Option A (recommended now, no worker change): profile ceiling + built-in 80% notice

Add to `C:\hermes\home\profiles\hermes-tune\config.yaml` (backup first; deploy via
deploy-test-B.ps1 once a `config` part for config.yaml exists - today it only copies b\config):

```yaml
agent:
  max_turns: 400              # hard ceiling for every hermes-tune job (budget-guard 1000 stays the outer net)
  budget_warning_ratio: 0.8   # built-in checkpoint notice at 80% of max_turns
  run_budget_seconds: 14400   # optional wall-clock cap for -z runs; 80% notice comes from RUN_BUDGET_WRAPUP_NOTICE
```

- `agent.max_turns` is read by `_current_max_iterations` for the `-z -p` path, so this is the
  only cap that actually applies to today's worker command. One value for all types: 400.
- At `budget_warning_ratio` (0.8) Hermes injects one checkpoint notice into the next tool
  message: "You have used X of Y iterations. Checkpoint durable progress now, then continue
  the task..." (agent\turn_iteration_prep.py). At 80% of `run_budget_seconds` it injects
  RUN_BUDGET_WRAPUP_NOTICE (agent\conversation_loop.py:91), latched once per run.
- Easy types keep their 150-call target through `job-runbook` (section 4: stop at 120 calls
  easy / 320 hard, write progress.md, result.md, done.json) because the profile ceiling
  cannot vary per job type.
- Not verified live: changing config.yaml is outside this job's write scope (it is not in
  deploy-test-B.ps1), so this block is proposed, not tested.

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
Until one of A/B/C is live, call budgets on `-z` jobs are: profile agent.max_turns (if set),
budget-guard's 1000-call stop, and the job-runbook instruction.
