---
name: playwright-game-qa
description: Use to playtest an HTML5 game headless at 5 viewports with ad stubs and vision.
---

# Playwright game QA

Use the Batch A self-review harness instead of writing a browser driver from scratch:
`C:\AI\shared\hermes-tuning\tools\game-selfreview\README.md` documents every flag and output
field. The tuning skill `game-self-review` (in
`C:\hermes\home\profiles\hermes-tune\skills\tuning\game-self-review\SKILL.md`) wraps it.

## 1. Run the harness

    C:\hermes\home\tools\node-26.12.1-win32-x64\node.exe C:\AI\shared\hermes-tuning\tools\game-selfreview\selfreview.js --build <build folder with index.html> --out <qa folder> [--config selfreview.config.json] [--seconds 20]

- Needs no install: `playwright-core` comes from
  `C:\hermes\home\tools\playwright-mcp\node_modules`, browser channel `msedge` (system Edge,
  temp profile, headless). Overrides: `PLAYWRIGHT_CORE`, `SELFREVIEW_CHANNEL`.
- It serves the build on 127.0.0.1 (random free port) and stops the server itself.
- Exit code 0 only when all harness checks pass. Read `selfreview.json` for the detail.

Also run the kit gate used by game jobs (kept in the repo, not a copy of the harness):

    node C:\hermes\home\jobs\games\kit\qa-headless.js <game folder> 20

It writes `qa\*.png` and `qa\report.json` (per-viewport `ok`, `smallFonts`, error counts,
debug overlay on/off).

## 2. What the harness proves

- 5 viewports: desktop 1280x720, desktop-xl 1920x1080, tablet 1024x768, phone-portrait
  390x844 (touch+mobile), phone-landscape 844x390 (touch+mobile). For game jobs also check
  360x640 directly (the kit gate covers it).
- Per viewport: load, start (Space/Enter/center click/tap or `startHooks`), random real input
  for `--seconds`, at least 4 screenshots (`<vp>-title.png`, `<vp>-mid.png`, `<vp>-mid2.png`,
  `<vp>-end.png`), console errors, page errors, failed requests, pixel-variance and
  frame-diff checks for blank/frozen screens.
- Ad stubs injected via `addInitScript`: CrazyGames SDK v3 (`requestAd`, `gameplayStart/Stop`,
  `init`) and Poki (`commercialBreak`, `rewardedBreak`, `gameplayStart/Stop`, `init`).
  - Working-ad run: an ad break requested at a natural pause (`adPause` config hook, else
    `window.__game.die()` / `pauseToggle()` / Escape), `gameplayStop` before the request, the
    ad finished, `gameplayStart` after, audio muted during the ad (AudioContext, master gain,
    Howler, media elements), frames keep changing afterwards.
  - Failing-ad run: every ad call throws (CrazyGames) or rejects (Poki); requires the call
    was attempted, frames keep changing, no uncaught page error, no stuck ad-active flag.
- Exit 0 requires: `viewports_passed >= 5`, `console_errors == 0`, `ads.break_ok` and
  `ads.fail_ok` true, `vision_checked >= 5`, `vision_fail == 0`.

## 3. Config and hooks

Copy `C:\AI\shared\hermes-tuning\tools\game-selfreview\selfreview.config.example.json` into
the job folder as your config and point `--config` at it. Useful fields: `startHooks`
(how to start the game from the title), `adPause` / `adResume` (how to reach a results screen
and resume), selectors for the one-more-try button.

## 4. Vision check

Screenshots are judged by Hermes's built-in vision tool on the same routed model (DeepSeek
V4.1 Flash 1214), then merged with `C:\AI\shared\hermes-tuning\tools\game-selfreview\vision-merge.js`
into `selfreview.json` (`vision_checked`, `vision_fail`). Look at the saved PNGs yourself with
the vision tool when something is flagged: blank screen, clipped or overlapping text, text
under 12 px, unreadable contrast, off-screen UI, placeholder art, stuck ad overlay.
Score claims vs reality: open the build and confirm each feature the report promises.

## 5. Evidence to deliver

- `qa\` folder: `selfreview.json`, screenshots, `report.json` from the kit gate.
- `evidence\`: no-SDK, working-ad and failing-ad run outputs; debug overlay on/off shots;
  any bot JSON (natural run, god/cheat run, progression asserts).
- Put real command lines and exit codes in `result.md`; never claim a pass you did not see.
- Stop every browser/node process the harness leaves behind (only those you started).
