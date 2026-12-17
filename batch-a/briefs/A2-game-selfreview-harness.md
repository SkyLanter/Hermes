title: BATCH A2 - real-game self-review harness + skill (test copy)
difficulty: hard
review: yes
notify: no

# BATCH A2 (test copy): Hermes self-review by actually playing the game (audit F2-1, F2-3)
Job tag for commits: [A2]. done.json kind: coding.
Build a reusable harness Hermes runs on every game before submitting.

## Harness: repo tune\tools\game-selfreview\ (deploy -Part tools -> C:\AI\shared\hermes-tuning\tools\game-selfreview\)
- Node: C:\hermes\home\tools\node-26.12.1-win32-x64\node.exe; Playwright: require playwright-core from C:\hermes\home\tools\playwright-mcp\node_modules (do not npm install into live folders; if you need packages install them inside the repo folder and gitignore node_modules). Use your own temp browser profile, headless.
- CLI: node selfreview.js --build <folder with index.html> --out <qa folder> [--config selfreview.config.json] [--seconds 20]
- Serve the build on 127.0.0.1 (random free port, own tiny static server), stop it at the end.
- 5 viewports: desktop 1280x720, desktop-xl 1920x1080, tablet 1024x768, phone portrait 390x844, phone landscape 844x390 (touch + mobile for phones).
- Per viewport: load, capture console errors, page errors, failed requests; start the game (generic: click center, Space, Enter, tap; plus optional config hooks); play with random inputs for --seconds; screenshots at title, mid-play and end/pause (at least 3 per viewport). Detect frozen/blank canvas (pixel variance) and record it.
- Ads: inject stub ad SDKs with addInitScript, shaped like CrazyGames SDK v3 (window.CrazyGames.SDK.ad.requestAd, game.gameplayStart/Stop, init) and Poki (PokiSDK.commercialBreak/rewardedBreak/gameplayStart/Stop, init). Run A) working ads: trigger a natural pause (config hook, or common hooks like game over), record that an ad break was requested at a pause, that gameplayStop came before it and gameplayStart after, and that audio was muted during the ad (check AudioContext state / Howler mute / master volume / media elements); B) failing ads: every ad call rejects or throws -> the game must keep running (frames still change, no uncaught errors, can continue). Record ad_break_ok and ad_fail_ok with details.
- Write <out>\selfreview.json: viewports[] {name,w,h,ok,console_errors,page_errors,failed_requests,frozen,screenshots[]}, viewports_passed, console_errors (total), ads{break_ok,fail_ok,details}, vision[] (empty, filled by the skill), and print a one-line summary. Exit 0 only if all checks pass.
- Helpers: node vision-merge.js --qa <qa folder> --add <screenshot> --verdict pass|fail --issues "..." to append vision results and recompute vision_checked / vision_fail; node done-qa.js --qa <qa folder> printing the contract's done.json "qa" block.

## Vision judging (DeepSeek 1214 only)
Screenshots are judged by YOUR built-in vision tool (it goes through the router to DeepSeek V4.1 Flash 1214). Never call a model API directly from a script, never another model. Fixed checklist per screenshot: blank/black screen, text cut off or overlapping, unreadable text size, UI off-screen, placeholder art, broken layout at that viewport, ad overlay stuck.

## Skill: repo tune\skills\game-self-review\SKILL.md (deploy -Part skills)
Hermes skill format (frontmatter name, description, version, metadata.hermes.tags, category). Steps: run harness -> judge at least 5 screenshots (one per viewport) with vision -> vision-merge -> fix -> re-run -> fill done.json qa block. Include exact commands and the pass rules from the contract.

## Prove it (required, paste outputs in result.md)
1. Run on the baseline game: copy C:\AI\shared\jobs-tune\jobs-local\20261216-193027-baseline-game-lantern-drift__a1\work\build\lantern-drift to your work folder (copy, do not edit the original) and run the full flow including real vision on 5 screenshots.
2. Run on a deliberately broken copy (inject a thrown error after 3 s and make the game crash when an ad fails) and show the harness FAILS with the right reasons (exit 1).
3. Show no node/chrome processes from you remain afterwards.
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
