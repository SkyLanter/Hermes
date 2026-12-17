title: BATCH A1 round 2 - gate must not relaunch legacy jobs (test copy)
difficulty: hard
review: yes
notify: no

# BATCH A1 round 2 (Retard's check found 1 problem)
Job tag for commits: [A1]. done.json kind: coding. Your round-1 work (commits 116f5c7..29d4bba) passed Retard's checks: 21/21 tests, gate-check PASS/FAIL cases, baseline parse 9.0/5, delivery. One problem:

## Problem (seen live at 21:31 when Retard restarted the test dispatcher with your code)
The old baseline job 20261216-193027-baseline-game-lantern-drift was sitting in needs-review from BEFORE the gate existed (no done.json, its brief never asked for one). On restart the new review() gated it, logged "GATE FAIL ... done.json missing", appended a fix loop to its brief and relaunched it as a full ~70-minute game build (attempt __a2). Retard had to cancel it by hand. On the live system this would relaunch every old needs-review job after deploy and burn hours of calls.

## Fix required
1. Jobs queued before the gate existed must never be auto-relaunched by the gate. Decide "legacy" safely, e.g. a job record without a gate/contract marker set at intake (new jobs get "contract": "hermes-done/1" at intake), or queued_at earlier than the gate's first start (store gate_since in dispatcher-state.json). For a legacy job in needs-review: run the gate for information only, write gate.json, set status "needs-retard" with gate_missing and the parsed self_score/self_loops in status.json, log one line, and do NOT append to brief.md or requeue.
2. Even for new jobs: if done.json is missing entirely AND result.md parses to a passing score with enough loops, the fix loop should ask only for the missing proof files (done.json etc.), and the appended brief text must say "do not rebuild; only produce the missing proof" so the relaunch is short.
3. Tests: add cases for (a) legacy needs-review job -> needs-retard, no requeue, brief unchanged; (b) new job missing done.json with passing result.md -> fix loop with "only produce the missing proof" text; keep all old tests green. Paste output.
4. Deploy -Part dispatcher. Do NOT restart the test dispatcher (it now also runs other batches' jobs; Retard restarts only the dispatcher process when safe).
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
