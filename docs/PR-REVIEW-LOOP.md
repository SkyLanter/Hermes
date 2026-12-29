# PR review loop engine (automatic review, fix, re-review, merge)

`orchestrator/pr_review_loop.py` is a durable per-PR state machine and
`orchestrator/pr_review_loop_cli.py` is the CLI plus the live adapters (gh, the
existing reviewer CLIs via `review_runner.py`, a configurable fixer command, merge).
The engine makes the loop below run without anyone asking:

```
open PR
  |
  v
deepseek_review (DeepSeek 1214 on head SHA)
  |  FAIL -> deepseek_fix (apply fixes, commit, push) -> deepseek_review on the NEW head SHA
  |  PASS (same SHA)
  v
opus_review (Opus 5.6 through the Claude Code CLI on the SAME head SHA)
  |  FAIL -> opus_fix (apply fixes, commit, push) -> deepseek_review on the NEW head SHA
  |  PASS (same SHA as DeepSeek)
  v
merge (gated) -> done -> report
```

## Same-SHA rule

A PASS only counts for the exact commit SHA that was reviewed. Every review result
must name the SHA it was asked to review; a verdict naming any other SHA (or no SHA)
is a stale review and is discarded (it counts toward `max_review_attempts`). Any push
(by the fixer or by a person) moves the head SHA and invalidates both reviewers, so
the loop restarts at `deepseek_review`. Opus only starts when DeepSeek has PASSed the
current head SHA.

## Stage and status

Stages: `deepseek_review`, `deepseek_fix`, `opus_review`, `opus_fix`, `merge`, `done`,
`blocked`.

Status: `pending` (ready for the next step), `running` (an action is in flight, the
lease is recorded), `waiting` (merge gate is waiting for draft off, checks green or
Boss OK naming the head SHA), `done` (`merged` or `closed`), `blocked` (needs a human
fix or `reset`).

## Retry limits and merge gating

| Knob | Default | Meaning |
| --- | --- | --- |
| `max_fix_rounds` | 3 | Fix pushes requested per reviewer over the PR's life. When reached, the next FAIL blocks the PR. |
| `max_review_attempts` | 3 | Review calls per reviewer per SHA (errors, timeouts, stale verdicts). |
| `max_fix_attempts` | 2 | Tries for the fixer to push a new commit for one FAIL verdict. |
| `max_merge_attempts` | 3 | Merge calls that failed or were not confirmed. |
| `max_transient_errors` | 5 | Consecutive `get_pr` adapter errors before the PR blocks (retried while below the cap). |
| `stale_lease_s` | 3600 | A `running` lease older than this (above `fix_timeout_s` 1800) is treated as a crashed step and counts as one attempt. Fresh leases are skipped (`busy`). |
| `lock_stale_s` | 7200 | Age after which the tick's exclusive state lock file is treated as left by a crashed tick and taken over (above `review_timeout_s` + `fix_timeout_s` = 3300; the lock is refreshed as a heartbeat each step and around every adapter call). |
| `boss_login` | `"SkyLanter"` | The only GitHub login whose PR body or comment `Boss OK: <sha>` line counts as Boss's OK. |
| `merge_policy` | `boss_ok` | Boss OK naming the exact head SHA is required on every merge; any value other than `boss_ok` blocks the PR at the merge gate (`unknown merge policy`) and never merges or re-reviews. |
| `require_checks` | true | All status checks must be SUCCESS, SKIPPED or NEUTRAL and at least one check must exist. |
| `priority_prs` | 12,13,15,20,24,25,26,27,28 | PR numbers the loop handles when `--prs` is not given. |
| `repo` | `""` | `owner/name`, e.g. `SkyLanter/Hermes`. |
| `reviewers` | from `orchestrator/reviewer.json` | deepseek and opus reviewer settings (provider, model, cli, ssh_host). |
| `fix_commands` | `{}` | Per reviewer argv template for the fixer. Without one, a FAIL blocks with "fixer unavailable". |
| `report_file` | `<state>.reports.jsonl` | Where `report` appends one JSON line per merged or blocked PR. |

Merge is called only when all of these hold: PR open and not draft, no merge conflict
(mergeable is not false and mergeStateStatus is not DIRTY/CONFLICTING), known mergeability
(mergeable is true or MERGEABLE), DeepSeek PASS on the head SHA, Opus PASS on the same head
SHA, DeepSeek SHA equals Opus SHA equals the current head SHA, checks green, Boss OK on
that SHA (when policy is `boss_ok`), and merge attempts remain. A conflicting PR waits at
the merge gate (`merge conflict`) and an unknown mergeability waits (`mergeability unknown`);
neither is ever merged. The live PR producer for `workflow_auto` (the orchestrator's `prs.json`)
must include `mergeable` and `mergeStateStatus` on each PR, because the gate fails closed when
`mergeable` is missing or UNKNOWN. A merge is confirmed by re-reading the PR; an unconfirmed merge
counts as a failed attempt.

## State file and resumability

One JSON file, schema `hermes-pr-review-loop/1`:

```json
{
  "schema": "hermes-pr-review-loop/1",
  "version": 1,
  "updated_at": "2026-12-26T00:00:00Z",
  "prs": {
    "12": {
      "repo": "SkyLanter/Hermes", "number": 12, "title": "...",
      "head_sha": "<sha>", "stage": "opus_review", "status": "pending",
      "blocked_reason": null,
      "deepseek": {"sha": "<sha>", "verdict": "pass", "attempts": 1, "fix_rounds": 0,
                   "fix_attempts": 0, "notes": "", "last_error": null},
      "opus": {"sha": null, "verdict": null, "attempts": 0, "fix_rounds": 0,
               "fix_attempts": 0, "notes": "", "last_error": null},
      "merge": {"attempts": 0, "last_error": null, "merged_sha": null},
      "lease": null,
      "reported": {"merged": false, "blocked": false},
      "history": [{"at": "...", "stage": "...", "event": "...", "detail": "..."}],
      "created_at": "...", "updated_at": "..."
    }
  }
}
```

- The file is written atomically (tmp file, then replace) after every PR step and
  before/after every adapter call (`lease`), so a crash or restart resumes at the
  saved stage without repeating a finished review or fix.
- A corrupt or wrong-schema state file raises `StateError` and is never overwritten.
- A `running` lease still fresh makes the tick return `busy` for that PR (one worker
  owns it); a lease older than `stale_lease_s` is cleared and counts as one attempt.
- A whole tick holds an exclusive lock file `<state>.lock` (created with O_CREAT|O_EXCL).
  A second overlapping tick gets `busy` instead of racing; the state file is re-read under
  the lock before advancing. The lock timestamp is refreshed as a heartbeat before each PR
  step and around every adapter call (atomic temp file plus replace), and a lock older
  than `lock_stale_s` is taken over once. An unreadable or partial lock file is aged from
  its mtime, never treated as stale just because it cannot be parsed. `reset` takes the
  same lock and re-reads the state under it before saving.
- A head change during `deepseek_review` (even after review errors left `sha` null) resets
  the per-SHA counters through the saved `head_sha`, like every other stage.
- `history` is capped at the newest 200 entries per PR.
- Merged or blocked PRs are reported once (`reported` flags); a report whose adapter call
  failed is not marked reported and is retried on the next tick. Later ticks are no-ops once
  the report succeeded.
- A transient `get_pr` error leaves the PR pending (`get_pr_error`) and is retried on later
  ticks until `max_transient_errors` consecutive failures, which blocks the PR.

## Parallel reviewer slots and immediate start

Reviews used to run one at a time through a single slot (about 3 minutes per PR), and a PR
that reached ready-for-qa waited for the next scheduled tick. Both are fixed:

- **Parallel slots.** `ParallelReviewPool` runs one worker thread per reviewer slot
  (`review_slots` in config, default 4, max 32; `--slots N` on the CLI). Each slot advances
  one PR at a time, so several PRs are reviewed at the same time. Every PR step takes its own
  per-PR lock file `<state>.pr-<number>.lock` and merge-saves only its own record into the
  state file under a process-wide write lock, so slots never clobber each other. The
  sequential `tick()` (whole-state lock `<state>.lock`) is unchanged and still works.
- **Immediate start.** `ReviewWatcher` polls the PR list every `poll_seconds` (default 2 s)
  and hands each ready PR (open, not draft, no merge conflict, has a head SHA, record not
  done/blocked/waiting_limit) to a free slot at once, so a review starts within one poll
  interval of the PR reaching ready-for-qa instead of at the next tick. `watch` runs the
  watcher until every PR is done/blocked, `--max-seconds` passes, or Ctrl+C.
- **Rules kept.** Same head SHA (a head move reroutes to DeepSeek on the new SHA), the
  3-round fix rule, the conflict rule (a conflicting PR waits, never merges), and the
  Sonnet 5.6 rate-limit fallback: a reviewer `verdict: "limit"` puts the PR in
  `waiting_limit` for `limit_cooldown_s` (default 18000 s = 5 h) without burning attempts,
  and `limit_fallback_reviewer` (a key in `reviewers`) can be used when the primary
  reviewer hits its limit.

```python
from pr_review_loop import PrReviewLoop, ParallelReviewPool, ReviewWatcher
loop = PrReviewLoop(state_path, adapters, config)
loop.tick_parallel([12, 13, 14, 15], slots=4)   # 4 PRs reviewed at the same time
watcher = ReviewWatcher(state_path, adapters, config, numbers=[12, 13], poll_seconds=2.0, slots=4)
watcher.run(max_seconds=600)                    # starts each review the moment its PR is ready
```

CLI:

```
python orchestrator/pr_review_loop_cli.py tick  --repo SkyLanter/Hermes --state <state.json> --prs 12,13 --slots 4
python orchestrator/pr_review_loop_cli.py watch --repo SkyLanter/Hermes --state <state.json> --prs 12,13 --slots 4 --poll-seconds 2
```

## Invocation contract

Run from the repo root (Python 3.10+, `gh` authenticated on the orchestrator host):

```
python orchestrator/pr_review_loop_cli.py tick \
    --repo SkyLanter/Hermes \
    --state C:/AI/orchestrator/state/pr-review-loop.json \
    [--config C:/AI/orchestrator/pr-review-loop.json] \
    [--prs 12,13,15,20,24,25,26,27,28]

python orchestrator/pr_review_loop_cli.py plan   --repo SkyLanter/Hermes [--prs ...]
python orchestrator/pr_review_loop_cli.py status --state <state.json>
python orchestrator/pr_review_loop_cli.py reset  --state <state.json> --pr 12
```

- `tick`: one step per listed PR, in parallel across `--slots N` reviewer slots (default
  `review_slots` = 4; `--slots 1` keeps the old sequential pass). Run it on a loop (cron or
  orchestrator tick, every 1 to 5 minutes) until every PR is `done` or `blocked`. stdout is
  one JSON object with `prs: [{number, stage, status, head_sha, blocked_reason, deepseek,
  opus, merge, step}]`, `blocked: [numbers]`, `slots` and `peak_active`. Exit code 0 = no PR
  blocked, 2 = at least one PR blocked, 1 = usage, config, state or gh error
  (JSON `{"ok": false, "error": "..."}`).
- `watch`: poll for ready PRs every `--poll-seconds` (default 2) and start each review the
  moment its PR is ready, on `--slots N` slots. Runs until every PR is done/blocked or
  `--max-seconds` passes. Same JSON shape plus `started: [numbers]`.
- `plan`: read-only. Lists which of the requested priority PRs are open and their
  head SHAs; the repo workflow `.github/workflows/pr-review-loop.yml` calls this on
  PR events and workflow_dispatch.
- `status`: read-only view of the saved state.
- `reset`: clears a blocked PR back to `deepseek_review` with fresh counters.

The same loop is callable as a library (unit tests use this):

```python
from pr_review_loop import PrReviewLoop
loop = PrReviewLoop(state_path, adapters, config, now=time.time)
loop.tick([12, 13])          # returns {"ok": True, "prs": [...]}
loop.tick_parallel([12, 13], slots=4)   # same, on 4 reviewer slots at once
loop.status()                # read-only view
loop.reset(12)               # manual unblock
```

Adapter object contract (methods the engine calls):

| Method | Returns |
| --- | --- |
| `get_pr(number)` | `{number, title, state, isDraft, headRefOid, merged, checks: [{name, conclusion}], boss_ok, boss_ok_sha}` |
| `review(reviewer, number, sha, pr)` | `{verdict: "pass"\|"fail"\|"error"\|"limit", sha: <reviewed sha>, detail, why}` |
| `fix(reviewer, number, sha, notes, pr)` | `{pushed: bool, new_sha, error}` (raise `FixerUnavailable` if no fixer) |
| `merge(number, sha, pr)` | `{merged: bool, merge_sha, error}` |
| `report(payload)` | appended once per `merged` or `blocked` event |

`LiveAdapters` in `pr_review_loop_cli.py` implements these with:

- `gh pr view --json ... statusCheckRollup,body,author,comments`, where a line
  `Boss OK: <sha>` (or `Boss approved: <sha>`) counts only when it comes from Boss's own
  GitHub account (`boss_login`, default `SkyLanter`): the PR body when Boss authored the
  PR, or a comment written by that login. Any other author is ignored.
- `gh pr diff` plus `review_runner.command()` to run DeepSeek 1214 through
  `hermes chat` and Opus 5.6 through the Claude Code CLI (`claude -p --model ...`),
  prompt ending in `REVIEW: PASS` or `REVIEW: FIX`. A diff larger than `DIFF_CAP`
  (180,000 chars) is refused with `verdict: error` (never reviewed truncated). The PR
  head is re-read after the review; if it moved, the result is returned with the new SHA
  and discarded by the same-SHA check.
- A fixer argv template with `{repo}`, `{number}`, `{sha}`, `{reviewer}`,
  `{notes_file}` placeholders, then reads the new head SHA to confirm a push. The temp
  notes file and directory are removed in a `finally` block after the fixer runs.
- `gh pr merge --squash --match-head-commit <sha>` followed by a PR read to confirm
  `merged`; the reported `merge_sha` is the merge commit oid when present.
- Python, not Rust, is used on purpose: the engine lives inside the existing Python
  orchestrator, reuses `review_runner.py` reviewer CLIs and unittest discovery, and has no
  native dependency; rewriting it in Rust would duplicate those adapters for no gain.

Example config (`C:/AI/orchestrator/pr-review-loop.json`):

```json
{
  "repo": "SkyLanter/Hermes",
  "merge_policy": "boss_ok",
  "priority_prs": [12, 13, 15, 20, 24, 25, 26, 27, 28],
  "fix_commands": {
    "deepseek": ["python", "C:/AI/orchestrator/fix_pr.py", "--repo", "{repo}",
                 "--pr", "{number}", "--sha", "{sha}", "--reviewer", "{reviewer}",
                 "--notes-file", "{notes_file}"]
  }
}
```

## Wiring into the repo workflow

`.github/workflows/pr-review-loop.yml` runs on PR open, synchronize, reopen and
ready_for_review and on workflow_dispatch. It runs the engine unit tests and calls
`pr_review_loop_cli.py plan` (read-only) so every new PR is seen by the loop. The
live `tick` runs on the orchestrator host (it needs the local reviewer CLIs and a
write `gh` token), from the orchestrator tick or a scheduled task, calling the same
CLI.

## Tests

```
python -m unittest discover -s orchestrator/tests -p "test_pr_review_loop.py" -v
```

62 tests cover: full PASS path on both reviewers and same SHA, DeepSeek FAIL then
fix push then re-review, Opus FAIL then fix push returning to DeepSeek on the new
SHA, stale/wrong-SHA verdict rejection, head change between reviews and after a review
error, every merge gate
(draft, checks, Boss OK for the exact SHA, opus/deepseek SHA mismatch, refused auto
policy blocking cleanly), Boss OK author filtering, diff-cap refusal, prompt-dir and fixer
notes cleanup, state lock concurrency/stale-takeover/heartbeat/reset/unreadable-lock and
fresh-state read, retry caps (fix rounds, fix attempts, review attempts, merge attempts,
transient get_pr errors), report retry after failure, fixer unavailable, state persistence
and resume, corrupt state, lease busy/expiry, closed and already-merged PRs (merge commit
oid), report-once, manual reset, multiple PRs, CLI contract helpers, and tick exit codes
(0 progressing, 2 blocked, 1 usage error).

## Scope clarification: the review-loop component paths

The review-loop component is these three paths, all under `orchestrator/`:

- `orchestrator/workflow_auto.py` (the merge gate: `merge_block_reason`, `merge_conflict`, signature checks)
- `orchestrator/pr_review_loop.py` (the durable per-PR review state machine)
- `orchestrator/pr_review_loop_cli.py` (the CLI and live adapters)

They are not orchestrator dispatch/routing. Dispatch, brief planning and handoff live in
`orchestrator.py`, `hyper_proactive.py` and `handoff.py`. A review-loop piece may edit the
three review-loop paths; a dispatch piece should not.

## Known pre-existing error outside the merge gate

In a full `python -m unittest discover -s orchestrator/tests -p "test_*.py"` run (374 tests),
`test_pr_review_loop.LiveAdapterTests.test_review_cleans_prompt_dir_when_command_fails` errors with
`AttributeError: module 'review_runner' has no attribute 'command'`. It reproduces identically on
baseline 53f5acc and on main 892e8f2, so it is a pre-existing review-loop failure, not caused by
dispatch or merge-gate changes. The in-scope suites pass clean on main: `tests/` 447 OK,
`ci_lint.py` ok, `secret_scan.py` 0 hits.
