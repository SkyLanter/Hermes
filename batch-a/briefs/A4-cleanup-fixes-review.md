title: BATCH A4 - read-only review of Retard's 8 cleanup fixes (test copy)
difficulty: hard
review: yes
notify: no

# BATCH A4 (test copy): review the 8 cleanup fixes Retard made on Dec 16 (READ-ONLY)
Job tag for commits: [A4]. done.json kind: review (list your output files in done.json "files").
This is a READ-ONLY check of LIVE systems. You change NOTHING live. Pre-change backups: C:\AI\shared\hermes-tuning\backups\20261216-fixall (nuc\, scar\, acer\, reg-*.reg, task-*.xml).
Do NOT open or print any .env or auth file content. For .env files list only key NAMES (e.g. with a script that prints the text before '=' of each line). Mask anything that looks like a token in your evidence.
Laptops: read-only SSH from the NUC is allowed (ssh -o BatchMode=yes -o ConnectTimeout=10, host names from C:\AI\device-router\config.json devices.*.ssh). Only read commands: Get-Content of config/yaml/json files (not .env), Test-Path, Get-ScheduledTask/Get-ScheduledTaskInfo, reg query, Get-ItemProperty, Get-Process (names only). Never write, restart, kill or reboot anything. If SSH fails, mark the item "COULD NOT VERIFY (ssh: <error>)" and move on; do not try other ways in.

## The 8 fixes to check (compare current live state vs backup; confirm the fix is in place AND did not break anything)
1. Acer reboot block: Windows Update must not reboot the Acer tonight (WU pause / NoAutoReboot policy / AU options; disabled Acer update tasks AcerUpdIA, AcerUpdSmall, AcerWin11Upgrade4am, AcerWuScan, AcerWuSmall). Compare with reg-*.reg and task-*.xml backups.
2. Hwiki on all 7 agents plus HARD profiles: hwiki.json present and config.yaml memory provider = hwiki (not claude-mem) for NUC default, NUC HARD, NUC hermes-slave, Scar default, Scar HARD, Acer default, Acer HARD. Note whether a real session shows no "hwiki unavailable" warning (check recent logs).
3. Hermes's slave autostart after a NUC restart: the startup entry/task and the script it runs (correct profile hermes-slave, port 9121, no duplicate start if already running). Do not test by restarting.
4. Footer usage task: the scheduled task that refreshes the cost footer usage (OpenKodo 5h/Week/Month windows) on each machine: exists, interval, last run result, output file fresh (cost-footer usage-openkodo.json).
5. Skill Curator every 24 h, enabled, not paused: curator settings in config.yaml and .curator_state on each profile.
6. Router fallback removed: router.yaml (default, HARD, hermes-slave) on all 3 machines has no uncensored model/fallback, fallback_on_empty false, no Nebius; provider order OpenKodo -> OpenCode Go -> GOAT.
7. Opus out of the dispatcher: live C:\AI\device-router\config.json review mode hermes-self, pass_score 9, min_loops 5, and dispatcher.py makes no Claude/Opus/box reviewer call.
8. Slave keys: hermes-slave .env has the key NAMES it needs (compare names only vs default profile .env names: provider keys for OpenKodo, OpenCode Go, GOAT/CommandCode, plus any env variable its config.yaml references); list missing names only.

## Output (in the repo, branch tune)
- tune\reviews\cleanup-fixes-review.md: one section per fix: verdict PASS / PARTIAL / FAIL / COULD NOT VERIFY, evidence (exact command + short masked output), risks, and a suggested change if not PASS.
- For each suggested change: tune\proposed-live\<nn>-<name>.md (what, why, exact steps) and, where it is a file edit, a ready script or patch in the same folder that would apply it AT MERGE TIME. Do NOT run them. Where the change also applies to the test profile hermes-tune (C:\hermes\home\profiles\hermes-tune), apply it there and commit separately (never enable Slack, cron or curator on the test profile).
- Commit the review and each proposal as its own commit.
Self-review loops for this job = verification passes: each loop re-checks every verdict against the real files and fixes wrong or weak evidence.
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
