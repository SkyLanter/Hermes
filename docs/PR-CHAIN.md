# PR review chain (pr_chain.py)

The automatic PR review chain reviews open PRs in SkyLanter/Hermes and merges
them when both reviewers pass.

## What changed (fast drain)

- **No single-action break.** One run now walks every eligible open PR instead
  of stopping after the first action. PRs are processed in parallel
  (`--max-prs-parallel`, default 8).
- **Parallel reviews on the same head SHA.** For each PR, DeepSeek 1214 and
  Sonnet 5.6 run at the same time on the exact head SHA captured before the
  reviews start. If the head moves during review, both verdicts are discarded
  and the PR is reviewed again on the new SHA.
- **RouterPlus limits.** A shared limiter caps reviews at 20 in flight and 300
  requests per minute (`--max-in-flight`, `--max-per-min`).
- **Run frequency.** The HermesPrChain scheduled task runs every 1 minute
  instead of every 5 minutes. Install or update it with
  `scripts/admin/pr-chain/install-pr-chain.ps1` (uses `schtasks /SC MINUTE /MO 1`).

## Rules kept

- Both reviews must PASS on the same head SHA before a merge (squash merge).
- A FIX verdict, failing check or merge conflict sends the PR back for a fix
  round. At most 3 rounds (`--max-fix-rounds`), then the PR is marked
  `needs-human`. Fix job ids: `prfix-<n>`, `prfix-<n>-r2`, `prfix-<n>-r3`.
- A conflicting PR is never merged. It goes back for a rebase fix round.
- A PR whose fix job is still running is skipped until the job stops. If the
  job stops without a new commit, the same round is re-sent.
- Both reviews PASS but Boss has not OKed the SHA (label `boss-ok` or a
  checked `- [x] Boss OK` box in the PR body) -> `waiting-boss`, no merge.
- The off switch file `C:/AI/orchestrator/pr_chain.OFF` stops the whole run.

## Files

- `orchestrator/pr_chain.py` - chain engine, RouterPlus limiter, live adapters.
- `orchestrator/tests/test_pr_chain.py` - unit tests for multi-PR, parallel
  review, same-SHA, limiter, 3-round fix rule, conflict rule, off switch.
- `scripts/admin/pr-chain/install-pr-chain.ps1` - registers HermesPrChain every
  1 minute.

## State and logs

- State: `C:/AI/orchestrator-home/orchestrator/pr-chain.json` (atomic writes).
- Log: `C:/AI/orchestrator-home/orchestrator/pr-chain.log`.
- Run tests: `python -m unittest discover -s orchestrator/tests -p "test_pr_chain.py" -v`
