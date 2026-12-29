# Urgent work status (2026-12-28)


Goal: fix the PR review workflow and the NUC2/NUC3 worker hang with astra 6.3, plus model routing and token leaks, all live on all devices.

DONE and live:
- Review workflow: parallel reviewer slots (SLOT_COUNT = 4 in C:/AI/orchestrator/reviewer_slot.py), second-review fallback sol 6.2 via Codex (pr_chain.py astra()), review size limit raised to 700_000 chars (review_runner.py MAX_MATERIAL), orchestrator no longer blocks new plan reviews while a plan runs. Deployed 16:39 and 17:44 PT. Tests: 64 OK in C:/AI/orchestrator. PRs merging again (PR #83 17:12, PR #100 17:54, PR #160 17:29).
- Token leaks (astra 6.3 found and fixed 4): PR review reuse per head SHA, brain decision reuse on unchanged workload, no immediate retry on rate limit/refusal, passing QA summary no longer counted as failure. Deployed 17:08 PT, 56 tests OK.
- Model routing: new C:/AI/orchestrator/model_route.py; handoff.py and orchestrator.py route a named Claude model to the Claude Code CLI and a named ChatGPT model to the Codex CLI, never a silent DeepSeek fallback. Deployed 17:14 PT, 63 tests OK. Real proof: model_route ran gpt-6.3-astra through Codex, state ready-for-qa, result "ROUTE OK".
- 1M context: C:/hermes/home/config.yaml routerplus model context_length set to 1000000 (was 131072, added 14:32 PT today). Gateway restarted 17:21 PT; log confirms pin at 1,000,000 tokens (provider advertises 1,048,576).
- PR #160 (refusal-router bounded fail-fast) both reviews PASS on b0f2f18, MERGED to main 17:29 PT.

OPEN (the only urgent item left):
- Worker hang on NUC2/NUC3: the stall guard patch is PR #120 (branch fix/worker-stall-timeout-pr, head 3cdd1ba, files device-router/stall-timeout/worker-stall-timeout.patch + README + dispatcher-merge-plan.md). Not merged, not rolled out to NUC2/NUC3 yet.
- Last review finding (DeepSeek FIX 18:10 PT): kill_pid_tree sets cleanup_pending=True and never clears it when the kill fails, so the job wedges forever (main loop and adopted loop skip cleanup_pending jobs, verified_root refuses to adopt them). Fix: clear cleanup_pending when the kill fails and the root is still alive, or retry cleanup instead of skipping; add a regression test.
- BLOCKED: astra 6.3 hit the ChatGPT usage limit at 18:22 PT; resets 8:24 PM PT. Partial edit reverted; branch stays at verified 3cdd1ba.
- Review chain paused: C:/AI/orchestrator-home/orchestrator/pr_chain.OFF exists (Boss: only the hang fix, no other PRs). Remove it when PR 120 is merged.
- DeepSeek fix jobs for PR 120 closed (prfix-120-b2, prfix-120-b3) so only astra touches it. Inbox job prfix-120-r3.json renamed .astra.
- DeepSeek swarm for token leaks: plan W-20261228-170540-85bce4, 6 read-only audit briefs, still running, no reports yet.

Resume at 8:24 PM PT: run astra on /c/hermes/home/cache/scratch/pr120fix with /c/hermes/home/cache/scratch/pr120-prompt3.txt, commit and push, re-review PR 120, merge, roll out to NUC2/NUC3, then remove pr_chain.OFF.
