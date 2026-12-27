# Auto pipeline: one handoff to merged PR

`orchestrator/full_pipeline.py` takes one handoff all the way to a merged PR with no
human steps, apart from Boss's merge authorization.

## Stage chain

```
handoff -> planned -> dispatched -> worker_running -> pr_opened
  -> deepseek_review -> sonnet_review -> merge -> done
```

`deepseek_fix` and `sonnet_fix` are the send-back stages. `blocked` means a limit
was reached, and the reason is saved, reported and alerted.

## Failure return rules

| Failure | What happens | Limit |
|---|---|---|
| Worker failed, blocked, lost, timed out, or left no PR | Wait the cooldown, plan and dispatch again with the failure in the context | 3 attempts |
| Review FAIL (either reviewer) | A fix job gets the findings, then both reviewers run again | 3 fixes in total |
| CI check failed | Sent back for a fix the same way | shares the 3 fixes |
| Fix pushed nothing or timed out | New fix round | shares the 3 fixes |
| Reviewer unreachable or malformed reply | Retried, never counted as PASS | 3 tries per reviewer per SHA |
| Merge call failed | Retried | 3 tries |
| Any other adapter call failed | Retried | 5 in a row |

## Same SHA rule

Reviewer 1 is `deepseek-1214` (DeepSeek V4.1 Flash 1214). Reviewer 2 is `sonnet-5.6`.
A verdict counts only when it names the exact head SHA. Any new commit voids both
verdicts and restarts from DeepSeek.

## Merge authorization

The merge needs: both PASS on the current head, PR open and not draft, at least one
check and all checks green, and Boss authorization.

- `boss_ok` (default): a `Boss-OK: <full head sha>` line from Boss's GitHub account,
  in a PR comment or in the body of a PR Boss authored. The run stops with exit 3
  until it exists. Run the same command again after giving the OK.
- `auto`: only with `--auto-authorized`, which is passed only when Boss authorized
  auto merge. It is never read from PR text, the handoff or reviewer output.

A worker that is signed in to GitHub as Boss could write a Boss OK line. Give
workers their own GitHub account if that matters.

## Run it

Needs `git`, `gh` (signed in), `hermes`, the Claude Code CLI, and a running
orchestrator for the `--orch-root` so queued handoffs get planned and dispatched.

```
python orchestrator/full_pipeline.py --handoff handoff.json --state state.json ^
  --repo-path C:\path\to\Hermes --orch-root C:\path\to\orch-root ^
  --gh-repo SkyLanter/Hermes --merge-policy boss_ok --max-steps 500
```

`handoff.json` needs `goal`. Optional: `id`, `parts` (list), `context`,
`done_means`, `priority`. Other flags: `--poll-seconds`, `--max-worker-attempts`,
`--max-fix-rounds`, `--worker-timeout`, `--boss-login`, `--no-kick`.

`--max-steps` with `--poll-seconds` bounds how long one run waits (500 steps at 30s
is about 4 hours). Running the same command again resumes from the saved stage.
To start a blocked handoff over, use a new state file and a new handoff `id`.

Exit codes: 0 done, 1 usage or state error, 2 blocked, 3 waiting for Boss OK,
4 not finished.

## File paths

| Path | Purpose |
|---|---|
| `orchestrator/full_pipeline.py` | Pure state machine and entry point |
| `orchestrator/full_pipeline_cli.py` | Real adapters (handoff.py, gh, reviewers) |
| `orchestrator/reviewers.py` | Read-only DeepSeek and Sonnet reviewers |
| `tests/test_full_pipeline_e2e.py` | Offline end to end tests |
| `<state>.json` | Saved stage, verdicts, history, report lines |
| `<state>.json.lock` | One tick at a time, stale after 2 hours |
| `<state>.json.reports.jsonl`, `.alerts.jsonl`, `.fixes.json` | Reports, alerts, fix job ids |
