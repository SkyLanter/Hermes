# Portal packaging & ad placement (CrazyGames / Poki)

Depth for portal packaging jobs (adapter `ads.js`, per-portal zips, upload kit, checklist).

## Placement rule (hard)

- CrazyGames ad rules (Rewarded ads → Placement): the rewarded request button must NOT be on an
  active gameplay screen. Play screen draws only non-ad controls (free hints, menu, pause);
  rewarded offers live on the PAUSED overlay and on the results card. Midgame only from the
  results-card transition buttons (NEXT / ONE MORE TRY), never in the first 60 s, cooldown ≥ 100 s.
- Pause overlay shape: primary `RESUME` = same width as the offers, taller (e.g. 58 vs 46 px),
  pulsing focus ring, default focus (Enter/Space resumes, P/Esc toggles); offers below as dark
  ghost buttons with the literal wording `(watch ad)` in the label; caption saying rewards apply
  on resume. Record touch hit rects only for what is actually drawn, so the play-screen hits list
  never contains offer ids (and keyboard shortcuts for offers act only while paused).
- Gate offers by the existing limits: e.g. hint offer only when free hints are 0, freeze once per
  room; otherwise toast the reason and request no ad. At 0 free hints the play-screen button must
  be inert (toast, no ad request), never a hidden ad trigger.

## Deferred reward

- Hold the grant in `pendingReward` ('hint' | 'freeze' | null): success callback sets it, the
  resume path applies it (`togglePause` → `applyPendingReward`), never the ad callback itself
  (the player is paused while the ad runs).
- Error/timeout/skip callback: clear `pendingReward`, toast "no ad right now", deny tone, stay on
  PAUSED. Never auto-resume and never grant on failure. Clear `pendingReward` on room load, win
  and fail.
- Leaving a room paused (`gameplayStop` once on pausing, `gameplayStart` once on resume) changes
  SDK event counts in the old tests — see "Tests" below before blaming the game.

## Do not touch when only relocating UI

- `ads.js` safety lifecycle: `adStarted` guard (never-started timeout only, 45 s midgame / 90 s
  rewarded), hard cap `adMaxRun` 180 s once started, 60 s `lateGrace` lock with late result
  ignored, master mute + audio-context suspend during ads, `loadingStart` before `init()` (and as
  soon as the SDK object exists), results `▶ WATCH AD: DOUBLE BULBS`.
- Prove it stayed untouched: unzip `ads.js` from the new zip and from the previous pass's zip and
  compare `sha256sum`; also `sha256sum` the new `game.js` and report it.
- `index.html` `<head>` SDK `<script>` tags stay byte-identical; portal zips carry their own tag
  (`sdk.crazygames.com/crazygames-sdk-v3.js`, `game-cdn.poki.com/scripts/v2/poki-sdk.js`), neutral
  zip has none and relies on hostname detection (`crazygames.com|dev|cloud`, `poki.com|io`,
  `poki-gdn.com`) or an SDK object already on the page. Rebuild with `tools/make_zips.py`.

## Tests

- Before editing, grep the whole tests tree for the removed hit ids and old check names: the old
  assertions encode the previous flow (in-play hooks present, pause overlay has no offers,
  gameplay event counts across the ad). Invert and rename them rather than deleting them.
- Add a dedicated gate scenario (e.g. `play-no-rewarded`) that asserts BOTH the play-screen hits
  list lacks the offer ids AND the drawn text log has no watch-ad label — fresh and at 0 free
  hints — plus pause checks: literal labels drawn, RESUME bigger than each offer, offers inside
  the viewport and non-overlapping, Enter/Space is the default focus, ad error leaves the offer
  pending cleared and the game paused, resume after failure grants nothing.
- Update the `zip-smoke.js` pause/play assertions too (play has free hint only; pause has RESUME +
  2 offers) — it runs inside the extracted zip and is easy to forget.
- Run each suite with stdout redirected into its report file (`node tests/ads-tests.js >
  ../qa/ads-tests-cg.out 2>&1`, `node tests/ads-tests2.js > ../qa/ads-tests-portal.out 2>&1`,
  `node tools/qa-headless-race.js build/flicker-shift 20 > qa/qa-headless.json`). Piping to `tail`
  leaves the previous report on disk while docs cite it; check `ls -la work/qa/*.json *.out` mtimes
  after the batch.
- When patching test JS with python string replace: guard each edit with
  `assert s.count(old) == n, ...` and write the python literal with plain `"` — the JS files hold
  raw double quotes inside single-quoted strings, so a backslash-escaped `\"` asks for text that
  is not there and the guard fails before any write.

## Docs regeneration (checklist / README / upload-copy)

- Update: header revision + zip byte sizes + full sha256, checklist row statuses (C17 PASS etc.),
  per-scenario check-name lists and counts, evidence row counts, video duration/size row, test
  counts and paths in the README rebuild block, asset sizes in upload-copy.
- Then grep the docs for old sha256 prefixes, old byte sizes, old check counts (`92/92`, `101/101`,
  `10/10`) and removed check names; leftovers sit in package bullets, summary tables and notes.
- New caveats (label wording, no live SDK run, perf not on target hardware) belong in the row or
  the gaps notes, stated plainly, not dropped.

## Video, stills, status

- Re-record the gameplay video and re-capture covers/stills whenever a visible control moved; the
  old capture shows the removed button.
- Add beats to the screencast script: a pause beat (press `p`, ~1.9 s, press `p` again) and a
  pause-offer ad beat (pause, click the offer, wait ~1.5 s for curtain + pending, click RESUME,
  ~0.8 s frozen) and log the dbg state for those beats in the script output and meta.
- Encode frames: `ffmpeg -y -f concat -safe 0 -i list.txt -vf "fps=30,format=yuv420p" -c:v libx264
  -preset slow -crf 20 -movflags +faststart out.mp4`; confirm with `ffprobe` (duration 15-30 s,
  resolution, fps, codec) and `stat -c %s`.
- Verify the encoded file, not just the script: extract frames (`ffmpeg -y -ss <t> -i out.mp4
  -frames:v 1 f.png`) at the play screen, the pause overlay and the ad curtain, then inspect with
  vision to confirm no rewarded button on the play screen and the overlay labels/sizes read right.
- `status.json`: `state: done`, `exit: 0`, `ended` / `last_progress` epoch seconds, append a
  history entry; the router may flip it to `needs-review` afterwards — that is not a regression.
