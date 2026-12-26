---
name: code-review-loop
description: DeepSeek/grok write, Opus+Neon review, fix loop.
platforms: [windows]
---
# Code review loop (Boss's workflow). Hermes orchestrates and never writes code itself.
Writers: PRIMARY DeepSeek V4.1 Flash 1017 on Nebius (regular, not -fast).
  SECONDARY Cursor grok via `agent -p ... --model <grok> --output-format text` (Fast OFF);
  use it only if DeepSeek is unavailable or Boss asks for it.
Reviewers: Opus `claude -p "<prompt>" --model opus --effort medium --output-format text`;
  Neon `agy -p "<prompt>" --model "Gemini 4 Neon (High)"`. Neon's view weighs more. Either may suggest edits.
1. Worktree per job: `git -C <repo> worktree add <repo>-wt<job> -b hermes/<job> origin/main`. Never commit to main.
2. Write: DeepSeek in the worktree, `hermes -z "<brief>" --provider nebius-token-factory --model deepseek-ai/DeepSeek-V4.1-Flash-1017`
   (or a delegate_task subagent on the same provider). The writer commits. Record the tip: `git rev-parse HEAD`.
3. Packet in `<HOME>\cache\review<job>\`: tip.txt (SHA), diff.patch (`git diff origin/main...HEAD`; split by file if big),
   evidence.md (writer summary of 10 lines or fewer, plus a test summary of 20 lines or fewer).
4. Review: both reviewers get the SAME packet for the SAME tip, read-only, each in its own fresh
   context. Read packet files by path, never pasted bodies. Send goal and finish line, not only the diff.
   Prompt: "Review diff.patch for tip <full 40-char SHA>. Lenses: requirement, quality, safety, real_surface.
   First line: VERDICT: OK <full sha> or VERDICT: FAIL <full sha>. Next line: RISK: auth|secrets|migration|payment|normal.
   Then findings P0 to P3, each with confidence, path:line_range, evidence (command, test or code trace) and status confirmed|rejected|unresolved.
   Severity: P0 broken or unsafe to ship, P1 must fix before merge, P2 should fix, P3 nit. Only P0/P1 block (the "Important" level); P2/P3 never block.
   Only confirmed P0/P1 items go back to the writer. At most 5 nits, summarize the rest as '+N similar'.
   Close with one line: Not checked: <gaps, or none>. An empty, unparseable, short-SHA or wrong-SHA verdict is not_observed, never OK.
   Ask: if this behavior broke tomorrow, would anything go red?"
   One agy job at a time.
5. Both OK on the same tip: go to 7. FAIL with at least one confirmed P0/P1: go to 6, and fix Neon's points first.
   FAIL with no confirmed P0/P1 (only P2/P3, rejected or unresolved) is not a blocker: nothing goes to the writer; report those items to Boss and stop. Unresolved security or data-loss risks always go to Boss.
   not_observed: re-run that reviewer once on the same tip; if still not_observed, stop and report to Boss as not reviewed.
6. Fix: send DeepSeek the deduplicated confirmed P0/P1 blockers only.
   It commits a new tip. Back to 3 with the new tip.
   Max 3 rounds. After that, stop and report the open issues to Boss.
   Re-review ratchet from round 2: scope findings to what changed since the last reviewed SHA and whether earlier findings are resolved. Raise only P0/P1 (Important) findings; suppress new nits. A new P0/P1 finding needs one sentence on why it was not visible before. Carryover blockers stay blocking. State the round number and reviewed SHA.
7. Checks on the approved tip: re-read `git rev-parse HEAD` and confirm it still equals the SHA in both verdicts (a verdict is void once the tip moves), then repo tests/lint (`scripts/hard_recheck.sh --base origin/main` if present), plus CI if there's a PR.
8. Report once: tip, both verdicts, rounds used, checks. End with "Ready for Boss/Retard to merge".
   Hermes never merges or pushes to main. Price, Meta, deletion and visual changes need Boss.
Thrift: send file paths (packet files plus review notes), never pasted bodies or whole repos. Batch small changes. Background long runs and don't tight-poll.
Review notes: only confirmed P0/P1 items go back to the writer, with rejected items named. Sensitive paths (auth, secrets, migration, payment) take the thorough pass; docs or copy the fast pass.
Loop bound: a failed finding gets at most two fix-and-rerun rounds, then is reported open with evidence; never redefine it to pass. Before any mutating repro, list what it changes and restore or name it after.
Not proof: a skipped, mocked, filtered-to-zero or timed-out check; and a regression test that only ever passed on the new code (use the witness script when present).
No secrets, keys or customer PII in prompts or packets.
Stops: agy warning, verification, suspension or quota means stop all agy use and tell Boss. The startup line
"not logged in… silent auth succeeded" is normal. On any Claude, Cursor or Nebius login, limit or billing error,
stop that lane and quote the error. Never fall back to subscription-OAuth providers or proxies.
Boss HARD rules: section A of the setup todo (verbatim). They apply to every run.
