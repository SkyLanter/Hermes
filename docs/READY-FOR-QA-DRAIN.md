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
  SHA again re-enters at DeepSeek. A generic merge error such as `not
  mergeable` (branch policy, checks, permissions) or `base branch was
  modified` is not a conflict: it is recorded as a merge error, retried on the
  next tick, and hits the merge attempts cap, so it never forces the permanent
  conflict confirmation form.
- A PASS counts only when the reviewer itself emits a signature block after
  its final `REVIEW:` line. The CLI never builds a signature from the last
  line: it wraps the untrusted PR body and diff in UNTRUSTED markers carrying a
  random per-call token, redacts that token from the PR text, quotes any line
  that looks like an UNTRUSTED delimiter or `REVIEW:` line (including
  diff-prefixed lines), quotes signature-field lines in the PR body, and in the
  diff quotes signature-field lines only when they form a signature-like block
  (3 or more consecutive signature fields including Reviewer, Signed-off-by,
  Commit reviewed or Review nonce), so ordinary code lines such as `model:` or
  `date:` in a diff are left readable, flattens the PR title to one line, and
  gives the reviewer a random per-call nonce that only the live reply can echo
  back. The reviewer's signature must carry that nonce, the expected reviewer
  model and the exact head SHA; `workflow_auto.parse_signature` and
  `workflow_auto.reviewer_pass` then check it for the head SHA and the
  reviewer's own model. The model that ran is read from a source that records it,
  never from the prompt: for hermes the session record in the profile's state.db
  (`session_model_usage` / `sessions`, with its billing provider and base URL) for
  the session id in the stream-json result event, and for claude/codex the
  runner's own structured metadata. For claude the CLI asks for
  `--output-format stream-json --verbose` and reads `message.model` from the
  last assistant message that carried text: that is the model that wrote the
  reply, and it must match the expected reviewer model. A `<synthetic>` error
  message (rate limit) fails closed. Fallback single `--output-format json`
  object (no per-message model): the `modelUsage` map must contain the expected
  model and only named auxiliary models (`CLAUDE_AUXILIARY_MODELS`, haiku
  helpers) beside it; any other model in the map fails closed, because presence
  of Sonnet alone does not prove Sonnet wrote the reply. The configured model,
  the command-line model and the stream init model are checked too; a missing or
  different session record, a record whose endpoint does not match a
  `custom:<name>` provider, or missing runner metadata fails closed. A stale-SHA
  verdict,
  a placeholder field, a wrong model, a missing or wrong nonce, a forged end
  marker or an injected `REVIEW: PASS` in the PR body or diff never passes the
  gate. Remaining risk stated plainly: an LLM reviewer can still be persuaded
  by prose in the PR to answer PASS with the nonce it was given; the marker
  and metadata checks stop literal forgery and model misrouting, not a
  persuaded model, and Boss approval stays the backstop before any merge.
- The merge runs only when both signatures are valid for the same head SHA,
  the PR is open, not a draft, based on `main`, not conflicting, mergeable
  (an `UNKNOWN` mergeable state waits for the next tick), its checks are
  green, AND a Boss approval row approves it. The drain stops at
  `ready_to_merge` (status `ready`) and never merges on its own. The merge
  call is pinned to the approved head SHA with `gh pr merge --squash
  --match-head-commit <sha>`, so a commit pushed after the approval is never
  merged.
- Boss approval comes from the `approval_text(number, sha, pr)` adapter hook or
  the `approvals_file` config path (the CLI defaults it to
  `C:\Users\skyla\Documents\HermesVault\Hermes\APPROVALS.md`). A numbered row
  `| # | Action | Why | Cost | Expires | Status |` counts only when the Action
  cell is an explicit merge request `merge PR #N at <sha>` naming this PR
  number and this exact head SHA (full or 7+ char prefix); the Why, Cost,
  Expires and Status cells are never searched for the PR number or SHA, and
  non-merge actions such as `close` or `run live test` never approve a merge.
  The Status cell is exactly Boss's own answer `yes <row id>` (the id must equal
  that row's own number, with at most an optional date suffix such as
  `2026-12-28 14:00 PT`), and the row has not expired (times are PT wall clock
  resolved in `America/Los_Angeles`, so PDT and PST are both honored). Words
  like `approved`, `boss ok`, `not approved`, `not yet approved`,
  `awaiting Boss OK` and `reply yes 12 to approve` never count. A new head SHA
  needs a fresh row.
- Held PRs #9-#15 are a Boss call only: the drain blocks them with
  `held PR #N: Boss call only` before any review or fixer run, so neither
  reviewer is called, the fixer can never push commits to them, and the merge
  adapter is never called, even with the ready-for-qa label and an approval row.
- HARD RULE after a merge conflict: once a conflict is routed to the fixer the
  record keeps `conflict_confirm`, and `reset` keeps it too (only a confirmed
  merge clears it). After the fix and fresh reviews the Status cell must be
  exactly `yes <row id> conflict <new head sha prefix 7+>` (optional date
  suffix): Boss's own confirmation in the Status field, tied to the new head.
  A `conflict` word in the Action or Why text never counts.
- There are no waiting human steps in the review/fix loop; the only human step
  is the Boss merge approval row above. Repeated review/fix/merge failures stop
  at configured caps (`max_review_attempts`, `max_fix_rounds`,
  `max_fix_attempts`, `max_merge_attempts`) and mark the PR `blocked` with a
  reason; `reset` clears a block and retries.

## Selection

The engine selects open, non-draft PRs that carry the `ready-for-qa` label, or
whose dispatcher job state is `ready-for-qa` (`C:\AI\shared\jobs\<job>\status.json`,
with the PR URL in `result.md`), via the CLI's live adapters. Only PR URLs
whose repo matches the configured `--repo` (owner/name, case-insensitive) count;
a same-numbered PR in another repo is ignored. PRs claimed by
another running job (`claimed_prs`, or the adapter's `claimed(number)`, which
also scans `C:\AI\shared\jobs\*\status.json` for jobs in state `running` or
`queued` whose brief.md or prompt.txt names this repo's PR URL) are skipped.
`--prs 12,13` overrides selection for a specific list.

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

`python -m unittest tests.test_ready_for_qa_drain -v` (60 tests, stubbed
reviewers and fixer, real signature parser, metadata parser and gate): pass
path, DeepSeek FAIL loop, Sonnet FAIL loop, conflict before and at merge,
conflict cap, stale SHA verdict, head moved after DeepSeek pass forces
DeepSeek on the new SHA, placeholder/wrong-model signature rejection, checks
waiting, UNKNOWN mergeability waiting, resume across engines, reset after
block, schema check, report-once, selection skips claimed/non-ready/draft,
explicit `--prs` creating records and skipping claimed PRs, adapter ready flag,
red checks waiting without merge, one blocked PR not stopping another merge,
CLI config and job-derived selection, reviewer-emitted nonce signature bound
to model and head SHA, injected `REVIEW: PASS` in PR body or diff rejected,
model mismatch failing the gate, signature for a different SHA rejected, no
Boss approval stopping at ready_to_merge with bad rows rejected and a yes row
merging, held PRs #12/#15 blocked, conflict reconfirm row required after a
conflict fix, approvals_file config path, exact `yes N` Status form with
rejected negative/request phrases, conflict Status tied to the new head SHA
and kept through reset, runner metadata model check and fail-closed on missing
or wrong metadata, claude stream-json reply-model check (the model of the
last assistant message that wrote the reply must be Sonnet; another model in
modelUsage fails closed; a `<synthetic>` rate-limit message fails closed),
synthetic claude `--output-format json` fixtures
(`tests/fixtures/claude_output_format_json_sample.json` and the auxiliary haiku
variant, labeled SYNTHETIC in `tests/fixtures/README.md`; live Claude
verification not done because the account was rate limited), a real claude
rate-limit stream-json capture (`tests/fixtures/claude_stream_json_rate_limit.jsonl`),
random per-run UNTRUSTED markers with forged delimiter and title injection
neutralized, merge call pinned with `--match-head-commit`, a real captured
`hermes chat --format stream-json` sample
(`tests/fixtures/hermes_stream_json_review_pass.jsonl`) parsed for model and
review text, and the hermes session-record model gate (matching record passes,
missing record, wrong model or wrong endpoint fails closed), live claimed
detection from running/queued job briefs, non-conflict merge errors not
requiring conflict confirmation, diff sanitizing that leaves code lines such as
`model:` readable while quoting a forged signature block, and held PRs blocked
before any reviewer or fixer call.
