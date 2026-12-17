title: BATCH B4 - trimmed tools per job type + call budgets (test copy)
difficulty: hard
review: yes
notify: no
kind: coding

# BATCH B4 (test copy): E-4 trimmed tools per job type + E-5 call budgets
Job tag for commits: [B4]. B1-B3 are done (skills in tune\skills, GAME-RULES in tune\config-b).

Why (audit): jobs load ~17 plugins and many toolsets/MCP servers (computer control, cron, GitHub, mobile) they never use, and every call pays for their schemas. Jobs re-read long history, finished jobs get woken by late background-process notices, and there is no call budget (today 88-421 calls, 21M+ input tokens for one job).
The hermes CLI supports: -t/--toolsets, -s/--skills, --max-turns N, --run-budget SECONDS, -p <profile>, -z PROMPT, --usage-file. The hermes-tune profile has the budget-guard plugin (C:\hermes\home\profiles\hermes-tune\plugins\budget-guard\budget.yaml) - read it and its __init__.py to see what it can enforce.

## 1. E-4: tune\config-b\job-types.json
Job types: game-design, game-build, game-polish, game-packaging, coding, writing, research, review, default. For each: toolsets (only what that type really uses; e.g. writing has no browser/computer_use/cronjob/mobile_device/delegation), skills to preload (from the B1 pack + system-map + game-self-review where relevant), mcp (which MCP servers it needs, usually none or playwright for games), max_turns, call_budget, run_budget_s, difficulty.
tune\tools-b\jobtypes.py: load_types(); classify(brief_text) -> type (kind: header first, then game:/difficulty headers, then keywords); build_args(type) -> the extra hermes args list (-t ..., -s ..., --max-turns ...). Document anything Hermes cannot trim per run (for example MCP servers that still load with -t): find out by testing, and if MCP cannot be trimmed per run, write the minimal per-type option that works (e.g. --ignore-user-config or a per-type profile overlay) into tune\proposed-live\ with your measurement, without creating new profiles now.

## 2. E-5: call budgets
Budgets per type: easy types 150 calls, hard types 400 (writing/research/review easy; game-build/game-polish/coding hard; adjust only with a written reason). Enforce with --max-turns and, if budget-guard supports it, a per-job budget (find the env var or config it reads; prefer per-run settings over editing budget.yaml; if you must change budget.yaml in hermes-tune, back it up to C:\AI\shared\hermes-tuning\b\backups first and record the diff). At 80% of budget the job must be told to wrap up (checkpoint, done.json, result.md) - implement or document exactly how.
Also add to tune\skills\job-runbook\SKILL.md (B1's skill; keep <= 8,000 bytes, skill_lint clean): start from progress.md checkpoint instead of re-reading history; stop background processes before the final reply; respect the call budget.

## 3. Worker hook (NOT deployed; Batch A owns the running worker)
In tune\test-dispatcher\worker.py add at most 15 lines in one place: where cmd is built, import jobtypes from C:\AI\shared\hermes-tuning\tools-B and append build_args(classify(brief_text)); on any error fall back to the old cmd and log it. One commit. py_compile it. Do not deploy, do not restart anything.

## 4. Measure (real, small, cheap)
Run 4 tiny one-shot sessions on hermes -p hermes-tune -z "Reply with the single word OK." --usage-file <job>\evidence\<name>.json: (a) default (no -t), (b) writing args from build_args, (c) game-build args, (d) coding args. Record first-call input tokens (usage file, or the hermes-tune state.db session row for that run - read only) and the tool count if you can see it. Put a before/after table in result.md and evidence\tool-trim.md. Also one run with --max-turns 3 on a prompt that needs more steps, to prove the cap stops it cleanly.

## Tests: tune\tools-b\tests\test_jobtypes.py (plain python)
classify on 8+ brief samples (headers and keyword fallback, including the real briefs in C:\AI\shared\jobs-tune\*\brief.md read-only); build_args for each type contains only known toolsets (from the hermes-tune config known_builtin_toolsets/known_plugin_toolsets); budgets easy 150 / hard 400; worker hook falls back on a broken job-types.json. Paste output in result.md.

## Verify commands Retard will run (make them work)
- test_jobtypes.py -> all pass
- python -c "import sys; sys.path.insert(0, r'C:\AI\shared\hermes-tuning\tools-B'); import jobtypes; print(jobtypes.build_args(jobtypes.classify(open(r'<a brief>').read())))"
- evidence\tool-trim.md table with real numbers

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
