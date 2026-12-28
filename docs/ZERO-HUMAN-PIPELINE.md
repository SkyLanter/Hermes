# Zero-human-step pipeline (handoff -> plan -> dispatch -> worker -> reviews -> Boss OK -> merge)

`docs/PR-REVIEW-LOOP.md` is the engine contract. This note covers the wiring that runs the
chain end to end with exactly one human step: Boss OK naming the exact head SHA at the
merge gate. `boss_ok` is the only live merge policy; no policy auto-merges without Boss.

```
handoff.submit
  -> orchestrator inbox instruction (orchestrator/handoff.py)
  -> orchestrator plans it (manager) and saves the plan (orchestrator/orchestrator.py)
  -> orchestrator dispatches the phase-1 briefs to the worker queue (device router)
  -> worker finishes (status.json done + result.md with Verdict: PASS and a PR opened line)
  -> orchestrator marks the plan done and review_loop_hook launches the loop CLI
     (orchestrator/priority_review_workflow.json, pr_review_loop_cli first)
  -> DeepSeek 1214 reviews the head SHA (reviewer.json deepseek-1214)
  -> Sonnet 5.6 reviews the SAME head SHA via the Claude Code CLI (reviewer.json sonnet-5.6)
  -> the review step fills the PR body Review signature block for that head SHA
  -> merge gate: both PASS on that head SHA, green checks, PR mergeable (no conflict),
     valid review signature, and Boss OK naming that exact head SHA
```

## Reviewer settings (`orchestrator/reviewer.json`)

- First reviewer: `deepseek-1214`, provider `custom:openkodo`, model `deepseek-v4.1-flash-1214`.
- Second reviewer: `sonnet-5.6`, provider `claude-cli`, model `sonnet-5.6` (the Claude CLI
  alias `claude-sonnet-5-6`; it only runs on the Claude Code CLI subscription).
- The merge policy defaults to `boss_ok` in the engine config and is never read from
  `reviewer.json`. `boss_ok` is the only live policy: the merge gate always requires
  `Boss OK: <sha>` from `boss_login` naming the exact head SHA, both reviewers PASS on that
  SHA, green checks, a mergeable PR and a complete PASS review signature. Any other policy
  value blocks the PR (`unknown merge policy`) and never merges. An explicit per-run
  (`--merge-policy` or `--config`) or per-PR (`merge_policy_overrides` map) override is
  required to change it.

## Engine and runner

- `orchestrator/pr_review_loop.py` / `pr_review_loop_cli.py` is the durable state machine.
  Reviewer slots are `deepseek` then `sonnet` (stages `deepseek_review`, `deepseek_fix`,
  `sonnet_review`, `sonnet_fix`, `merge`, `done`, `blocked`). An old state file with the
  `opus` slot key or `opus_*` stages is migrated onto the `sonnet` slot when loaded.
- `orchestrator/review_loop.py` (fallback runner) defaults reviewer 2 to `sonnet-5.6`
  (`claude-sonnet-5-6`); `--merge-policy` accepts only `boss_ok` (env
  `REVIEW_LOOP_MERGE_POLICY`) and any other value exits 1. It also checks mergeable state
  and the review signature before merging.
- `orchestrator/priority_review_workflow.json` lists `pr_review_loop_cli` first, so the
  orchestrator's PR-opened and job-done hooks launch the state machine, with
  `merge_policy: boss_ok` in the config it passes.

## Proof

`tests/test_zero_human_pipeline.py` runs the chain end to end with the PR stubbed:

```
python -m unittest tests.test_zero_human_pipeline -v
```

It drives the real handoff, orchestrator planning/dispatch/advance, the review hook and the
real CLI tick with stubbed `gh` and reviewer commands, then asserts the reviewer order
(DeepSeek 1214, then Sonnet 5.6 on the same SHA), that the PR body signature block was
filled for that SHA, and that without Boss OK the PR waits at the merge gate and never
merges.
