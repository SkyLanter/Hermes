# review-sendback

Automatic send-back loop for the review chain. Separate from the review-chain routing piece.

The chain runs: Fix -> DeepSeek 1214 review -> Sonnet 5.6 review -> Merge.

Rules implemented here:

- A FAIL from DeepSeek 1214 or Sonnet 5.6 sends the piece back to Fix with a SendBack record
  (reviewer, head SHA, round number) and re-enters the chain at DeepSeek 1214 once a fix is pushed.
- A merge conflict never merges. It sends the piece back to Fix with reason MergeConflict and
  re-enters the chain at DeepSeek 1214.
- Both reviews must pass on the same head SHA before a merge attempt is accepted.
- Review results and merge results for a stale SHA or an out-of-order stage are ignored.
- drive() runs the whole loop automatically until Merged; nothing waits for a human.

## API

- Stage, Reviewer, MergeOutcome, SendBackReason, SendBack, Action, Event
- Chain::new(), Chain::on_event(event) -> Action, Chain::stage(), Chain::head_sha(),
  Chain::round(), Chain::last_sendback()
- drive(chain, max_steps, fix, deepseek, sonnet, merge) -> DriveResult

## Use from the routing piece

The routing piece owns the chain placement and calls:

- `Chain::on_event(Event::FixPushed { sha })` when a piece finishes at ready-for-qa or pushes a fix.
- `on_event(Event::DeepSeek { sha, passed })` with the DeepSeek 1214 verdict.
- `on_event(Event::Sonnet { sha, passed })` with the Sonnet 5.6 verdict.
- `on_event(Event::Merge { sha, outcome })` after the merge attempt.
- `drive(...)` to run the whole loop automatically with no human step.

This crate only contains the send-back state machine and driver; it shares no files with the
routing piece.

## Test

cargo +stable-x86_64-pc-windows-gnu test

Host note (NUC2): the default MSVC toolchain has no VS build tools installed, so `link.exe`
resolves to git-bash's link and linking fails. Use the installed GNU toolchain, which works:
`cargo +stable-x86_64-pc-windows-gnu test`.
