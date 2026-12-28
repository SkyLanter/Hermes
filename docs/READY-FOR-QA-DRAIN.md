# Ready-for-qa drain (one Boss OK before every merge)

Boss's goal (2026-12-27): a ready-for-qa item is drained through both reviews
automatically. The merge itself always needs an explicit Boss OK (approval row
in `Hermes/APPROVALS.md`, or the adapter `approval_text` hook). The engine lives
in `orchestrator/workflow_auto.py` (`ReadyForQaDrain`) and the live CLI/adapters
in `orchestrator/ready_for_qa_drain_cli.py`.

## Chain

    ready-for-qa item
        -> DeepSeek 1214 review (model deepseek-v4.1-flash-1214)
        -> Sonnet 5.6 review (model claude-sonnet-5-6) on the SAME head SHA
        -> ready_to_merge (status ready: both reviewers passed, ready to merge)
        -> Boss approval row names this PR and this exact head SHA
        -> merge (squash, --match-head-commit <sha>)
        -> done

- A FAIL from DeepSeek or Sonnet sends the PR to the fixer for that reviewer.
  The fixer pushes a new head SHA. The new SHA clears both earlier
  signatures and every per-SHA counter, so the PR re-enters at DeepSeek.
- A merge conflict (label/mergeable state `CONFLICTING`, or a conflict error
  from the merge call) sends the PR to the merge fixer (rebase/push). The new
  SHA again re-enters at DeepSeek.
- A PASS counts only when the reviewer itself emits a signature block after
  its final `REVIEW:` line. The CLI never builds a signature from the last
  line: it wraps the untrusted PR body and diff in UNTRUSTED markers, prefixes
  any signature-like or REVIEW line inside them, and gives the reviewer a
  random per-call nonce that only the live reply can echo back. The reviewer's
  signature must carry that nonce, the expected reviewer model and the exact
  head SHA; `workflow_auto.parse_signature` and `workflow_auto.reviewer_pass`
  then check it for the head SHA and the reviewer's own model. The CLI also
  checks that the configured model and the model on the runner command line
  match the expected reviewer model. A stale-SHA verdict, a placeholder field,
  a wrong model, a missing or wrong nonce, or an injected `REVIEW: PASS` in
  the PR body or diff never passes the gate.
- The merge runs only when both signatures are valid for the same head SHA,
  the PR is open, not a draft, based on `main`, not conflicting, mergeable
  (an `UNKNOWN` mergeable state waits for the next tick), its checks are
  green, AND a Boss approval row approves it. The drain stops at
  `ready_to_merge` (status `ready`) and never merges on its own.
- Boss approval comes from the `approval_text(number, sha, pr)` adapter hook or
  the `approvals_file` config path (the CLI defaults it to
  `C:\Users\skyla\Documents\HermesVault\Hermes\APPROVALS.md`). A numbered row
  `| # | Action | Why | Cost | Expires | Status |` counts only when the Action
  names this PR number and this exact head SHA (full or 7+ char prefix), the
  Status shows Boss approval (`yes N` for that row, or approved / boss ok; no,
  denied, declined, rejected, closed, expired and pending never count), and
  the row has not expired (times are PT). A new head SHA needs a fresh row.
- Held PRs #9-#15 are a Boss call only: the drain blocks them with
  `held PR #N: Boss call only` and never calls the merge adapter, even with
  the ready-for-qa label and an approval row.
- HARD RULE after a merge conflict: once a conflict is routed to the fixer the
  record keeps `conflict_confirm`. After the fix and fresh reviews the approval
  row must also contain the word `conflict` (Boss confirms again after the
  conflict fix). The flag clears only on a confirmed merge or `reset`.
- There are no waiting human steps. Repeated review/fix/merge failures stop
  at configured caps (`max_review_attempts`, `max_fix_rounds`,
  `max_fix_attempts`, `max_merge_attempts`) and mark the PR `blocked` with a
  reason; `reset` clears a block and retries.

## Selection

The engine selects open, non-draft PRs that carry the `ready-for-qa` label, or
whose dispatcher job state is `ready-for-qa` (`C:\AI\shared\jobs\<job>\status.json`,
with the PR URL in `result.md`), via the CLI's live adapters. Only PR URLs
whose repo matches the configured `--repo` (owner/name, case-insensitive) count;
a same-numbered PR in another repo is ignored. PRs claimed by
another running job (`claimed_prs`, or the adapter's `claimed(number)`) are
skipped. `--prs 12,13` overrides selection for a specific list.

## State

One JSON file, schema `hermes-ready-for-qa-drain/1`, saved atomically after
every step; an exclusive lock file (`<state>.lock`) stops two ticks racing;
a tick re-reads state under the lock, so a crash resumes from the last stage.
A wrong schema raises `DrainStateError` and the file is never overwritten.

## CLI

    python orchestrator/ready_for_qa_drain_cli.py tick   --repo SkyLanter/Hermes --state C:/AI/ready-for-qa-drain.json
    python orchestrator/ready_for_qa_drain_cli.py status --state C:/AI/ready-for-qa-drain.json
    python orchestrator/ready_for_qa_drain_cli.py reset  --state C:/AI/ready-for-qa-drain.json --pr 97

`tick` exit codes: 0 all progressing/waiting/merged, 2 at least one blocked,
1 config/state/usage error. The fixer is configured in the JSON config
(`fix_commands`: `{"default": ["cmd", "{number}", "{sha}", "{notes_file}"]}`);
with no fix command a FAIL/conflict records a fix error and hits the cap.

Reviewer settings come from `orchestrator/reviewer.json` when present
(DeepSeek entry for `deepseek`; the Claude entry is forced to Sonnet 5.6
`claude-sonnet-5-6`), otherwise the built-in defaults.

## Tests

`python -m unittest tests.test_ready_for_qa_drain -v` (37 tests, stubbed
reviewers and fixer, real signature parser and gate): pass path, DeepSeek FAIL
loop, Sonnet FAIL loop, conflict before and at merge, conflict cap, stale SHA
verdict, head moved after DeepSeek pass forces DeepSeek on the new SHA,
placeholder/wrong-model signature rejection, checks waiting, UNKNOWN
mergeability waiting, resume across engines, reset after block, schema check,
report-once, selection skips claimed/non-ready/draft, explicit `--prs` creating
records and skipping claimed PRs, adapter ready flag, red checks waiting
without merge, one blocked PR not stopping another merge, CLI config and
job-derived selection, reviewer-emitted nonce signature bound to model and head
SHA, injected `REVIEW: PASS` in PR body or diff rejected, model mismatch
failing the gate, signature for a different SHA rejected, no Boss approval
stopping at ready_to_merge with bad rows rejected and a yes row merging, held
PRs #12/#15 blocked, conflict reconfirm row required after a conflict fix,
approvals_file config path and manual reset clearing conflict_confirm.
