---
name: portal-ads-and-upload-kit
description: Use for portal ad adapters and upload kits (CrazyGames v3 / Poki). Packaging.
---

# Portal ads and upload kit

Baseline example kit: `C:\AI\shared\jobs-tune\20261216-193027-baseline-game-lantern-drift\upload`
(and its `evidence\` folder). Rules: `C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md` D/E.

## 1. Ad adapter (`src\ads.js`, one file owns all SDK calls)

Expose `window.PortalAds` with: `init()`, `break()` (midgame), `rewarded(kind)`, `isAdActive()`,
and an `info` object for tests. Mode selection: SDK object present -> use it; else hostname
match (CrazyGames hosts, `*.poki-gdn.com`, the game CDN host); `?ads=local` or `?ads=none`
forces the no-op local mode. Log every call (mode, kind, state).

CrazyGames HTML5 SDK v3 (script in index.html for the CrazyGames zip):
- init: `window.CrazyGames.SDK.init()`; send `game.loadingStart()` as soon as the SDK object
  exists and `game.loadingStop()` when ready; `game.gameplayStart()` / `game.gameplayStop()`
  around active play.
- midgame break: `SDK.ad.requestAd('midgame', { adStarted, adFinished, adError })`.
- rewarded: `SDK.ad.requestAd('rewarded', ...)`; the callbacks tell you whether it completed.

Poki SDK (script in index.html for the Poki zip):
- init `PokiSDK.init()`; `PokiSDK.gameplayStart()` / `gameplayStop()`; midgame
  `PokiSDK.commercialBreak()`; rewarded `PokiSDK.rewardedBreak()`. Both return promises
  (commercial resolves false when no ad was shown). `PokiSDK.gameLoadingFinished()` after load.

## 2. Ad rules (hard)

- Break only at a natural pause: results screen or level clear; never mid-action, never in
  the first ~60 s of play, cooldown ~100-180 s between breaks.
- Attach your pause/mute handlers BEFORE calling SDK init: an ad can fire before init resolves.
- Rewarded is optional and always player-chosen: clear bonus (revive, 2x coins), the plain
  RESUME button sits above any rewarded offer, grant only when the promise resolves true, and
  the offer label matches the grant.
- Mute and pause during any ad: mute master gain/Howler/AudioContext, freeze input and sim,
  and restore on finish. Wrap every SDK call in try/catch with a resume fallback.
- Never freeze or break without an SDK, with adblock, or when the ad call throws/rejects:
  the game keeps animating, no stuck ad-active flag, no uncaught error.
- Never time out an ad after `adStarted`; use a hard cap plus a late-callback lock, and count
  refused requests separately. Do not call SDK functions your adapter did not detect.
- Test all three runs: no SDK, SDK present with a working ad, SDK present where every ad call
  fails (see skill `playwright-game-qa` for the stub injection).

## 3. Upload kit (in `upload\`)

- `game.zip`: one zip per portal, `index.html` at the zip root, relative paths only, that
  portal's SDK script included in index.html, < 10 MB, loads in a few seconds in an iframe.
- Covers: `cover-1920x1080.png`, `cover-800x450.png`, `cover-512x512.png` (no text near
  edges, game art not a screenshot of a menu).
- Gameplay video: `gameplay.mp4` (1280x720 H.264, ~15-30 s, real play, no dead frames) and
  `gameplay.gif` (560x315, ~12 fps, same length). ffmpeg lives in
  `C:\hermes\home\tools\ffmpeg-9.0.1-win32-x64`.
- `store-text.md`: title, short description, long description, controls, tags, category
  (13+ audience, no kids framing, no claims the build does not meet).
- `submission-checklist.md`: per-portal checklist with PASS/FAIL and evidence file names
  (QA report, ad-run screenshots, debug overlay on/off, zip size, cover sizes).
- `evidence\`: the JSON reports and screenshots that prove each checklist line.

## 4. Uploads

Do NOT upload to a real portal unless the brief explicitly says so and Boss has given the OK.
Preparing the kit, store text and checklist is the normal deliverable; real uploads are a
separate decision. Never print or store portal credentials.

## 5. Verify

- Unzip `game.zip` into a temp folder and serve it; confirm index.html opens, SDK script tag
  present for that portal, zero console errors (skill `playwright-game-qa`).
- Record `zip` size and cover dimensions in the checklist from real file stats, not from the
  intended values.

## Curated rules (auto)

- Pre-upload gate: test the built zip's Poki detection on *.poki-gdn.com and confirm adstarted blocks every timeout path; ship one zip per portal, only that portal's SDK script in index.html.
