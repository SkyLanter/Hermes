# Portal packaging of a finished Bayline game (CrazyGames + Poki upload kit)

Use when a job turns a polished build (games/out/<slug>, after its last polish pass) into a
portal-ready build plus upload kit. Not a polish job: gameplay stays frozen except for ad
wiring and defects found by the packaging tests.

## Order of work

1. Read brief.md, GAME-QUALITY-LESSONS.md, portal-playbook.md and the previous packaging job
   (its ads.js, tests, upload docs) — the flicker-shift packaging kit is the reference shape.
2. Post START to the game's EXISTING Slack thread (find the ts from the game's earlier job
   thread in #retard-hermes); token from C:\hermes\home\.env, never printed. Update every
   <= 10 min. RESULT at the end.
3. Step 0 regression guard: copy the untouched build to qa/regress-src and run the bot at
   1280x720 and 360x640 (plus kit qa-headless if it finishes) BEFORE editing. Compare with
   the previous pass's numbers; fix any regression first.
4. Copy the build to build/<slug>/ (only the playable files), then add the ads adapter.
5. Freeze build, rebuild zips, run ALL suites on the final files, capture covers + video.
6. Copy build/, upload/, qa/, result.md to BOTH C:\AI\shared\jobs\<this job>\ and the local
   jobs-local job root in the same pass that creates them; verify with diff -rq and listings.

## Ads adapter contract (one file: ads.js, loaded between core.js and meta.js)

- It owns every portal SDK call. Delete any old inline SDK block from core.js game.js —
  duplicate window.gameplayStart/Stop definitions silently fight each other.
- Portal detection order: ?ads=crazygames|poki|local override -> SDK object already on the
  page (window.CrazyGames.SDK / window.PokiSDK, true when the portal zip carries the <script>
  tag) -> hostname (*.crazygames.com|dev|cloud, *.poki.com|io, *.poki-gdn.com) -> local no-op.
  ?ads=local must make ZERO external requests even when an SDK object exists.
- On a portal host with no SDK object, load that portal's SDK script once (the only external
  request the build may make); blocked/empty script must fall back to playable no-op.
- CrazyGames v3: loadingStart as soon as the SDK OBJECT exists (before awaiting init()), then
  init(), then loadingStop at boot. Poki v2: init(), gameLoadingFinished() at boot.
  gameplayStart/Stop on run start, pause, resume, game over, ad begin/end.
- Midgame only via Ads.midgame(done) at a natural break — in these games the results screen
  (ONE MORE TRY / restart() -> Core.midroll). Never mid-action. First 60 s of session skipped
  (sessionStart), cooldown >= 90 s (use 100 s), disabled when SDK env === 'disabled'.
- Rewarded only player-chosen through the hooks the polish pass already shipped; never add or
  move reward buttons or change their labels — grant must equal the label.
- Ad lifecycle: never time out an ad after adStarted fired (only a hard cap, ~180 s). Before
  adStarted use a request timeout (mid 45 s / reward 90 s). After the hard cap, refuse new ad
  requests until lateGrace (~60 s) or the late adFinished/adError arrives, which clears the
  lock and is IGNORED as a result. Requests refused while busy count as rewardRejected, not
  rewardRequested. Expose ?adtimeout=ms and ?adinit=ms for tests.
- During any ad: Core.adMuted + master gain 0 + AudioContext.suspend(); Core.adActive blocks
  pointer + key input, pauses update, draws an ADVERTISEMENT curtain; restore after. Add
  Core.visMuted: visibilitychange pauses + mutes, visible restores audio but keeps paused,
  audio must stay suspended if the tab hides during an ad; a run started while hidden starts
  paused. pagehide must not double-credit the run.
- Core binds: C.canReward / C.rewarded / C.midgame / C.midroll / C.happy / C.ads; window
  gameplayStart/Stop. UI hides reward buttons when canReward() is false.
- Expose test seams: window.Ads.info() (portal, ready, active, adStarted, stats, panel),
  __game.dbg getter (adActive, adMuted, visMuted, gain, audio, ads, meta), Meta.state() with
  the results panel rect. Inert on a plain URL.

## Test suite shape (all in work/tests/, results to qa/*.json)

- Realistic SDK stubs (stub-crazygames.js, stub-poki.js) reading window.__stubMode:
  ok | init-reject | init-hang | ad-error | ad-throw | ad-hang | ad-start-hang | ad-deny |
  disabled; store late adStarted callbacks so a test can fire adFinished late. Inject via
  context.addInitScript; log every SDK call to window.__sdkLog.
- Suite A (CG + local): local zero external requests, reward buttons absent; local-forced
  overrides SDK object; CG happy path (log ordering loadingStart<init<loadingStop, pause p,
  die, results, midgame skipped <60 s, requested after shifting Ads.sessionStart, mute/gain
  0/suspended + input blocked, restored + gameplayStart after, cooldown blocks, revive grant,
  double grant); ad-error/ad-throw/ad-hang (?adtimeout=) /ad-start-hang (no early timeout,
  hard cap, refused in grace, late callback ignored, next ad grants) /init-reject/disabled
  env/init-hang (game playable while init hangs); detection by SDK object without ?ads.
- Suite B (Poki + portals): Poki happy/deny/error/hang; live hostnames via context.route
  (play.crazygames.com, www.poki.com, games.poki-gdn.com, blocked SDK fulfilled 200 empty
  body — never abort, that logs a request error); ?ads=local on a CG host; iframe local + CG;
  visibility via overridden document.hidden/visibilityState; pagehide; phones 390x844 +
  360x640 touch (button rects inside viewport, >= 44 px, continue width >= rewarded, panel
  rect clears the last button), no-SDK phone; perf load < 5 s + click response.
- Getting coins/over state quickly: __game.skipRoom() (clear a tier -> brassRun > 0; wait
  ~420 ms for next room) then __game.die(); wait ~0.8 s for overT so hits/btns exist. res.coins
  is 0 if you die without clearing a tier — tests for DOUBLE EMBERS need a cleared tier.
- Zip tests on upload/*.zip: entries at root, exact file list, <10 MB, relative paths, SDK
  tag in <head> for the portal zips only, extracted == unpacked dir, load each extracted zip
  over HTTP with the SDK URL routed to the stub and NO ?ads param, neutral zip on a fake CG
  hostname loads the SDK itself. Then a zip smoke test on the neutral zip: play, pause, die,
  retry, ?debug=1 overlay on/off, 0 errors, no external requests.
- Focused regression script (tests/regress.js <dir>) for 1280x720 + 360x640: bot 45 s, score
  >= pre-packaging score, 0 errors, retry -> play, pause toggle; run on untouched source AND
  final build.
- Final gate: kit qa-headless 30 s x 5 viewports on a COPY of the final build (it writes into
  the dir) -> pass true, score unchanged, 0 errors, 0 small fonts, debugOverlay ok.
- Eye review: open the phone results screenshots, one cover, and a video contact sheet
  (ffmpeg -vf "fps=1/1.6,scale=320:-1,tile=4x4") through vision; do not trust geometry checks
  alone.

## Packaging artifacts

- upload/: game.zip (neutral, no SDK tag), game-crazygames.zip, game-poki.zip (portal SDK tag
  injected before </head>), unpacked copies, covers/ cover-1920x1080.png, cover-800x450.png,
  cover-512x512.png, icon-512x512.png, stills at 1920x1080, media/ <name>-gameplay-1280x720.mp4
  (15-30 s, H.264 yuv420p 30 fps via CDP Page.startScreencast frames + ffmpeg concat; script
  enforces ads stub so the video shows midgame + revive + double curtains), upload-copy.md
  (title, short + long description, controls, category/tags, ad disclosure, credits),
  submission-checklist.md (every CrazyGames and Poki requirement -> PASS/MANUAL/N-A + evidence
  file + check name), README.md (kit map, hashes, rebuild/test commands).
- result.md: status, Slack ts log, deliverables + directory listings of shared build/ and
  upload/, hashes, ad contract, Step 0 results, test table with pass counts, checklist
  roll-up, known limits/MANUAL items, FULL ads.js source embedded.
- debug.js stays (inert unless ?debug=1, R3); say so in the checklist and note the one-line
  removal if a portal objects.

## Pitfalls

- Widening a rewarded button to the 44 px minimum silently pushes it into the portrait
  results panel when the panel is placed with a fixed textH (Meta.split): after ANY button
  size change on the over screen, place the panel below the real drawn-stack bottom and add
  a geometry assertion (button bottom <= panel top - 4, panel bottom <= viewport) plus a
  fresh screenshot read. 390x844 can look fine while 360x640 overlaps.
- Headless Edge browser.close() can hang: always race it with a 2.5 s timeout, and keep the
  timeout promise not awaited inside the race array.
- Native node/ffmpeg need C:/ forward-slash paths for argv (git-bash does not convert); use
  relative paths or C:/... inside scripts, never /c/... or /tmp.
- Tests must wait for the ad's stub duration + margin after clicking a button; on over
  screens the button hits exist before the fade (wait ~0.8 s after die()).
- The kit qa-headless runs sequentially in one browser: do not run other browser suites in
  parallel on this host, or a viewport can hit a navigation timeout.
- A hostname test must serve files through context.route and record requests; the adapter
  window.location.hostname is what decides, so file:// tests only exercise ?ads= / SDK object.
