title: BATCH B1 - starter skills pack + game rules card (test copy)
difficulty: hard
review: yes
notify: no
kind: coding

# BATCH B1 (test copy): S-1 starter skills pack + E-2 GAME-RULES card
Job tag for commits: [B1].

Why (audit): no Phaser, audio, Playwright-QA, ads or upload-kit skill exists, so every build relearns them (Crankworks used 376-421 calls and still scored 6). Every game job reads the 58 KB lessons log (~14k tokens) and re-reads it after each compaction (11-16 per build).

## 1. Skill linter first: tune\tools-b\skill_lint.py
CLI: skill_lint.py <skill folder or skills root> [--json]. Checks each SKILL.md: frontmatter with name (= folder) and description; size <= 8,000 bytes (references\*.md <= 8,000 each); every Windows path (C:\...) and every tool/script file it names exists on this NUC (placeholders like <slug> skipped); no forbidden terms (Nebius, uncensored, abliterated, local-qwen, Opus review gate, Claude/Astra as a required step); no secret-looking strings. Exit 0 = clean, 1 = problems (list them). Add tests in tune\tools-b\tests\test_skill_lint.py with at least 1 passing and 4 failing fixtures.

## 2. S-1: six skills in tune\skills\ (Hermes writes them, on DeepSeek, from the real sources)
job-runbook, self-check-before-submit, phaser-arcade-build, portal-ads-and-upload-kit, playwright-game-qa, game-design-doc.
Sources to read (read-only): C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md, C:\AI\shared\hermes-tuning\repo\live\job-templates\ (all files), the baseline job C:\AI\shared\jobs-tune\20261216-193027-baseline-game-lantern-drift and its jobs-local work folder, the Batch A self-review harness and skill (C:\AI\shared\hermes-tuning\tools\game-selfreview, C:\hermes\home\profiles\hermes-tune\skills\tuning\game-self-review\SKILL.md: reference them, do not copy or edit them), and existing profile skills (do not duplicate; point to them).
Content musts:
- job-runbook: job start (read brief, progress.md checkpoint, GAME-RULES card), working folders, progress.md cadence, call budget awareness, done.json + result.md ending, stop background processes, delivery of build\ upload\ qa\ into the job root.
- self-check-before-submit: Boss's rule: numbers ledger, fresh full re-read for contradictions and math, playtest the real game at 5 viewports (ads, failed ads, console, FPS, claims vs reality), fix what you find, real self-score after 5+ loops (target 10, pass 9+), result.md and status.json agree.
- phaser-arcade-build: the project layout, build/run commands and Phaser/audio patterns the past builds actually used, with the top recurring bugs from the lessons log and their fixes.
- portal-ads-and-upload-kit: CrazyGames SDK v3 / Poki adapter, ad breaks only at natural pauses, rewarded ads optional, audio muted during ads, game safe if ads fail or SDK missing; upload kit = game.zip, covers, gameplay video, descriptions, submission checklist; real portal uploads need Boss's OK.
- playwright-game-qa: how to run real playtests (5 viewports, ad stubs, console capture, screenshots + DeepSeek vision check), pointing to the Batch A harness for the run command.
- game-design-doc: design doc template with a numbers ledger and a ~5,000-word cap.
Each skill: SKILL.md <= 8,000 bytes, skill_lint clean. Deploy with -Part skills. Then prove Hermes can load them: run hermes -p hermes-tune skills list (or equivalent) and show the 6 names.

## 3. E-2: GAME-RULES card
tune\config-b\GAME-RULES.md, at most 12,000 characters (~3k tokens), distilled from the 58 KB GAME-QUALITY-LESSONS.md. Short numbered rules grouped by area; each rule ends with the lesson ids/headings it came from. Write tune\tools-b\rules_coverage.py that lists the recurring issues in the lessons log (headings / repeated keywords) and shows which rule covers each; target: every issue that appears 2+ times is covered (print the coverage % and any gaps). Deploy with -Part config and mirror a copy to tune\vault-test\04-RESOURCES\GAME-RULES.md (-Part vault). The full log stays as the archive (do not edit it).
Write tune\proposed-live\game-rules-switch.md: the exact one-line changes to the worker PROMPT and brief templates so jobs read GAME-RULES.md at start and after compaction instead of the 58 KB log (not applied now).

## Verify commands Retard will run (make them work)
- python skill_lint.py C:\hermes\home\profiles\hermes-tune\skills\tuning -> exit 0 for all 6 new skills
- python -m pytest or plain python run of tune\tools-b\tests\test_skill_lint.py -> all pass
- python rules_coverage.py -> coverage % and gaps
- char count of GAME-RULES.md <= 12,000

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
