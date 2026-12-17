title: BATCH A1 - dispatcher gate, score parser, delivery, build limit (test copy)
difficulty: hard
review: yes
notify: no

# BATCH A1 (test copy): done.json gate + score parser + build delivery + max 2 builds
Job tag for commits: [A1]. done.json kind: coding.
Edit C:\AI\shared\hermes-tuning\repo\tune\test-dispatcher\dispatcher.py (and worker.py only if needed). Deploy with deploy-test.ps1 -Part dispatcher. Do NOT edit devices.nuc.max_jobs in config.json (Retard's setting). Do NOT start/stop the test dispatcher; Retard restarts it after checking.

## 1. Score/loop parser that never misses (baseline bug)
Baseline job C:\AI\shared\jobs-tune\20261216-193027-baseline-game-lantern-drift: result.md said complete with "Honest status: 9/10" and a loop table, but the gate found no score and left it in needs-review, so status.json disagreed with result.md.
- Prefer done.json self_score/loops. Else parse result.md: "Self-score: X/10", "Final self-score", "Honest status: X/10", "Score: X/10" near the end, "X/10 self-score", bold/markdown variants, and loop tables (count loop rows, take the last row score). "Completed N loops", "N loops", "Loop N" headings.
- After every review, write self_score, self_loops, gate_pass, gate_missing (and score_source) into status.json so status.json and result.md always agree.
- Test: the baseline result.md must parse to 9.0 and 5 loops.

## 2. done.json gate (contract section "Gate")
Implement the gate exactly as in the contract. Missing/invalid/incomplete done.json never reaches ready-for-qa: it goes back to Hermes with the exact missing list appended to brief.md (fix loop, up to max_loops), then parked. Write gate.json in the shared job folder each time.

## 3. Delivery (contract section "Delivery")
pull_results must copy build\, upload\, qa\, progress.md, done.json plus the existing 4 files from the jobs-local attempt folder to the shared job folder (local copytree; remote scp -r). Skip node_modules/.git, cap 400 MB with a log line. Test on the baseline job: after your test, C:\AI\shared\jobs-tune\20261216-193027-baseline-game-lantern-drift must contain build\ and upload\ (game.zip) copied from jobs-local\20261216-193027-baseline-game-lantern-drift__a1\work (the baseline put them under work\, so support a work\ fallback).

## 4. Max 2 builds and 1 build per game (audit F2-5)
In the dispatcher, a build counter: at most config "max_builds" (default 2) running build jobs (difficulty hard, or brief kind game-build/game-polish/game-packaging) across ALL devices, and at most "max_builds_per_game" (default 1) running per game slug (slug from brief "game:" header or the title). Excess build jobs wait in queued (FIFO must not block non-build jobs behind them). No new per-device job caps. Add both keys to config.json with defaults.
Note: Batch A tuning jobs themselves are difficulty hard; count only briefs whose kind header is a game build kind OR difficulty hard with a game: header, so tuning/coding jobs are not counted as builds. Document the rule.

## Tests (required)
Write tune\test-dispatcher\tests\test_batch_a.py (plain python, run with the same python.exe that start-test-dispatcher.ps1 uses; write that exact command in result.md). It must NOT start the dispatcher loop or touch live paths. Cover: parser on the baseline result.md and 6+ text variants; gate with a PASSING done.json fixture (game-build, all fields, files present) and at least 5 FAILING fixtures (missing done.json, score 8.5, loops 4, console_errors 2, missing upload_zip, result.md score mismatch) each failing with the right missing reason; build counter (3rd build waits, 2nd build of same game waits, non-build job not blocked); delivery copy to a temp dir. Put fixtures under tests\fixtures. py_compile both files. Paste the test output in result.md.
Also create repo tune\tools\gate-check.py (deploy -Part tools -> C:\AI\shared\hermes-tuning\tools\gate-check.py): CLI "gate-check.py <job folder>" that imports/uses the same gate function and prints PASS or FAIL + missing list (exit 0/1), so Retard can check any folder.
## TEST-COPY RULES (hard rules, break one = job fails)
- You run in the TEST profile hermes-tune. Read C:\AI\shared\hermes-tuning\repo\tune\BATCH-A-CONTRACT.md first and follow it.
- Write ONLY to: your job folder, C:\AI\shared\hermes-tuning\repo (branch tune), the test deploy targets listed in the contract (via deploy-test.ps1), C:\AI\shared\jobs-tune\ (test queue) and %TEMP%.
- NEVER write to live files: C:\hermes\home (except C:\hermes\home\profiles\hermes-tune), C:\AI\device-router, C:\AI\shared\jobs, C:\AI\jobs-local, the profiles default/HARD/hermes-slave, the laptops. Reading live files is fine.
- NEVER kill, stop or restart processes you did not start. Never touch the live gateway, live dispatcher, live worker, Hermes's slave or the hermes-tune server. Do not start or stop the test dispatcher (Retard does that). Never restart, sleep or shut down the machine.
- Model stays DeepSeek V4.1 Flash 1214 through the normal router. Never Nebius, never another model API, no Slack, no portal uploads, no GitHub/network pushes, no payments.
- Never print, copy or quote secrets (.env, API keys, auth.json, tokens, passwords). Key NAMES are fine, values never.
- PowerShell: put scripts in .ps1 files and run with powershell -NoProfile -ExecutionPolicy Bypass -File; use ';' not '&&'. No admin/UAC actions.
- Git: C:\hermes\home\tools\git-2.56.1+1-win32-x64\cmd\git.exe in C:\AI\shared\hermes-tuning\repo. Stay on branch tune: never checkout, reset, rebase, stash, amend or push. Another job works in the same repo at the same time, so git add ONLY your own paths (never git add -A or .). If .git\index.lock exists, wait 10 s and retry (up to 2 min). Commit with: git -c user.name="Hermes tune" -c user.email=hermes-tune@local commit -m "<JOB> <clear message>". Every distinct change = its own commit.
- Make a tool call at least every few minutes; write progress.md in your job root after every step.
- When done, stop every process you started (servers, browsers, node).

## SELF-REVIEW (required, Boss's rule)
Do at least 5 loops. Each loop: test the real thing (run the tests/harness, open the real files), give an honest score out of 10, fix the weakest point, commit. Self-approve only with a real score of 9 or higher after at least 5 loops; if you cannot reach 9, say so honestly and list what is missing.
Before finishing: numbers ledger + one fresh full re-read of result.md for contradictions and math.
result.md must contain: what you changed, every commit (hash + message), exact commands Retard can run to verify, open problems, then the loop table, then exactly these two lines at the very end:
Self-score: X/10
Completed N loops
Also write done.json in the job root per the contract (kind given below).
