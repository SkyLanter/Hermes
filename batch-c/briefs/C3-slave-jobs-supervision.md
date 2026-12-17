title: BATCH C3 - queue jobs in Hermes's slave + dispatcher supervision and heartbeat (test copy)
difficulty: hard
review: yes
notify: no

# BATCH C3 (test copy): audit F3-3 queue jobs run in Hermes's slave + F3-5 dispatcher alive and unblocked
Job tag for commits: [C3]. done.json kind: coding.

## F3-3 Queue jobs run in Hermes's slave (profile hermes-slave), never in Retarded Hermes (default profile)
Facts: live C:\AI\device-router\worker.py line ~610 runs hard jobs with "-p hard" and easy jobs with no -p (= default profile = Retarded Hermes). Boss decided (Dec 16 4:57 PM) queue jobs run in Hermes's slave (hermes-slave) first.
- READ-ONLY on live: show which profile live jobs ran in (worker.py command construction; count sessions by profile in state.db files read-only with sqlite URI mode=ro, only session counts/cwd/time, no contents) and whether jobs write Retarded Hermes's MEMORY.md/USER.md (compare file mtimes vs job times).
- Test copy: the test worker must KEEP running every job in hermes-tune. Add a config option job_profile (test worker.json/config: "hermes-tune") so the profile is chosen by config, and make the code refuse an empty profile (never fall back to the default profile). Prove with a dry-run mode (e.g. worker.py --print-cmd <brief>) that shows the exact hermes command for the test config (hermes-tune) and for a proposed live config (hermes-slave), without launching anything.
- Write the live change as a patch in repo tune\proposed-live\slave-jobs\ (against a COPY of live worker.py in your job folder), plus README with backup/rollback. Not applied.
- Do not start hermes-slave jobs and do not touch the slave process.

## F3-5 Keep the dispatcher alive and unblocked
In repo tune\test-dispatcher\dispatcher.py (and worker.py if needed):
- Startup log line with pid and sha256 (first 12 hex) of dispatcher.py and config.json.
- Heartbeat file updated every tick (heartbeat.json exists; make sure it has tick duration and last tick time) and a cheap stale-heartbeat check script tune\tools\dispatcher-health.py that exits 1 if heartbeat older than 60 s.
- Slow calls (Slack send, SSH/scp, remote reports) must not block the loop: timeouts <= 15 s and/or run in a background thread with a result picked up next tick. Slack is disabled on the test copy; prove with a fake slow call.
- worker report must be cheap: check whether the test worker's report scans big state.db files every tick (live issue: 1.5 GB DB scan). Measure report time before/after and make it cheap (cache, incremental, or skip DB scans not needed).
- Supervisor script tune\tools\supervise-test-dispatcher.ps1: checks the TEST dispatcher heartbeat and restarts ONLY the test dispatcher process (command line match hermes-tuning\test-dispatcher\dispatcher.py) if stale > 90 s; -DryRun switch prints what it would do. Do NOT install a scheduled task and do NOT run it in non-dry mode; Retard handles restarts. Show -DryRun output.
- Tick time measurement: log tick duration; report p95 over a sample.
Tests: tune\test-dispatcher\tests\test_batch_c3.py; keep test_batch_a.py and test_batch_c1.py green. Backward compatible with running B/D jobs.
Coordinate: Batch C1 edits dispatcher.py. Before editing, git pull is not needed (same repo), but re-read dispatcher.py right before each edit and never overwrite C1 commits; if C1 is still running, work on F3-3 first.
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
