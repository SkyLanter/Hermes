title: BATCH C2 - laptop overflow and laptop runners: read-only diagnosis + merge-time scripts (test copy)
difficulty: hard
review: yes
notify: no

# BATCH C2 (test copy): audit F3-1 laptop overflow + F3-2 laptop runners stay alive
Job tag for commits: [C2]. done.json kind: coding.

## Diagnose (read-only)
- NUC -> Scar and NUC -> Acer SSH: run 10 read-only commands each (hostname, echo OK, Get-Date, etc.) and count successes; record the Acer "exec request failed" status if it still happens.
- Laptop workers: are worker.py processes running on Scar and Acer (read-only process list by command line), when did their heartbeats/reports last update, and how were they started at 6:38 PM (scheduled task? ssh-started process?). Find the heartbeat/report files the live dispatcher reads for scar/acer (read C:\AI\device-router\dispatcher.py to see where reports come from).
- Does the live dispatcher restart a dead laptop worker over SSH? Quote the code lines.

## Build (test copy + merge-time scripts only)
1. Overflow routing lives in the dispatcher; Batch C1 is adding routing rules. Do NOT edit dispatcher.py. Instead write repo tune\tools\overflow-sim.py that imports the test dispatcher's routing function and simulates: NUC 83% + hard job -> Scar; NUC 83% + easy job -> Acer; Scar offline -> Acer; both laptops offline -> queue. If C1's routing is not there yet, simulate against the current pick() and record what it does.
2. Merge-time scripts in repo tune\proposed-live\laptop-runners\ (NOT run): install-laptop-runner-task.ps1 for Scar/Acer that registers a user-level scheduled task (at logon + repeat every 5 min, restart on failure, IgnoreNew) running the laptop worker.py detached so it survives the SSH session closing; uninstall/rollback script; README with exact steps, backup and rollback. Syntax-check them with [scriptblock]::Create on the NUC only.
3. Merge-time script for the dispatcher to restart a dead laptop worker over SSH (schtasks /run), as a patch file against live C:\AI\device-router\dispatcher.py (generate the patch from a COPY in your job folder; do not modify live). 
4. A read-only check script check-laptop-runners.ps1 that reports worker process, heartbeat age and task state on both laptops over SSH (read-only commands only). Run it and paste output.
Reboot survival cannot be tested tonight (no reboots allowed): write the exact post-reboot check steps for merge time.
## TEST-COPY RULES (hard rules, break one = job fails)
- You run in the TEST profile hermes-tune. Read C:\AI\shared\hermes-tuning\repo\tune\BATCH-A-CONTRACT.md first (done.json schema, gate, result.md ending) and follow it.
- Source of truth = repo C:\AI\shared\hermes-tuning\repo, branch tune, folder tune\. Deploy to TEST locations only with: powershell -NoProfile -ExecutionPolicy Bypass -File C:\AI\shared\hermes-tuning\repo\tools\deploy-test.ps1 -Part <dispatcher|skills|templates|tools|all>
- Write ONLY to: your job folder, the repo (branch tune), the test deploy targets, C:\AI\shared\jobs-tune\ and %TEMP%.
- NEVER write to live files: C:\hermes\home (except profiles\hermes-tune), C:\AI\device-router, C:\AI\shared\jobs, the profiles default/HARD/hermes-slave, the laptops. Reading live files is fine. Laptop changes are written as merge-time scripts under repo tune\proposed-live\ and are NOT run.
- Laptops: read-only SSH only (ssh -o BatchMode=yes -o ConnectTimeout=10 scar|acer ...). Never start, stop, install or change anything on the Scar or Acer, never start a laptop worker, never reboot.
- NEVER kill, stop or restart processes you did not start. Never touch the live gateway (16116), live dispatcher (12616), live worker (8876), Hermes's slave (16552) or the hermes-tune server. Do not start, stop or restart the TEST dispatcher or test worker: other batches (B, D) use them and Retard restarts only the dispatcher process between reviews.
- Other batches commit on branches tune-B and tune-D in other worktrees; you commit only on tune.
- Model stays DeepSeek V4.1 Flash 1214 through the normal router. Never Nebius, never another model API, no Slack, no portal uploads, no GitHub pushes, no payments.
- Never print, copy or quote secrets (.env, API keys, auth.json, tokens, passwords). Key NAMES only.
- PowerShell: .ps1 files run with powershell -NoProfile -ExecutionPolicy Bypass -File; use ';' not '&&'. No admin/UAC.
- Git: C:\hermes\home\tools\git-2.56.1+1-win32-x64\cmd\git.exe in the repo. Stay on tune: never checkout, reset, rebase, stash, amend or push. git add ONLY your own paths. If .git\index.lock exists wait 10 s and retry. Commit with git -c user.name="Hermes tune" -c user.email=hermes-tune@local commit -m "<JOB> <clear message>". Every distinct change = its own commit.
- BACKWARD COMPATIBLE: the test dispatcher keeps running jobs from batches B and D. Any dispatcher/worker change must keep every existing behaviour and config default working (Batch A gate, legacy rule, delivery, build limit, max_jobs 2). New features must be switchable by config and must not hold, reroute or fail the running tuning jobs (batchB-*, batchD-*, batchC-* briefs are difficulty hard but are NOT game builds and NOT heavy jobs). Before deploying, run tune\test-dispatcher\tests\test_batch_a.py and your own tests; deploy only when all pass.
- Make a tool call at least every few minutes; write progress.md in your job root after every step. Stop every process you started.

## SELF-REVIEW (required, Boss's rule)
At least 5 loops. Each loop: run the real tests, open the real files, honest score /10, fix the weakest point, commit. Self-approve only at 9+ after 5+ loops; otherwise say honestly what is missing.
Before finishing: numbers ledger + one fresh full re-read of result.md.
result.md: what changed, every commit (hash + message), exact commands Retard can run to verify, open problems, the loop table, then exactly these two lines at the very end:
Self-score: X/10
Completed N loops
Write done.json in the job root per the contract (kind: coding).
