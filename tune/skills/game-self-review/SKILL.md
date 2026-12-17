---
name: game-self-review
description: Playtest a game headless and vision-QA before submit.
version: 1.0.0
author: Hermes tune
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [game, qa, self-review, playwright, vision, ads, done.json]
    category: devops
---

# Game self-review (play the real build before submitting)

Run this on every game build before writing `done.json` / finishing a game job
(game-build, game-polish, game-packaging). One bad viewport, one console error, a broken ad
call or one failed vision screenshot means the job fails the contract gate.

## Paths

- Harness folder: `C:\AI\shared\hermes-tuning\tools\game-selfreview\` (repo: `tune\tools\game-selfreview\`, test deploy `-Part tools`)
- Node: `C:\hermes\home\tools\node-26.12.1-win32-x64\node.exe` (run native paths with `C:/...` forward slashes or the command fails with MODULE_NOT_FOUND)
- Playwright: `playwright-core` from `C:\hermes\home\tools\playwright-mcp\node_modules`, browser channel `msedge`, headless, temp profile. Never `npm install` into live folders.
- Screenshots land in the `--out` folder next to `selfreview.json`.

## Steps

### 1. Run the harness

    NODE=/c/hermes/home/tools/node-26.12.1-win32-x64/node.exe
    "$NODE" C:/AI/shared/hermes-tuning/tools/game-selfreview/selfreview.js \
      --build <build folder with index.html> --out qa --config selfreview.config.json --seconds 20

Relative Windows paths work from the job root; pass `C:/...` for the script itself.
The harness serves the build on 127.0.0.1 (random free port), plays it with random inputs on
5 viewports (desktop 1280x720, desktop-xl 1920x1080, tablet 1024x768, phone-portrait 390x844,
phone-landscape 844x390), captures console/page/request errors, saves 4 screenshots per viewport
(`<vp>-title.png`, `<vp>-mid.png`, `<vp>-mid2.png`, `<vp>-end.png`), detects blank/frozen screens
by pixel variance, and tests ads with stub CrazyGames SDK v3 + Poki SDKs (working ads at a natural
pause + failing ads that throw/reject). It prints one line:

    SELFREVIEW PASS viewports=5/5 console_errors=0 ad_break=ok ad_fail=ok -> qa\selfreview.json

Exit 0 only when all viewports pass, `console_errors == 0`, `ad_break_ok` and `ad_fail_ok` are true.

Config (`selfreview.config.json`, optional, auto-loaded from cwd or `--config`):

- `clockAdvanceMs`: shifts `Date.now()` in the page before the resume action. Use ~`70000` for
  games that rate-limit midgame ads on a session timer (Lantern Drift: `PortalAds.canMidgame()`
  needs 60 s since load). Without it no ad is requested and `ad_break_ok` is false.
- `startHooks` / `adPause` / `adResume`: JS strings when generic hooks (Space, Enter, center
  click/tap, `window.__game.start()/die()/oneMore()`, visible retry button) do not start the game
  or reach the pause/ad. Defaults cover `window.__game` games like Lantern Drift.
- `ignoreErrors`: regex list for known-benign console/request noise (keep it empty if possible).

### 2. Judge screenshots with your built-in vision tool

Use your own vision tool (`vision_analyze` -> router -> DeepSeek V4.1 Flash 1214 only). NEVER call
a model API from a script and never use another model. Judge at least 5 screenshots, at least one
per viewport (judge title + mid + end when you can).

Fixed checklist per screenshot:

1. blank or black screen
2. text cut off or overlapping
3. unreadable text size
4. UI off-screen
5. placeholder art
6. broken layout at that viewport
7. ad overlay stuck

Ask the vision tool that exact checklist and record `pass` (none found) or `fail` with the issues.

### 3. Merge each verdict

    "$NODE" C:/AI/shared/hermes-tuning/tools/game-selfreview/vision-merge.js \
      --qa qa --add desktop-title.png --verdict pass --issues ""
    "$NODE" C:/AI/shared/hermes-tuning/tools/game-selfreview/vision-merge.js \
      --qa qa --add phone-portrait-mid.png --verdict fail --issues "HUD text clipped at right edge"

`--add` must be a real file inside the qa folder (or a full path); `--verdict` is `pass` or `fail`.
It appends to `selfreview.json` `vision[]` and recomputes `vision_checked` / `vision_fail`.
List what is merged with `--list`.

### 4. Fix and re-run

Any harness failure (viewport not ok, console/page/request error, frozen, blank, ad_break_ok or
ad_fail_ok false) or any vision `fail` -> fix the game -> re-run step 1 (this resets `vision[]`)
-> judge and merge again in step 2/3. Repeat until the summary line says PASS and every judged
screenshot is `pass`.

Common fixes:

- ad not requested at pause: game must call `gameplayStop()`, mute audio, request the ad, then
  call `gameplayStart()` after the ad finishes/errors; add `clockAdvanceMs` if it has a session
  timer; call the pause/resume hooks the game actually uses.
- audio not muted during ad: set master gain / Howler mute / suspend the AudioContext while the
  ad is active and restore after.
- ad call throws or rejects: wrap every SDK call in try/catch and always call the resume callback
  (with a watchdog timeout) so the game never freezes.
- frozen/blank: check the canvas renders after start, no uncaught exception stops the loop.

### 5. Fill the done.json qa block

From the job root:

    "$NODE" C:/AI/shared/hermes-tuning/tools/game-selfreview/done-qa.js --qa qa

Prints the contract `"qa"` block and exits 0 only when the gate rules pass:

    {
      "selfreview_json": "qa/selfreview.json",
      "viewports_passed": 5,
      "console_errors": 0,
      "ad_break_ok": true,
      "ad_fail_ok": true,
      "vision_checked": 5,
      "vision_fail": 0
    }

Paste it into `done.json` under `"qa"`.

## Pass rules (tune/BATCH-A-CONTRACT.md gate)

done.json passes only when ALL hold:

- schema `hermes-done/1`, `status: "complete"`, `self_score >= 9`, `loops >= 5`, `ledger_ok: true`,
  `processes_stopped: true`, result.md's `Self-score:` line equals done.json `self_score`.
- `qa.selfreview_json` exists (relative to job root); `viewports_passed >= 5`;
  `console_errors == 0`; `ad_break_ok` and `ad_fail_ok` true; `vision_checked >= 5`;
  `vision_fail == 0`.
- `build_dir` exists with `index.html`; `upload_zip` exists for game-build and game-packaging.
- No leftover node/chrome/msedge processes from the harness (it closes its browser and server;
  check with `tasklist` if in doubt and stop any matching process you started).

## Notes

- `console_errors` in `selfreview.json` is the total of console errors + page errors + failed
  requests (HTTP >= 400 or network failure) across all viewports; `error_breakdown` splits them.
- Vision judging is not part of the harness exit code (the harness runs before vision); the gate
  checks `vision_checked >= 5` and `vision_fail == 0` in the merged JSON.
- The harness needs no network and never modifies the build folder.
