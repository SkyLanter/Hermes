title: BATCH A1 round 3 - legacy detection misclassifies jobs intaken by the old running dispatcher (test copy)
difficulty: hard
review: yes
notify: no

# BATCH A1 round 3 (Retard's check of round 2 found 1 problem)
Job tag for commits: [A1]. done.json kind: coding.
Round 2 (87d875e..97f7bbb) fixed the relaunch: 24/24 tests pass, and in my own temp-dir run a legacy job went to needs-retard with its brief unchanged, and a new job missing done.json got the "do not rebuild; only produce the missing proof" fix loop. Good.

## Problem
is_legacy_job() returns True whenever j["contract"] != "hermes-done/1". The test dispatcher process that is running NOW (pid 30844, started 21:31:39) loaded the round-1 code, which never sets the contract marker. Checked in dispatcher-state.json: every job intaken since 21:31 has contract None (batchA-3, batchA-4, batchA-1b, batchB-1, batchB-2 (running), batchD-1, batchD-1b ...). Also gate_since is NOT saved in dispatcher-state.json (keys are only jobs, last_launch), although commit 1ebcaf3 says it is persisted.
So the next time the test dispatcher restarts with the round-2 code, every job intaken between 21:31 and that restart counts as legacy, and review() sends it to needs-retard even when its done.json gate PASSES. A real passing job would never reach ready-for-qa, and a failing one would never get its fix loop.

## Fix required
1. Legacy must be decided by time, not only by the marker: a job is legacy only if it was queued before the gate first went live (gate_since). A missing contract marker alone must NOT make a job legacy.
2. gate_since must be persisted in dispatcher-state.json on the first start of the gate code and reused on later starts. For the test dispatcher set it correctly: the gate first went live at 2026-12-16 21:31:39 PT (the 21:31:39 restart). Do not edit dispatcher-state.json yourself while the dispatcher runs; make the code pick the right value (for example a config key "gate_since" in the test config.json, or a constant), and document it.
3. Legacy jobs whose gate PASSES should go to ready-for-qa like any other job (a passing gate is proof); only legacy jobs whose gate fails go to needs-retard without relaunch.
4. Tests: add (a) job intaken by old code (no contract marker) queued AFTER gate_since, gate passes -> ready-for-qa; (b) same but gate fails -> normal fix loop; (c) job queued BEFORE gate_since, gate fails -> needs-retard, no relaunch; (d) gate_since persisted across two Dispatcher starts. Keep all old tests green. Paste output.
5. Deploy -Part dispatcher. Do NOT start, stop or restart the test dispatcher (other batches use it).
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
