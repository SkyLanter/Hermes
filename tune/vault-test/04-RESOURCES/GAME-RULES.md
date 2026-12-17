# GAME-RULES — Bayline Arcade rules card (read at job start and after every compaction)

Distilled from `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md` (58 KB; still the archive — append new lessons there, never edit old lines). Each rule ends with its lesson ids/headings; if the log disagrees with a rule, the log wins. ~3k tokens vs ~14k.

## A. Text, layout, viewports

1. **12/13 px text floor.** Above 900 px: labels >= 12 px, body copy (instructions, hints, subtitles, card paragraphs) >= 13 px; phone 11 px only where it must fit, nothing may clip. Clamp at ONE choke point (Core.text / minText) incl. direct ctx.font paths, meta panels, kit meta.js counters, dynamic badges, world text; re-fit containers/ellipsis to the clamped size. — from: R1; G-FIX19-01..19; G86; G101; G112; G119.
2. **No overlap, no clipping.** Measure before placing: no text under buttons, no toast/float/notice over results buttons or cards, no overlapping rows. Clear Core.texts and timed overlays before game-over/results UI, keep the top ~56 px clear on phone, fit/ellipsis labels to their pixel budget, offsets from measured card height and the portrait/landscape branch, keep 44 px touch targets. — from: R2; G-FIX19-02/07/12/14/19; G86; G97; G99; G108; G114.
3. **Layout from measurements, not fixed offsets.** Card heights from the exact term list the draw code uses; title stacks from their own font + gap; buttons sized by label width (never a third of the screen); suppress floats while a picker is open; skip decorative art when no room; re-capture 360x640, 390x844, 844x390, 1024x768, 1280x720, 1920x1080 after every layout edit. — from: G-FIX19-12/14/16/18; G97; G99; G114; lantern-drift a2.
4. **Wide layouts stay wide.** Compact HUD bars (44/58 px) instead of shrinking the board; board/screen height >= 0.85 at 1280x720, 1024x768, 1920x1080; phone belts/grids >= 64 px items, grid capped above the hint band. — from: G-FIX19-16/11.

## B. First minute and required meta

5. **First fun action under 5 s.** A real play input within 5 s of load, taught by doing (one visible cue, ghost hand, first move) — never a text block, tutorial wall or 4-step briefing; level 1 is a tiny do-it tutorial with a readable prompt. — from: R4; G-FIX19-04/10/14-16; G92.
6. **Level 1 is a guaranteed win.** Level/floor/room/shift/garden 1 cannot be lost: blocked throws, idle timeouts and mistakes are free or refunded; failure starts at level 2. Verify with an idle-bot / level-1 test. — from: R8; G-FIX19-10/16-19; G101.
7. **Daily challenge + ONE MORE TRY card.** Every game has a reachable daily challenge and a visible ONE MORE TRY card on every over/fail screen; the daily loss path sets the same over-kind as a clear. — from: R7; G-FIX19-09/13; G101; G86; design-slop-roll.
8. **Original and 13+ only.** No near-copies of hit games (Knife Hit, Helix Jump, hole.io, Flappy) in look, skin, names or currency; original art, targets, names, currency. Audience 13+ only: no kids/6-11 framing or copy; R6 overrides young-audience wording in source docs. — from: R5; R6; G-FIX19-10; G122; G123.
9. **?debug=1 overlay in every game.** Only with `?debug=1`: FPS, state, score, level-or-seed, playtime mm:ss, clear-save of only this game's keys, one try/catch button per window.__game function, 12 px monospace. Plain URL adds nothing. — from: R3; G-FIX19-06/09/11/15/19; G101; G93.
10. **Meta progress settles live.** Save on every add/statMax, credit embers/coins during play, idempotent runEnd + pagehide/visibilitychange; never auto-credit a daily gift (expire it, reset the streak with a caption). — from: polish hush-hotel p1; polish1 flicker-shift; polish2 hush-hotel.
11. **Juice and sound on every action.** Phaser 3 with shake, tweens, particles, real hit-stop freezing tweens+camera, flash, squash/stretch; sfxr/Howler sound for every action, success, fail, UI plus a music loop; prove hit-stop/camera freeze in a browser test. — from: brief G42; crankworks.

## C. Build engineering

12. **Phaser 3 ease names.** Dotted EaseMap names only (Sine.easeOut, Back.easeOut, Cubic.easeIn); short strings like Sine.Out throw "this.ease is not a function" in Phaser 3.90. Drive level-clear -> upgrade pick -> next level and game-over -> restart in QA. — from: G108 bolt-breakout-workshop.
13. **Name collisions and swallowed errors.** No IIFE param or Scene field shadowing a variable or prototype method (prefix counters n/tot); no unqualified module-scoped helper calls; never swallow frame-loop errors in try/catch (a scrolling ReferenceError looks like a stall); never reuse a height/lookup variable name. — from: G93 Rot Stack; G100 rot-vet; G107 Shelf Shuffle; slopraisal a3.
14. **Start from the kit, not another game's engine.** Copy kit/core.js + kit/meta.js bare, drive kit skins via Meta._hits()/Meta.hit; never assume another game's API or store shape (migrate legacy coins on load); run kit QA suites on any clone first. — from: G116; G119; G86.
15. **One source for HP and end states.** HUD and logic read the same field; expose every UI helper on the state object; the QA bot must prove damage, floor clear, death, revive, share card and new run. — from: lantern-drift a2; G108; G94.
16. **Wall-clock holds, one-shot input, state polling.** Time press-and-hold on performance.now(); one-shot nudges via JustDown (not keydown listeners); bots poll the scene state machine (never fixed sleeps, never Space after the run ended). — from: slopraisal a4; G94.
17. **Seeded content validates itself.** Generators reject seeds lacking promised mechanics, enforce floor-1 pacing and dark-stretch side branches, use closed-form par/threshold checks (solver prints counts inline), keep a min-bounce/route floor. — from: G-FIX19-19; night-switch a3; slop-roll rev 2/3.
18. **Long headless probes.** Fresh browser per step (or persistent resume), race browser.close() with a timeout, never leave a probe on a busy port, empty-body fulfil (not an aborted request) for the missing-SDK test. — from: polish2 hush-hotel a2; packaging flicker-shift; crankworks.

## D. Ads and portals

19. **One adapter owns every SDK call.** ads.js (window.PortalAds, Ads.info for tests) holds CrazyGames HTML5 SDK v3 + Poki + no-op local; detect SDK object then hostname (include *.poki-gdn.com and the game CDN host); `?ads=local` forces local; loadingStart once the SDK object exists; log every call. — from: packaging flicker-shift, a2; hush-hotel.
20. **Ad breaks only at natural pauses.** Midgame only at results-screen / level clear, never mid-action, never in the first 60 s, cooldown >= 100-180 s; attach pause/mute handlers BEFORE PortalAds.init() (an ad can fire before init resolves); never time out an ad after adStarted (hard cap + late-callback lock; count refused requests separately). — from: packaging flicker-shift a2; hush-hotel; crankworks.
21. **Rewarded ads optional and player-chosen.** Clear bonus (revive, 2x coins), primary RESUME button above any rewarded offer, grant only when the promise resolves true, label offer and grant identically, keep the brief's rewarded hooks. — from: packaging flicker-shift, a2.
22. **Mute and pause during any ad, resume guaranteed.** Mute all audio (master gain / Howler / AudioContext) and freeze input+sim while an ad runs; wrap every SDK call in try/catch with a resume fallback so an ad error, adblock or missing SDK never freezes the game (keeps animating, no stuck ad-active flag). — from: ads brief rules; packaging; crankworks.
23. **Portal packaging.** One zip per portal with that portal's SDK script in index.html, index at zip root, relative paths, iframe-safe, < 10 MB, loads ~< 5 s, zero console errors, localStorage saves, back-button safe, tab-switch pauses+mutes, no links/popups/outside ad networks, desktop+mobile. — from: brief G42 ads/upload rules; packaging flicker-shift a2.

## E. QA and self-review

24. **Run the headless 5-viewport gate first and last.** qa-headless.js / the game-selfreview harness: 0 console/page/request errors and 0 small-font notes at 360x640, 390x844, 1024x768, 1280x720, 1920x1080; debug overlay on/off; ads break + ads fail runs; run BEFORE visual polish and again after the last edit. — from: R9; G86; G93; G94; crankworks.
25. **Bots assert real outcomes, not just 0 errors.** Loop bots prove progression (coins rise, BUY unlocks, golden tapped, level clears, damage/death/revive, daily shift won), assert the exact strings the scene sets, run a debug time-scale bot through the retention loop. — from: crankworks; slopraisal a3/a4; night-switch a3; G94.
26. **Eye + vision review every state.** After a green gate, screenshot and read title, every panel page, HUD at max tier, daily loss, active-threat state, overlays and phone layouts at 360/390/1280; judge with the vision checklist (blank, clipped, overlap, unreadable, off-screen, placeholder art, stuck ad). — from: G86; G99; G101; G97; G92.
27. **Content gate before the report.** Run the content verifier against the brief checklist (sound cues, store copy length, controls); re-run it after every retune. — from: G120; G123; design-slop-roll.

## F. Delivery and reporting

28. **Copy build, upload and qa into the job folder in the same pass that creates them, before result.md.** Keep progress.md current and checkpoint the playable build after each loop so a crash never loses work. — from: packaging flicker-shift a2; crankworks; hush-hotel; baseline retry note.
29. **One number per fact, numbers ledger.** Code, UI, docs and report agree on every number (turns/s, counts, prices, totals); recompute formulas against anchors; panel arithmetic adds up on screen; stale v1 docs and brief-vs-build contradictions are findings. Never retype stdout figures — generate tables from saved JSON. — from: crankworks; G122; G123; design-slop-roll; G94; puddle-planet; bulkhead a3.
30. **Answer every reviewer note with a number or screenshot.** Re-score R1-R9 point by point on the final files; keep result.md, status.json and done.json in agreement (same self-score, same QA fields) and list honest open items. — from: polish1 hush-hotel; G101; G-FIX19; contract gate.
31. **Write result.md before exiting.** A job with no result file or a stub report is failed. Write the result, stop every process you started, never leave a run without its report. — from: runner G94/G106/G112/G96; queue H59.

## G. Design docs

32. **Numbers ledger in every design doc.** One table of every tunable number (damage, HP, prices, timers, rates, thresholds) under the ~5,000-word cap; every "needs X or Y" claim has a number; every star gate checked against max available totals (all-1-star / all-2-star arithmetic); one cost ladder as source of truth; every list item priced. — from: design-slop-roll rev 1-3; design-pick-01/02/04.
33. **Prove the math with a model or sweep.** Greedy-player/income simulator and speed sweep (win rate monotone in skill); convert speed numbers to constant-speed models; calibrate solution-count bands from a measured sweep; write sim results to JSON in work/ and generate doc tables from them. — from: design-pick-02; bulkhead a3; design-pick-04; puddle-planet; slop-roll rev 2.

## H. Pipeline and ops

34. **Never kill worker processes while jobs are active; never bulk-delete or glob-delete briefs.** Lower concurrency from RAM headroom; reserve job numbers/ports before writing a brief; draft briefs outside the live briefs folder, move them only when verified. — from: runner 13:48; concurrency; G104 backlog; G111.
35. **Verify router config after any change.** Chain openkodo -> opencode_go -> commandcode only, no Nebius fallback; the log must show the loaded chain with zero Nebius lines after it; restart the gateway for plugin/config changes. — from: router 13:36; model policy.
36. **Post START only after reading brief.md; append one lesson line after every job; archive dropped designs; enforce the one-rewrite limit.** — from: design-pick-03; GAME-QUALITY-LESSONS rules 3-5; slop-roll DROPPED.
