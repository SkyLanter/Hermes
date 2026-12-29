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
- **Independent reviewer slots.** Reviews run on a shared pool of independent
  slots (`--slots`, default 16). Each slot runs one review call at a time and
  picks up the next task the moment it is free, so both reviewers for one PR
  and reviews for different PRs run at the same time instead of one slot at a
  time. The RouterPlus limiter still bounds total in-flight requests.
- **Continuous chain, immediate start.** `--continuous` scans open PRs every
  `--poll-seconds` (default 2 s) and starts a ready PR the moment it is seen,
  instead of waiting for the next scheduled task tick. The loop runs until the
  off switch appears. A lock file (`--lock-file`) keeps the 1-minute task from
  starting a second chain; the next minute's instance takes over if the
  continuous chain died.
- **Run frequency.** The HermesPrChain scheduled task runs every 1 minute as a
  watchdog for the continuous chain. Install or update it with
  `scripts/admin/pr-chain/install-pr-chain.ps1` (uses `schtasks /SC MINUTE /MO 1`
  and passes `--continuous --poll-seconds 2 --slots 16 --lock-file ...`).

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
- A Sonnet usage/rate limit is not a code defect: the PR is marked
  `waiting-limit` and retried after the cooldown (default 5 h), or reviewed
  with `--sonnet-fallback-model` when one is configured.

## Files

- `orchestrator/pr_chain.py` - chain engine, RouterPlus limiter, live adapters.
- `orchestrator/tests/test_pr_chain.py` - unit tests for multi-PR, parallel
  review, same-SHA, limiter, 3-round fix rule, conflict rule, off switch.
- `orchestrator/tests/test_pr_chain_slots.py` - tests for parallel reviewer
  slots, immediate continuous start, Sonnet rate-limit fallback and the
  single-instance lock.
- `scripts/admin/pr-chain/install-pr-chain.ps1` - registers HermesPrChain every
  1 minute.

## State and logs

- State: `C:/AI/orchestrator-home/orchestrator/pr-chain.json` (atomic writes).
- Log: `C:/AI/orchestrator-home/orchestrator/pr-chain.log`.
- Run tests: `python -m unittest discover -s orchestrator/tests -p "test_pr_chain.py" -v`
