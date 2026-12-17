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
4. Review: both reviewers get the SAME packet for the SAME tip, read-only. Prompt:
   "Review diff.patch for tip <SHA>. First line: VERDICT: OK or FAIL. Then numbered issues with file:line + fix."
   One agy job at a time.
5. Both OK on the same tip: go to 7. Any FAIL or disagreement: go to 6, and fix Neon's points first.
6. Fix: send DeepSeek the deduplicated issue list. It commits a new tip. Back to 3 with the new tip.
   Max 3 rounds. After that, stop and report the open issues to Boss.
7. Checks on the approved tip: repo tests/lint (`scripts/hard_recheck.sh --base origin/main` if present), plus CI if there's a PR.
8. Report once: tip, both verdicts, rounds used, checks. End with "Ready for Boss/Retard to merge".
   Hermes never merges or pushes to main. Price, Meta, deletion and visual changes need Boss.
Thrift: send diffs plus short evidence, never whole repos. Batch small changes. Background long runs and don't tight-poll.
No secrets, keys or customer PII in prompts or packets.
Stops: agy warning, verification, suspension or quota means stop all agy use and tell Boss. The startup line
"not logged in… silent auth succeeded" is normal. On any Claude, Cursor or Nebius login, limit or billing error,
stop that lane and quote the error. Never fall back to subscription-OAuth providers or proxies.
Boss HARD rules: section A of the setup todo (verbatim). They apply to every run.
