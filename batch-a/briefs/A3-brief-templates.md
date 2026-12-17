title: BATCH A3 - 8 short brief templates per job type (test copy)
difficulty: hard
review: yes
notify: no

# BATCH A3 (test copy): one short brief template per job type (audit F2-4, plus F2-2 self-check in every template)
Job tag for commits: [A3]. done.json kind: writing (put every template path in done.json "files").

Write 8 templates in repo tune\templates\ (deploy -Part templates -> C:\AI\shared\hermes-tuning\templates\):
game-design.md, game-build.md, game-polish.md, game-packaging.md, writing.md, research.md, coding.md, review.md
plus README.md (index: which template for which job, how to fill it, 1 line each).

Each template: at most ~70 lines, plain and short, with these sections in this order:
1. Header lines the dispatcher reads: title, difficulty, review, notify, kind (one of the 8 kinds in the contract), game (game kinds only).
2. Goal (1-3 lines, placeholder).
3. Inputs (paths; placeholders).
4. Required skills (real Hermes skill names that exist in C:\hermes\home\profiles\hermes-tune\skills, e.g. game-self-review for game kinds; check every name exists, do not invent).
5. Acceptance tests (concrete, checkable; game kinds use the game-self-review harness at C:\AI\shared\hermes-tuning\tools\game-selfreview with its exact command, 5 viewports, ad break + failed ad, 0 console errors, vision on 5+ screenshots by DeepSeek 1214).
6. Self-check (Boss's rule): numbers ledger + one fresh full re-read for contradictions and math; game kinds also the real playtest; at least 5 loops; real self-score; fix what you find yourself.
7. done.json: exact fields required for this kind, per C:\AI\shared\hermes-tuning\repo\tune\BATCH-A-CONTRACT.md (game-build and game-packaging include upload_zip; game kinds include build_dir and qa).
8. Output locations (job root: result.md, done.json, progress.md, build\, upload\, qa\ as relevant) and the required result.md ending (loop table, then "Self-score: X/10" and "Completed N loops").
9. Stop conditions (when to stop and report blocked instead of guessing: missing input, needs Boss login/payment/upload, provider limits; never Nebius, no portal uploads, no Slack unless the brief says so, no secrets).
Game kinds must also include Boss's portal-ads block: CrazyGames SDK v3 / Poki adapter, breaks only at natural pauses, rewarded ads optional, audio muted during ads, safe if ads fail; and game-build/game-packaging the upload kit (game.zip, covers, gameplay video, descriptions, submission checklist).

Also write repo tune\tools\template-lint.py (deploy -Part tools): checks every template has the header lines and the 9 sections, a valid kind, that every referenced path and skill name exists, and length limit; exit 0/1 with a list of problems. Run it and paste output. Also prove it fails on a broken copy (in %TEMP%).
Fill one template for real as an example (game-build for a tiny dummy game called "test-dummy", saved as tune\templates\examples\game-build-example.md) and show the dispatcher's parse_headers() from C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher.py reads its headers correctly (import it in python without starting the loop).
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
