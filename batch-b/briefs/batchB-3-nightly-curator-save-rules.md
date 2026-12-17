title: BATCH B3 - nightly lessons-to-skills curator + skill save rules (test copy)
difficulty: hard
review: yes
notify: no
kind: coding

# BATCH B3 (test copy): S-2 nightly curator with self-run guards + S-3 skill save rules
Job tag for commits: [B3]. B1 and B2 are done: reuse tune\tools-b\skill_lint.py.

Why (audit): the 58 KB lessons log is only appended to; the same misses repeat ("build not in job folder" in 4 of 4 reviews). Auto-save fired on a 1-call guard test and saved a junk skill (v5-1-create-folder-c-guards); 185 skills, no curation. Boss: Hermes updates its own skills nightly with NO Opus or outside review gate; the guards are self-run: a size cap, a backup of the previous version, a self-test, and an automatic rollback if results get worse.

## 1. Lessons inbox
- C:\AI\shared\hermes-tuning\b\lessons-inbox\*.jsonl, one JSON per line: {"ts","job_id","kind","source":"job|review|boss","lesson","skill_hint"}.
- tune\tools-b\add_lesson.py: CLI to append 1-3 lesson lines for a job (validates fields, max 300 chars each).
- Seed the inbox with real lessons: extract repeated issues from C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and the baseline/batch job result.md files in C:\AI\shared\jobs-tune (read-only), at least 12 lines including some repeats.

## 2. S-2: tune\tools-b\skill_curator\curator.py (the nightly step)
Steps: read the inbox since the last run -> group similar lessons -> repeats (2+) become a patch to the owning skill (skill_hint or best match among skills\tuning\*) or a new rule line; singles wait. Patch text is written by DeepSeek through hermes -p hermes-tune -z (the normal router); a --no-llm mode uses a deterministic template so tests run offline.
Self-run guards, all enforced in code:
1. Size cap: SKILL.md stays <= 8,000 bytes (and the whole skills\tuning pack <= a configured total); a patch that would exceed it is rejected and logged.
2. Backup: before any write, copy the previous version to C:\AI\shared\hermes-tuning\b\curator\backups\<time>\<skill>\ with a sha256 manifest; keep the last 14 runs.
3. Self-test: tune\tools-b\skill_curator\selftest.py scores a skill BEFORE and AFTER the patch: skill_lint hard checks (fail = 0) plus eval cases in tune\tools-b\skill_curator\cases\<skill>.json (required facts/phrases that must stay present, forbidden phrases, the lesson the patch must now cover). Score 0-100.
4. Auto-rollback: if any hard check fails or the after-score is lower than the before-score, restore from the backup and prove the restored files' sha256 match the manifest. Logged as ROLLBACK.
Flags: --dry-run (plan only, writes nothing anywhere: prove with hashes before/after), --skills-root <dir> (default C:\hermes\home\profiles\hermes-tune\skills\tuning; refuse any root outside the hermes-tune profile or %TEMP%), --force-worse (test hook: applies a deliberately bad patch, e.g. deletes required facts, to prove the rollback), --no-llm, --since.
Report: C:\AI\shared\hermes-tuning\b\curator\reports\<date>.json and a short .md, mirrored to tune\vault-test\05-HERMES-OUTPUTS\curator\ (deploy -Part vault).
Schedule: tune\proposed-live\nightly-curator.md + a ready script for ~5:30 AM PT on the Acer (easy job) applied only at merge; do NOT create any scheduled task now.

## 3. S-3: when a skill gets saved
- tune\skills\skill-save-rules\SKILL.md: save or patch a skill ONLY (a) after a verified job success with 10+ calls, (b) after a failure that was then fixed (most valuable), (c) after a Boss correction (patch the owning skill, do not make a new one). Never for chat, tests, guard tests or runs under 10 calls. New skills go to skills\_staging\<name>\ with meta.json {"source","job_id","calls","verified","owner_skill"}; the nightly curator merges them into the owning skill, promotes them, or deletes them (moved to backups, never hard-deleted).
- curator.py handles _staging per these rules (invalid or missing meta -> rejected and moved to backup; duplicate of an existing skill -> merged as a patch through the same guards).
- Check the hermes-tune config for skill auto-save settings (skills.*, auxiliary.background_review, write_approval) and the Hermes docs/CLI (hermes skills --help, hermes curator --help): if Hermes can route new skills to _staging or require these conditions, set it in the hermes-tune profile config ONLY (back up config.yaml to C:\AI\shared\hermes-tuning\b\backups first, change only those keys, and record the exact diff); if not possible, say so and enforce via the curator.

## Tests (required): tune\tools-b\skill_curator\tests\test_curator.py, plain python, on a %TEMP% copy of the skills
dry run changes nothing (hashes); a good patch applies with score >= before and a backup exists; --force-worse rolls back and hashes match the backup; an oversize patch is rejected by the cap; a staging skill with bad meta is rejected; a 1-call test skill is rejected. Paste the output in result.md.
Then do one REAL --no-llm run and one REAL LLM run against the deployed hermes-tune skills\tuning and report what changed (or why nothing did).

## Verify commands Retard will run (make them work)
- curator.py --dry-run (hashes unchanged)
- curator.py --skills-root <temp copy> --force-worse --no-llm -> ROLLBACK, hashes restored
- test_curator.py -> all pass

## TEST-COPY RULES (hard rules, break one = job fails)
- You run in the TEST profile hermes-tune. Read C:\AI\shared\hermes-tuning\repo-B\tune\BATCH-B-CONTRACT.md first and follow it exactly.
- Write ONLY to: your job folder, C:\AI\shared\hermes-tuning\repo-B (branch tune-B), the test deploy targets in the contract (via deploy-test-B.ps1), C:\AI\shared\hermes-tuning\b\ and %TEMP%.
- NEVER write to: C:\AI\shared\hermes-tuning\repo (Batch A), C:\AI\shared\hermes-tuning\test-dispatcher, C:\hermes\home (except C:\hermes\home\profiles\hermes-tune via the deploy script), C:\AI\device-router, C:\AI\shared\jobs, C:\AI\jobs-local, the profiles default/HARD/hermes-slave, the laptops, any vault folder other than HermesVault\99-TUNE-TEST. Reading live files is fine.
- Never touch batchA-* or batchD-* job folders. Never create a PAUSED file anywhere.
- NEVER kill, stop or restart processes you did not start. Never touch the live gateway, live dispatcher/worker, Hermes's slave, the hermes-tune server or the test dispatcher. Never restart, sleep or shut down the machine. No scheduled tasks, no cron jobs (schedules are only written as proposed-live files).
- Model stays DeepSeek V4.1 Flash 1214 through the normal router (hermes -p hermes-tune). Never Nebius, never another model API, no paid models, no Opus/Claude/Astra or any outside reviewer. No Slack, no portal uploads, no network pushes, no payments.
- Never print, copy or quote secrets (.env, API keys, auth.json, tokens, passwords). Key NAMES are fine, values never.
- PowerShell: scripts in .ps1 files run with powershell -NoProfile -ExecutionPolicy Bypass -File; use ';' not '&&'. No admin/UAC.
- Make a tool call at least every few minutes; write progress.md in your job root after every step.
- Keep it lean: aim for under 150 model calls. When done, stop every process you started.

## SELF-REVIEW (required, Boss's rule)
Do at least 5 loops. Each loop: test the real thing (run the tests/scripts, open the deployed files), give an honest score out of 10, fix the weakest point, commit. Self-approve only with a real score of 9 or higher after at least 5 loops; if you cannot reach 9, say so honestly and list what is missing.
Before finishing: numbers ledger + one fresh full re-read of result.md for contradictions and math.
result.md must contain: what you changed, every commit (hash + message), exact commands Retard can run to verify, open problems, then the loop table, then exactly these two lines at the very end:
Self-score: X/10
Completed N loops
Also write done.json in the job root per the contract (kind: coding).
