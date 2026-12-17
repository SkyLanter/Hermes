title: BATCH B2 - system-map skill + vault-first memory (test copy)
difficulty: hard
review: yes
notify: no
kind: coding

# BATCH B2 (test copy): E-1 system-map skill + E-3 vault-first memory
Job tag for commits: [B2]. Batch B1 is finished: use its tune\tools-b\skill_lint.py on your skills.

Why (audit): Hermes has no single true picture of the setup; notes and skills still say Nebius is the default, the laptops have no gateway, and routing is round-robin. Knowledge should live in the Obsidian HermesVault; MEMORY.md and USER.md stay lean with pointers.

## 1. E-1: system-map skill that stays up to date
- tune\tools-b\system_map\gen_system_map.py: reads the REAL configs read-only (no secrets ever, key names only): the profiles' config.yaml model/provider/fallback/auxiliary sections (default, hermes-slave, hermes-tune), the live router (C:\AI\device-router config/router files), the live and test dispatcher config.json, C:\AI\shared\jobs-tune\device-router-status.json, the Tailscale/webapp ports in the profiles. It writes a generated FACTS block between markers <!-- FACTS:BEGIN --> and <!-- FACTS:END --> in tune\skills\system-map\SKILL.md and a full copy to tune\vault-test\06-SYSTEM\SYSTEM-MAP.md (then deploy -Part skills and -Part vault). Running it twice with no config change gives identical output (no timestamps inside the facts block except one "generated" line). --check mode exits 1 if the deployed files are stale.
- The hand-written part of the skill covers: machines (NUC = brain, takes jobs first while RAM < 80%; overflow hard -> Scar, easy -> Acer while RAM < 85%; if one full/offline use the other; all full -> queue), the 3 app agents (Retarded Hermes = NUC, Scar, Acer), Hermes's slave (hermes-slave) runs queue jobs first and Retarded Hermes only directs/chats, the model rule (DeepSeek V4.1 Flash 1214 only; OpenKodo first, then OpenCode Go and GOAT 30/70 until Sun Dec 20 4 PM PT, then 50/50, then queue; never Nebius; vision uses the same 1214), queue paths, pipeline gates (self-check, done.json gate, pass 9 after 5 loops), hard rules. If the generated facts disagree with these rules, the generator prints a DRIFT warning list.
- tune\skills\system-map\quiz.md: 10 questions + expected answers. Prove it: run a FRESH session hermes -p hermes-tune -z "<the 10 questions, answer briefly>" -s system-map --usage-file <job>\evidence\quiz-usage.json, save the answers to evidence\quiz-answers.md, grade them against quiz.md: need 9/10 or better. Do it once only after your final change (and once early if you like).
- tune\proposed-live\system-map-nightly.md: how the generator runs nightly at merge (not scheduled now).

## 2. E-3: vault-first memory (test copy)
- Vault notes in tune\vault-test\Hermes\Memory\: _INDEX.md plus one note each for machines, models-and-providers, rules, pipeline, lessons-index (pointer to GAME-RULES and the archive log), projects. Correct, current facts only (use the system map). Deploy -Part vault (goes to HermesVault\99-TUNE-TEST\Hermes\Memory\).
- tune\profile-memories\MEMORY.md (<= 1,500 chars) and USER.md (<= 900 chars): only the few always-needed rules plus pointer lines to the 99-TUNE-TEST vault notes; keep the same entry separator the current files use (read C:\hermes\home\profiles\hermes-tune\memories\MEMORY.md; fix its broken separator encoding if you find one). Deploy -Part memory (backs up first).
- tune\tools-b\memory_lint.py: checks MEMORY.md/USER.md size caps, every vault path they point to exists, no stale terms (Nebius as an option, round-robin, "laptops have no gateway", uncensored), no secrets; exits 0/1. Tests in tune\tools-b\tests\test_memory_lint.py (pass + 3 fail fixtures).
- tune\proposed-live\vault-cleanup.ps1 with -DryRun as the default and ONLY run in dry run: counts node_modules/build folders inside the live vault, lists stale notes that would get a SUPERSEDED banner pointing at SYSTEM-MAP, the duplicate skills mirror, daily notes over 10 KB. Save the dry-run output to evidence\vault-cleanup-dryrun.txt. It must not change anything in the live vault now.

## Verify commands Retard will run (make them work)
- gen_system_map.py then gen_system_map.py --check -> exit 0; a second run makes no diff (git diff empty)
- skill_lint.py on tune\skills\system-map -> exit 0
- memory_lint.py on the deployed profile memories -> exit 0
- quiz grade >= 9/10 in evidence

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
