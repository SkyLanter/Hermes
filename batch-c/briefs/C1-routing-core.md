title: BATCH C1 - routing core: projected RAM, provider health, types/priorities/retries, ROUTE log, peak hold (test copy)
difficulty: hard
review: yes
notify: no

# BATCH C1 (test copy): dispatcher routing core - audit F3-4, F3-6, F3-7, E-6
Job tag for commits: [C1]. Edit repo tune\test-dispatcher\dispatcher.py (+ config.json keys with safe defaults). Deploy with deploy-test.ps1 -Part dispatcher.

Boss's machine roles: the NUC is the brain and takes jobs first while under 80% RAM. Overflow: hard jobs go to the Scar, easy jobs to the Acer, each while under 85%; if one is full or offline use the other; if all are full, queue. (Live config currently lists hard -> scar, acer and easy -> acer, scar WITHOUT the NUC first; the new routing must implement Boss's order. Keep it configurable.)

## F3-4 projected-RAM gate
Before launching on a device, projected = current RAM% + expected RAM% of the job type (config table ram_cost_pct per type, sensible defaults, e.g. build/hard higher than easy). Launch only if projected < device ram_gate_pct (NUC 80, laptops 85). Also keep ~2 GB reserved for gateway + dispatcher: projected must also leave >= reserve_gb (default 2) free. Include jobs already launched on that device in the last settle window whose RAM is not yet visible. If the projection blocks, the job waits in queued with a reason.

## F3-6 provider health and limits
Before each launch read the usage files that already exist (e.g. C:\hermes\home\plugins\cost-footer\usage-openkodo.json and the OpenCode Go / GOAT usage files; find them, read-only). If ALL of OpenKodo, OpenCode Go and GOAT are limited, do not launch: keep the job queued and record hold reason "all providers limited" (never Nebius, never uncensored). If files are missing or stale, do not block (log "provider health unknown"). No provider switching by clock.

## F3-7 job types, priorities, smart retries, route log
- Brief headers type: (design, prototype, build, polish, packaging, writing, research, coding, review, ops) and priority: (high, normal, low; default normal). Type falls back to the existing kind/difficulty logic when absent.
- Queue order: priority first, then FIFO.
- Retries by failure class: infra (worker died, ssh failed, no output because of a crash) -> retry on another eligible device; limit (provider limited / 429) -> wait and retry later, do not count against attempts; quality (gate fail) -> existing fix loop. Document the classes.
- One ROUTE line per routing decision in dispatcher.log, format like: ROUTE <id> type=build prio=normal -> nuc | nuc ram 72% projected 77% < 80 | scar offline | reason=...
  Every START must have a ROUTE line just before it.
- Replay tool repo tune\tools\route-replay.py: reads a recorded list of jobs + device states (JSON) and prints the ROUTE decision for each using the SAME routing function; include a fixture of today's live jobs if you can extract it read-only from C:\AI\device-router\dispatcher-state.json / dispatcher.log (copy, don't modify), else a realistic fixture of 35 jobs. Report the match rate against the rules written in a table in result.md.

## E-6 peak-aware scheduling
Peak = Monday-Friday 01:00-04:00 and 06:00-10:00 UTC = 5-8 PM and 10 PM-2 AM Pacific from Sunday 5 PM through Friday 2 AM (mind the UTC day offset; use zoneinfo America/Los_Angeles if tzdata exists, else a fixed PST rule documented). Weekends off-peak all day. In peak, hold NEW heavy jobs (type design, prototype, build, polish) and start one only if >= 70% of its expected run (config expected_minutes per type) falls in off-peak. Running jobs continue. Brief header urgent: yes bypasses the hold. Providers never change.
Config key peak_hold_enabled, DEFAULT FALSE in the test config (tuning jobs run now, during peak). Tests use a fake clock.

## Tests
tune\test-dispatcher\tests\test_batch_c1.py (same python as test_batch_a.py), no dispatcher loop, no live paths, fake clock and fake device reports. Cover each rule above including: NUC first; NUC over 80 -> hard to Scar, easy to Acer; Scar full -> Acer; all full -> queue; projected RAM blocks; all providers limited holds; priority order; retry classes; ROUTE line format; peak hold on/off, 70% rule, weekend, urgent, non-heavy types never held; tuning jobs (difficulty hard, no game build kind) unaffected. Keep test_batch_a.py green. Paste outputs.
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
