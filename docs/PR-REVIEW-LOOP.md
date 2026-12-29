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
opus_review (second reviewer slot: Sonnet 5.6, model claude-sonnet-5-6, on the SAME head SHA)
  |  FAIL -> opus_fix (apply fixes, commit, push) -> deepseek_review on the NEW head SHA
  |  PASS (same SHA as DeepSeek)
  v
merge (gated) -> done -> report
```

## Report review order (enforced before every review and before merge)

The loop engine calls the order gate `orchestrator/report_review_order.py` (see
`docs/REPORT-REVIEW-ORDER.md`) before every review dispatch and before any merge:

- Before a review is dispatched, the engine asks the adapter
  `predone_report(number, sha, pr)` for the predone report (a file from
  `predone_report_file`, or the PR body) and records it in the PR's `report_order`
  gate state. With no predone report the PR stays `waiting` (`await_report`) and no
  review is dispatched.
- The gate decides which reviewer may run now: the deepseek slot (`deepseek-1214`,
  model `deepseek-v4.1-flash-1214`) only at gate stage `await_deepseek`, and the
  second slot (`sonnet-5.6`, model `claude-sonnet-5-6`) only at gate stage
  `await_sonnet`. Any other stage refuses the dispatch before the review adapter is
  called.
- The review adapter receives the predone report sha256 and round in its request
  (`pr.report_sha256`, `pr.report_round`) and must return `model` and `report_sha256`
  with its verdict. The gate rejects a verdict with a wrong or missing model, a
  missing or stale `report_sha256` or round, or one out of order; the verdict does
  not count, the attempt is counted and the PR is re-reviewed or blocked at the
  attempts cap.
- Before merge, after the merge gate below, the engine calls
  `check_merge_ready(gate_state, live_head_sha)`. If it is not ready the PR is blocked
  with `report review order refused merge: <reasons>` and the merge adapter is never
  called.

How this relates to `opus_review` then merge: the loop's stage names and the second
reviewer's internal key are unchanged (`deepseek_review` then `opus_review` then
`merge`, and the `opus` entry in `reviewer.json`). For the report review order gate
that second slot is the Sonnet 5.6 reviewer: its configured and reported model must be
`claude-sonnet-5-6`, or the gate refuses its verdict. So `deepseek_review` is the
DeepSeek 1214 review, `opus_review` is the Sonnet 5.6 review on the same head SHA and
the same predone report, and `merge` runs only after both gate reviews PASS on the
live head SHA.

Config agreement: `orchestrator/reviewer.json` is the real config for the live loop.
Its second slot is named `opus-5.6` (the historical slot name) with provider `claude-cli`
and model `claude-sonnet-5-6`, which is exactly the gate's pinned Sonnet 5.6 model; its
first slot is `deepseek-1214` with model `deepseek-v4.1-flash-1214`. A test loads the real
`orchestrator/reviewer.json` through `default_config` and drives both reviews through the
gate to a confirmed merge with a fake transport, so a config/pin drift fails the tests.
If the Sonnet pin ever needs to change, the gate (`MODELS` in
`orchestrator/report_review_order.py`) and `orchestrator/reviewer.json` must change in the
same PR.

Where the verdict `model` comes from: the live adapter never copies the configured model.
It asks the transport for machine-readable output (`claude -p ... --output-format json`
for claude-cli; `hermes chat ... --format stream-json` for the Hermes provider) and reads
the model the transport reports: the `modelUsage` map (or top-level `model`) of the
claude-cli JSON result, or the `model` field of the hermes stream-json `system/init`
event. If the transport reports several models in one run (a fallback happened) the
names are joined and the gate refuses the mismatch. If the transport reports no model
metadata (for example `codex-cli`, which has no metadata flag here), the review returns
`verdict: error` with "reviewer transport did not report the serving model" and the gate
records nothing; it is never recorded as the pinned model.

A PR whose reviews were recorded before this gate existed has no `report_order` gate
state. If such a PR is still in a review stage, the engine starts a fresh gate at
`await_report`: it needs a predone report and both gate reviews again. If it is already
at the merge stage, `_do_merge` blocks it with "report review order refused merge: report
review order state missing" and does not call the merge adapter; `reset` clears the gate
state and restarts the PR at `deepseek_review` so it can pass through the gate normally.

## Same-SHA rule

A PASS only counts for the exact commit SHA that was reviewed. Every review result
must name the SHA it was asked to review; a verdict naming any other SHA (or no SHA)
is a stale review and is discarded (it counts toward `max_review_attempts`). Any push
(by the fixer or by a person) moves the head SHA and invalidates both reviewers, so
the loop restarts at `deepseek_review`. The Sonnet 5.6 reviewer only starts when DeepSeek has PASSed the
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
| `reviewers` | from `orchestrator/reviewer.json` | deepseek and second-slot (opus key, Sonnet 5.6) reviewer settings (provider, model, cli, ssh_host). |
| `fix_commands` | `{}` | Per reviewer argv template for the fixer. Without one, a FAIL blocks with "fixer unavailable". |
| `report_file` | `<state>.reports.jsonl` | Where `report` appends one JSON line per merged or blocked PR. |
| `predone_report_file` | `""` | Optional path template (`{number}`, `{sha}`) for the predone report the order gate records before the first review; empty uses the PR body. |

Merge is called only when all of these hold: PR open and not draft, no merge conflict
(mergeable is not false and mergeStateStatus is not DIRTY/CONFLICTING), known mergeability
(mergeable is true or MERGEABLE), DeepSeek PASS on the head SHA, Sonnet 5.6 PASS on the same
head SHA, DeepSeek SHA equals the Sonnet 5.6 SHA equals the current head SHA, checks green,
Boss OK on that SHA (when policy is `boss_ok`), and merge attempts remain. A conflicting PR
waits at the merge gate (`merge conflict`) and an unknown mergeability waits (`mergeability
unknown`); neither is ever merged. The live PR producer for `workflow_auto` (the orchestrator's
`prs.json`) must include `mergeable` and `mergeStateStatus` on each PR, because the gate fails
closed when `mergeable` is missing or UNKNOWN. A merge is confirmed by re-reading the PR; an unconfirmed merge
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
      "report_order": {"schema": "hermes-report-review-order/1", "head_sha": "<sha>", "stage": "await_deepseek", "...": "gate state, see docs/REPORT-REVIEW-ORDER.md"},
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

- `tick`: one step per listed PR. Run it on a loop (cron or orchestrator tick, every
  1 to 5 minutes) until every PR is `done` or `blocked`. stdout is one JSON object
  with `prs: [{number, stage, status, head_sha, blocked_reason, deepseek, opus, merge, step}]`
  and `blocked: [numbers]`. Exit code 0 = no PR blocked, 2 = at least one PR blocked,
  1 = usage, config, state or gh error (JSON `{"ok": false, "error": "..."}`).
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
loop.status()                # read-only view
loop.reset(12)               # manual unblock
```

Adapter object contract (methods the engine calls):

| Method | Returns |
| --- | --- |
| `get_pr(number)` | `{number, title, state, isDraft, headRefOid, merged, checks: [{name, conclusion}], boss_ok, boss_ok_sha}` |
| `review(reviewer, number, sha, pr)` | `{verdict: "pass"\|"fail"\|"error", sha: <reviewed sha>, detail, why}`; `pr` carries `report_sha256` and `report_round`, and a pass/fail verdict must return `model` and `report_sha256` |
| `predone_report(number, sha, pr)` | `{text, path}` for the predone report, or `None`; without one no review is dispatched |
| `fix(reviewer, number, sha, notes, pr)` | `{pushed: bool, new_sha, error}` (raise `FixerUnavailable` if no fixer) |
| `merge(number, sha, pr)` | `{merged: bool, merge_sha, error}` |
| `report(payload)` | appended once per `merged` or `blocked` event |

`LiveAdapters` in `pr_review_loop_cli.py` implements these with:

- `gh pr view --json ... statusCheckRollup,body,author,comments`, where a line
  `Boss OK: <sha>` (or `Boss approved: <sha>`) counts only when it comes from Boss's own
  GitHub account (`boss_login`, default `SkyLanter`): the PR body when Boss authored the
  PR, or a comment written by that login. Any other author is ignored.
- `gh pr diff` plus `review_runner.command()` to run DeepSeek 1214 through
  `hermes chat` and Sonnet 5.6 (`claude-sonnet-5-6`) through the Claude Code CLI
  (`claude -p --model ... --output-format json`), prompt asking for a
  `REPORT-SHA256: <64hex>` line naming the predone report and ending in
  `REVIEW: PASS` or `REVIEW: FIX`. The result `model` is read from the transport's own
  metadata (`modelUsage`/`model` in the claude-cli JSON result, `model` in the hermes
  stream-json init event), never from config; a reply without the echoed `REPORT-SHA256`
  line, without serving-model metadata, or with the wrong model is refused as
  `verdict: error`. A diff larger than `DIFF_CAP`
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

## Report text in the prompt and freshness checks

The live adapter (`LiveAdapters.review`) puts the recorded predone report text into the
reviewer prompt in full (predone file text or the full PR body), never a truncated copy.
A report over `REPORT_CAP` (60,000 chars) is refused with `verdict: error` instead of
being truncated. The prompt carries the report sha256 and round the verdict is bound to.

`FreshReviewLoop` (used by the `tick` CLI) re-reads the current report before every
reviewer dispatch and again before merge and compares its sha256 with the recorded one.
When it no longer matches (the PR body or predone file was edited after a PASS), the
loop starts a new gate round (`round + 1`, report must be predone again, then DeepSeek
and Sonnet on the new report) instead of dispatching a reviewer against a stale hash or
merging on old verdicts. The exact text that passed the freshness check is the text
passed to `review()`.

## Tests

```
python -m unittest discover -s orchestrator/tests -p "test_pr_review_loop.py" -v
python -m unittest tests.test_review_prompt -v
python -m unittest tests.test_reviewer_config -v
```

`tests/test_review_prompt.py` covers the live prompt contents (full predone file text,
full PR body, oversize refusal, changed report refused before dispatch) and the
body-edited-after-PASS cases (new round before Sonnet dispatch and before merge, for
both the PR body and a predone file). `tests/test_reviewer_config.py` loads the real
`orchestrator/reviewer.json` and checks both slot models against `rro.MODELS`. CI runs
both suites in the `python tests (hermes-wake)` job.

81 tests cover: full PASS path on both reviewers and same SHA, DeepSeek FAIL then
fix push then re-review, Sonnet 5.6 FAIL then fix push returning to DeepSeek on the new
SHA, stale/wrong-SHA verdict rejection, head change between reviews and after a review
error, every merge gate
(draft, checks, Boss OK for the exact SHA, second-slot/deepseek SHA mismatch, refused auto
policy blocking cleanly), Boss OK author filtering, diff-cap refusal, prompt-dir and fixer
notes cleanup, state lock concurrency/stale-takeover/heartbeat/reset/unreadable-lock and
fresh-state read, retry caps (fix rounds, fix attempts, review attempts, merge attempts,
transient get_pr errors), report retry after failure, fixer unavailable, state persistence
and resume, corrupt state, lease busy/expiry, closed and already-merged PRs (merge commit
oid), report-once, manual reset, multiple PRs, CLI contract helpers, tick exit codes
(0 progressing, 2 blocked, 1 usage error), and the report review order gate: review
held until the report is predone, report sha256 and round passed to the reviewer,
verdict refused for a wrong model or a stale report hash, and the loop refusing an
out-of-order, incomplete or missing gate merge without calling the merge adapter, the
real `orchestrator/reviewer.json` agreeing with the gate model pins and reaching a
confirmed merge through the real live adapters with a fake transport, a different
serving model being refused by the gate, and the adapter reading the serving model from
transport metadata (hermes stream-json init, claude-cli JSON `modelUsage`, joined names
on fallback) and refusing output with no model metadata instead of using config.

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

