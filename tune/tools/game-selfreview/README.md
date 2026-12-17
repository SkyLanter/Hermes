# game-selfreview

Headless self-review harness for HTML5 game folders. Hermes runs this on every game before
submitting; the screenshots are then judged by Hermes's built-in vision tool (DeepSeek V4.1 Flash
1214 through the router) and merged with `vision-merge.js`.

## Requirements

- Node: `C:\hermes\home\tools\node-26.12.1-win32-x64\node.exe`
- Playwright: `playwright-core` from `C:\hermes\home\tools\playwright-mcp\node_modules`
  (override with env `PLAYWRIGHT_CORE`). Browser: system Edge channel `msedge` (temp profile,
  headless; override with env `SELFREVIEW_CHANNEL`, falls back to bundled Chromium).
- No `npm install` needed. `node_modules/` is gitignored if you ever add one inside this folder.

## Usage

    node selfreview.js --build <folder with index.html> --out <qa folder> [--config selfreview.config.json] [--seconds 20]

What it does:

- Serves the build itself on `127.0.0.1` (random free port) and stops the server at the end.
- 5 viewports: `desktop` 1280x720, `desktop-xl` 1920x1080, `tablet` 1024x768,
  `phone-portrait` 390x844 (touch+mobile), `phone-landscape` 844x390 (touch+mobile).
- Per viewport: loads the game, starts it (generic Space / Enter / center click / tap + optional
  `startHooks`), plays random inputs for `--seconds`, takes at least 4 screenshots
  (`<vp>-title.png`, `<vp>-mid.png`, `<vp>-mid2.png`, `<vp>-end.png`), records console errors,
  page errors and failed requests (request failed or HTTP >= 400), and measures pixel variance
  / frame-to-frame diff to detect a blank or frozen screen.
- Ads: injects stub CrazyGames SDK v3 (`window.CrazyGames.SDK.ad.requestAd`,
  `game.gameplayStart/Stop`, `init`) and Poki (`window.PokiSDK.commercialBreak/rewardedBreak/
  gameplayStart/Stop`, `init`) via `addInitScript`.
  - Working ads: triggers a natural pause (config `adPause` hook, else `window.__game.die()` /
    `pauseToggle()` / Escape), then the resume action (config `adResume` hook, else
    `window.__game.oneMore()` / visible "one more / retry" button / Enter). Requires: an ad break
    was requested at the pause,    `gameplayStop` came before the request, the ad finished,
    `gameplayStart` came after it, audio was muted both when the ad was requested and while
    the ad ran (AudioContext state, destination-connected master gain, Howler mute/volume,
    media elements), and the game keeps animating afterwards.
  - Failing ads: every ad call throws (CrazyGames) or rejects (Poki). Requires: the call was
    attempted, frames keep changing, no uncaught page error, and no ad-active flag left stuck.
- Writes `<out>/selfreview.json` with `viewports[]`, `viewports_passed`, `console_errors`
  (total of console + page + failed request errors across viewports), `error_breakdown`,
  `ads {break_ok, fail_ok, details}`, `vision[]` (filled by vision-merge), `vision_checked`,
  `vision_fail`. Prints one summary line and exits 0 only when every harness check passes
  (all 5 viewports ok, `console_errors == 0`, `ad_break_ok`, `ad_fail_ok`).

## Config (optional, `selfreview.config.json`)

All keys are optional; defaults in `selfreview.js` (`DEFAULTS`).

    {
      "seconds": 20,
      "ignoreErrors": ["^\\[expected\\]"],
      "startHooks": ["window.__game && window.__game.start && window.__game.start()"],
      "adPause": "(function(){ try { window.__game.die(); return 'die'; } catch(e) { return null; } })()",
      "adResume": "(function(){ window.__game.oneMore(); return 'oneMore'; })()",
      "clockAdvanceMs": 70000,
      "adPauseWaitMs": 500,
      "adResumeWaitMs": 1600,
      "adStartDelayMs": 120,
      "adDurationMs": 1400,
      "frozenDiff": 0.01,
      "blankVariance": 4.0,
      "entry": "index.html"
    }

`clockAdvanceMs` shifts `Date.now()` in the page before the resume action (via injected
`window.__srAdvanceClock`), for games that rate-limit midgame ads on a 60 s session timer such as
Lantern Drift (`PortalAds.canMidgame()` needs 60 s since load, 180 s cooldown).

`adPause` / `adResume` are evaluated JS strings; use them when a game has no `__game.die()` /
`__game.oneMore()` and no visible retry button.

## Helpers

    node vision-merge.js --qa <qa folder> --add <screenshot> --verdict pass|fail --issues "..."
    node vision-merge.js --qa <qa folder> --list
    node done-qa.js --qa <qa folder>

- `vision-merge.js` appends one vision verdict to `selfreview.json` (`vision[]`) and recomputes
  `vision_checked` and `vision_fail`. The screenshot must exist on disk.
- `done-qa.js` prints the contract's done.json `qa` block and exits non-zero when the contract
  gate rules fail: `viewports_passed >= 5`, `console_errors == 0`, `ad_break_ok && ad_fail_ok`,
  `vision_checked >= 5`, `vision_fail == 0`.

## Vision checklist (fixed, per screenshot)

Judge each screenshot with Hermes's built-in vision tool (DeepSeek V4.1 Flash 1214; never call a
model API from a script): blank/black screen, text cut off or overlapping, unreadable text size,
UI off-screen, placeholder art, broken layout at that viewport, ad overlay stuck.
