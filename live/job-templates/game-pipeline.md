# Game pipeline — money lab games (Bayline Arcade)

Updated: 2026-12-16 09:36 PT
Owner: Retard (relaying Boss). Track every game's stage here.

## The gate (from Retard, 2026-12-16)
- **Stage 1 PROTOTYPE** — a 1-page pitch plus a rough playable core loop (one level, no shop). Opus must score it **7/10 or higher** or the concept is dropped. **Max 3 prototypes in flight.**
- **Stage 2 FULL BUILD** — only for prototypes scoring 7+. Full G42 bar: Phaser juice, jsfxr/Howler sound, a Playwright playtest bot, the 9-point addiction checklist, coins, missions, skins, daily rewards and ad breaks.
- **Stage 3 POLISH** — at most **2 passes** to reach **Opus 8/10 or higher**. If still under 8 after 2 passes: park it and write a lesson in `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md`.
- Every game job: own Slack thread (one game per thread), read the lessons file first (`FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and obey every rule.`), post START, updates at least every 10 minutes, and RESULT. No deploys, no publishing, no secrets. No Nebius.

## How new work is queued (device router)
- A brief is a `.md` file dropped in `C:\AI\shared\jobs\queue\` with header lines in the first 12 lines:
  `title: ...`, `difficulty: hard|easy`, `review: yes|no`, `notify: yes`.
- The device router picks the machine (nuc if RAM < 80%, otherwise hard → scar/acer, easy → acer/scar) and the model router picks the model (chain openkodo → opencode_go → commandcode; Nebius is NOT in the chain).
- Results land in `C:\AI\shared\jobs\<job-id>\result.md` (+ `status.json`, `output.txt`, `review.md`).
- Old `C:\hermes\home\jobs` runners: frozen for new work; let them finish what they have, add nothing.
- **Known blocker (2026-12-16 07:44 PT):** the `review: yes` gate calls local `claude --model opus`, which is not logged in (`Not logged in · Please run /login`), so review jobs stop at `needs-review` until someone logs Claude in. Job hc-10-review has been stuck since 01:46 PT.

## In flight right now (2026-12-16 07:44 PT)
| Job | Game / topic | Stage | Brief in queue | Slack thread (channel C0CQTK01328) |
|---|---|---|---|---|
| 20261216-074733-polish-flicker-shift-pass1 | Flicker Shift (`out/flicker-shift`) | 3 POLISH pass 1/2 (FUN 7/10, 9pt 8/9 -> target Opus 8+); running on nuc since 07:47 | `polish-flicker-shift-pass1.md` | 1797435709.586989 |
| 20261216-093530-polish-hush-hotel-pass2 | Tallowdusk (`out/hush-hotel`) | 3 POLISH pass 2/2 (pass 1 = Opus 8/10 -> Boss wants 9/10; phone layout first, 3 internal loops); running on nuc since 09:35 | `polish-hush-hotel-pass2.md` | 1797435721.414229 (reuses Tallowdusk thread) |
| 20261216-074755-backlog-trends-stage1-pitches-01 | Trend research + up to 5 Stage-1 pitches (CrazyGames, Poki, itch.io) | Stage 1 pitch intake (easy); running on nuc since 07:48 | `backlog-trends-stage1-pitches-01.md` | 1797435730.093109 |

### Stage 1 PROTOTYPE slots: 0 / 3 in flight
- None yet. The backlog research job above will write up to 5 one-page pitches to `C:\AI\shared\jobs\stage1\20261216-trends\`; up to 3 get prototype jobs after review.
- Hot genres requested: brainrot (13+ framing — R6), containment/SCP-style (original fiction, no franchise names), backrooms/liminal.
- Skip list: every game in the tables below, the paused concepts (Town Tangle, Herd Logic, Rot Boop, Quarantine Queue, Wanderloop, Pocket Hunt, Rot Stylist) and near-copies (R5).

### Stage 2 FULL BUILD: 0 games under the gate
- New full builds start only after a Stage-1 prototype scores 7+ with Opus.

### Stage 3 POLISH — active
- **flicker-shift** — pass 1/2 queued 2026-12-16 07:44 PT. FUN 7/10 (9pt 8/9), SHIP tier in the Dec 15 funtest.
- **hush-hotel** (title: Tallowdusk) — pass 1/2 done: Opus 8/10 (opus-box, 08:59 PT, from result.md only). PASS 2/2 queued 2026-12-16 09:35 PT (job 20261216-093530-polish-hush-hotel-pass2, hard, review yes) targeting Opus 9/10 per Boss; priority: fix phone 390x844 layout (room cut off right, HIDE over playfield) + landscape/800x450, then weakest 9/10 gaps (feel, first 30 s, one-more-run), min 3 internal build/bot/self-score loops, build copied into job folder. FUN 7/10 (9pt 9/9), POLISH tier.

### Stage 3 POLISH — next candidates (not queued)
- Focus games with no funtest score yet: brainrot-hatch (Rot Hatchery), brainrot-merge (Mashup Zoo), brainrot-run (Rot Run), containment-idle (Site Warden), lab-escape (Flicker Bunker).
- Other focus games at FUN 6/10: anomaly-inspector, lostwing-halls, rot-vet.
- Non-focus games at FUN 7/10 (SHIP/POLISH): hole-swallow-v2, knife-throw-v2, sudoku-summit, tile-trio-v2.
- Full Dec 15 FUN playtest (19 games): `C:\hermes\home\jobs\games\hermes-funtest-dec15.md`. Note: those scores are Hermes's bot playtest, **not** Opus scores; no Opus score exists for any game yet.

### PARKED (do not rebuild without a new pitch / a pipeline decision)
- Paused concepts with partial builds (briefs in `C:\hermes\home\jobs\games\briefs\paused\`): town-tangle, herd-logic, rot-boop, pocket-hunt, quarantine-queue, wanderloop, rot-stylist (no build folder).
- Failed/incomplete builds (runner exited 130/1, no report): potion-pour-daily (G106), damp-halls (G95), room-tone (G113), specimen-sketch (G112), rooftop-rove (G118), sanctuary-toss (G98), updraft (G115), wobble-bunch (G117), bun-basket (G96).
- Mega-pack `-v2` folders that have no own result file do have a `*-mega-pack.result.md` report: see legacy table.

### DROPPED
- rot-boop (G119) — kids 6-11 framing, breaks R6 (audience 13+ only).
- slop-roll (pitch-07) — Step A DESIGN dropped 2026-12-16 ~11:00 PT: Opus 7/10 after its one allowed rewrite (gate needs 8+ for Step B). Rev 3 (in flight when dropped) archived unbuilt at `C:\AI\shared\jobs\archive\20261216-092001-design-slop-roll\`; no build job. Note: the dispatcher's automatic third review logged 8/10 at 11:07 PT after the drop, recorded in the archive.
- No other game is recorded as dropped.

## Legacy build table (every build folder in `C:\hermes\home\jobs\games\out\`)

Stage values: `3 POLISH` = active polish pass, `3 candidate` = focus game not yet queued, `BUILT (legacy)` = built before this gate, `PARKED`/`DROPPED` = see above. Score = Hermes FUN playtest 2026-12-15 only (no Opus score exists yet).

| Slug | Title | Stage | FUN score | Result file |
|---|---|---|---|---|
| anomaly-inspector | ANOMALY INSPECTOR — store copy | 3 candidate | FUN 6/10, 9pt 9/9 | result written |
| anomaly-inspector-v2 | ANOMALY INSPECTOR — store copy (v2 Mega Pack) | BUILT (legacy) | — | no result file |
| arrow-escape | Arrow Escape | BUILT (legacy) | — | result written |
| arrow-escape-v2 | Arrow Escape | BUILT (legacy) | — | result written |
| beamlock | Beamlock | BUILT (legacy) | — | result written |
| block-burst | Block Burst | BUILT (legacy) | — | result written |
| block-burst-v2 | Block Burst Mega Pack (v2) | BUILT (legacy) | — | result written |
| bolt-breakout-workshop | Bolt Breakout Workshop — design.md | BUILT (legacy) | — | result written |
| brainrot-hatch | Rot Hatchery | 3 candidate | — | result written |
| brainrot-merge | Mashup Zoo - store listing pack | 3 candidate | — | result written |
| brainrot-run | Rot Run — Store Listing Pack | 3 candidate | — | result written |
| bubble-pop | Bubble Bay | BUILT (legacy) | — | result written |
| bubble-pop-v2 | Bubble Bay — Mega Pack (v2) | BUILT (legacy) | — | no result file |
| bun-basket | Bun Basket - Sort the Shop | PARKED | — | FAILED (no report) |
| burrow-blitz | Burrow Blitz | BUILT (legacy) | — | result written |
| burrow-blitz-map-labels | Burrow Blitz | BUILT (legacy) | FUN 6/10, 9pt 8/9 | no result file |
| coil-quest | Coil Quest — store copy | BUILT (legacy) | — | result written |
| color-cove | Color Cove — store copy | BUILT (legacy) | FUN 6/10, 9pt 9/9 | result written |
| color-link | Color Link | BUILT (legacy) | — | result written |
| color-pour | Color Pour | BUILT (legacy) | — | result written |
| color-pour-v2 | Color Pour v2 | BUILT (legacy) | — | result written |
| containment-calibrator | Greenband: Containment Calibrator | BUILT (legacy) | — | result written |
| containment-idle | Site Warden — store listing copy | 3 candidate | — | result written |
| containment-idle-v2 | Site Warden: Containment Idle | BUILT (legacy) | — | no result file |
| critter-curling | Critter Curling | BUILT (legacy) | — | result written |
| crumb-kingdom-merge | Crumb Kingdom Merge - design (as built) | BUILT (legacy) | — | result written |
| damp-halls | Damp Halls — design doc (G95) | PARKED | — | FAILED (no report) |
| dice-delve | Dice Delve | BUILT (legacy) | — | result written |
| drift-hop | Drift Hop | BUILT (legacy) | — | result written |
| flicker-bunker-v2 | Flicker Bunker — Mega Pack | BUILT (legacy) | — | result written |
| flicker-shift | Flicker Shift | 3 POLISH — pass 1/2 queued | FUN 7/10, 9pt 8/9 | result written |
| flicker-shift-v2 | Flicker Shift: Mega Pack | BUILT (legacy) | — | no result file |
| gobble-grove | Gobble Grove - store listing | BUILT (legacy) | — | result written |
| herd-logic | Herd Logic — Design Document | PARKED | — | no result file |
| hex-stack | Hex Stack | BUILT (legacy) | — | result written |
| hole-swallow | Hole Swallow | BUILT (legacy) | — | result written |
| hole-swallow-v2 | Hole Swallow | BUILT (legacy) | FUN 7/10, 9pt 8/9 | no result file |
| hook-swing | Hookline | BUILT (legacy) | — | result written |
| hush-hotel | Tallowdusk - Store Copy | 3 POLISH — pass 1/2 queued | FUN 7/10, 9pt 9/9 | result written |
| hush-hotel-v2 | Tallowdusk - Store Copy | BUILT (legacy) | — | no result file |
| jelly-cut | Jelly Cut — store copy | BUILT (legacy) | FUN 6/10, 9pt 9/9 | result written |
| jelly-merge | Jelly Drop | BUILT (legacy) | — | result written |
| knife-throw | Knife Throw | BUILT (legacy) | — | result written |
| knife-throw-v2 | Blade Stack - Mega Pack | BUILT (legacy) | FUN 7/10, 9pt 9/9 | no result file |
| knotty-yarn | Knotty Yarn — store listing draft | BUILT (legacy) | FUN 6/10, 9pt 8/9 | result written |
| lab-escape | Flicker Bunker | 3 candidate | — | result written |
| lane-rush | Neon Lane Rush - store copy | BUILT (legacy) | — | result written |
| lantern-mahjong | Lantern Fete - store copy | BUILT (legacy) | FUN 6/10, 9pt 9/9 | result written |
| liminal-tiles | Liminal Tiles | BUILT (legacy) | FUN 6/10, 9pt 9/9 | result written |
| liminal-tiles-v2 | Liminal Tiles | BUILT (legacy) | — | no result file |
| lostwing-halls | Lostwing Halls | 3 candidate | FUN 6/10, 9pt 8/9 | result written |
| lostwing-halls-v2 | Lostwing Halls | BUILT (legacy) | — | no result file |
| lure-lagoon | Lure Lagoon | BUILT (legacy) | — | result written |
| mine-logic | Spark Sweep | BUILT (legacy) | — | result written |
| mow-master | Mow Master - store copy | BUILT (legacy) | — | result written |
| nut-sort | Bolt Bay | BUILT (legacy) | — | result written |
| park-out | Park Out | BUILT (legacy) | — | result written |
| pecking-order | Pecking Order — Design Doc | BUILT (legacy) | — | result written |
| pinball | Pinball Orbit | BUILT (legacy) | — | result written |
| pixel-bloom | Pixel Bloom | BUILT (legacy) | FUN 6/10, 9pt 9/9 | result written |
| planet-merge | Planet Merge | BUILT (legacy) | — | result written |
| planet-merge-v2 | Planet Merge | BUILT (legacy) | — | result written |
| pocket-hunt | Pocket Hunt - Design Document | PARKED | — | no result file |
| postcard-press | Postcard Press | BUILT (legacy) | — | result written |
| potion-pour-daily | Potion Pour Daily | PARKED | — | FAILED (no report) |
| quarantine-queue | Quarantine Queue — design document (G108) | PARKED | — | no result file |
| rooftop-rove | Rooftop Rove — Bayline Arcade | PARKED | — | FAILED (no report) |
| room-tone | Room Tone — design document (G113) | PARKED | — | FAILED (no report) |
| rot-boop | Rot Boop - Design Document | DROPPED | — | no result file |
| rot-choir | Rot Choir — store listing notes | BUILT (legacy) | — | result written |
| rot-stack | Rot Stack | BUILT (legacy) | — | result written |
| rot-vet | Rot Vet | 3 candidate | FUN 6/10, 9pt 9/9 | result written |
| rot-vet-v2 | Rot Vet | BUILT (legacy) | — | no result file |
| sanctuary-toss | Sanctuary Toss | PARKED | — | FAILED (no report) |
| screw-jam | Screw Jam — store copy | BUILT (legacy) | — | result written |
| screw-jam-v2 | Screw Jam: Mega Pack — store copy | BUILT (legacy) | — | no result file |
| shelf-dash | Shelf Dash — store page copy | BUILT (legacy) | FUN 6/10, 9pt 9/9 | result written |
| shelf-shuffle | Shelf Shuffle (G107) — design notes | BUILT (legacy) | — | result written |
| sky-bridge | Sky Bridge | BUILT (legacy) | — | result written |
| slice-rush | Slice Rush | BUILT (legacy) | — | result written |
| solitaire-sky | Solitaire Sky | BUILT (legacy) | — | result written |
| solitaire-sky-v2 | Solitaire Sky — Mega Pack | BUILT (legacy) | — | no result file |
| spark-sweep-flag-label-fix | Spark Sweep | BUILT (legacy) | — | result written |
| specimen-sketch | Specimen Sketch — Design Doc (G112) | PARKED | — | FAILED (no report) |
| spin-factory | Whirl Works | BUILT (legacy) | — | result written |
| spire-drop | Spire Drop | BUILT (legacy) | FUN 6/10, 9pt 8/9 | result written |
| sprout-siege | Sprout Siege | BUILT (legacy) | FUN 6/10, 9pt 7/9 | result written |
| sudoku-summit | Sudoku Summit | BUILT (legacy) | FUN 7/10, 9pt 8/9 | result written |
| tile-trio | Tile Trio | BUILT (legacy) | — | result written |
| tile-trio-v2 | Tile Trio — Mega Pack | BUILT (legacy) | FUN 7/10, 9pt 8/9 | no result file |
| town-tangle | a wiggly road between two towns with a van looping along it, chunky "T | PARKED | — | no result file |
| type-tumble | Type Tumble | BUILT (legacy) | — | result written |
| type-tumble-v2 | Type Tumble - Mega Pack | BUILT (legacy) | — | result written |
| updraft | Updraft — Design Document (G115) | PARKED | — | FAILED (no report) |
| wanderloop | Wanderloop — design document (G109) | PARKED | — | no result file |
| wash-it | Wash It | BUILT (legacy) | — | result written |
| wobble-bunch | Wobble Bunch — Design Doc | PARKED | — | FAILED (no report) |
| word-spire | Word Spire | BUILT (legacy) | — | result written |
| word-swipe | Inkwheel: Word Swipe | BUILT (legacy) | — | result written |


## Stage 1 PROTOTYPE queued (2026-12-16 08:20 PT, by the no-idle routine)
- Pitches from the backlog job 20261216-074755-backlog-trends-stage1-pitches-01 are in C:\AI\shared\jobs\stage1\20261216-trends\.
- Queued 3 of 3 slots: stage1-proto-slopraisal (brainrot), stage1-proto-bulkhead (containment), stage1-proto-night-switch (backrooms). Gate: Opus 7+ or drop.
- Waiting for a slot: pitch-03 cell-ration, pitch-05 claim-ticket.

## No-idle check (2026-12-16 09:00 PT)
- Dispatcher alive (status at 08:57 PT). Running on NUC (4 jobs): polish-flicker-shift-pass1 (review-fix loop after Opus 7), stage1-proto-slopraisal, stage1-proto-bulkhead, stage1-proto-night-switch. polish-hush-hotel-pass1 (Tallowdusk) finished its review-fix round at 08:52 PT and is waiting for the opus-box re-score.
- No gate decision yet: no prototype scored, no polish pass finished its loops.
- Queued+running was 4 (<5). Stage-1 slots 3/3 full, so waiting pitches cell-ration and claim-ticket stay unqueued. Queued backlog-trends-stage1-pitches-02 (easy, review no) to prepare the next pitches.
- No 8+ or live game, so no marketing brief.

## Gate result (2026-12-16 09:00 PT)
- hush-hotel (Tallowdusk) - Stage 3 POLISH pass 1/2 - Opus 8/10 (opus-box, re-score after review-fix round, 08:59 PT) - decision: 8+ reached, state ready-for-qa for Retard's QA routine. Reviewer noted it scored from result.md only (could not open the build). REPORTED to Boss 2026-12-16 09:00 PT.
- backlog-trends-stage1-pitches-02 picked up by the router at 08:58 PT, running.

## 9-in-one-go pipeline (since 2026-12-16 09:12 PT)
- Old-rule jobs finishing: Slopraisal, Bulkhead, Night Switch (prototypes, running); Flicker Shift polish 1 (Opus 7, in fix loop); Tallowdusk polish 1 = Opus 8 ready-for-qa (reported 09:00).
- Step A DESIGN: SLOP ROLL (pitch-07) - design job 20261216-092001-design-slop-roll queued 09:20 PT (easy, review yes). Gate: Opus design 8+ -> Step B build; else rewrite once or drop.
- Waiting pitches for future designs: pitch-08 redact, pitch-10 deep-end, pitch-06 front-page, pitch-09 slosh, pitch-03 cell-ration, pitch-05 claim-ticket.
- Build slots (Step B): 0/2.

## No-idle check (2026-12-16 09:21 PT)
- Dispatcher alive (09:21 PT). NUC 5 jobs; Scar and Acer idle (no hard/easy overflow needed while NUC < 80%). No new gate decision since 09:00.

## Tallowdusk polish pass 2 queued (2026-12-16 09:35 PT, by Retard for Boss)
- Job 20261216-093530-polish-hush-hotel-pass2 (brief `polish-hush-hotel-pass2.md`, difficulty hard, review yes) QUEUED 09:35:30 and STARTED on nuc at 09:35:30 (key ...__a1).
- Goal raised to Opus 9/10 ("Boss now wants games at 9"). Starts from the pass-1 build (`out/hush-hotel`, Opus 8/10).
- Brief requires: phone layout fix first (390x844 room fits + controls outside playfield, also landscape 844x390 and 800x450), then weakest 9/10 gaps (game feel, first 30 s, one-more-run reasons) plus pass-1 notes (economy pacing, lighting pixel proof, share card, fresh screenshots, DAILY tag, runs-farm check, 360x640 toast/chip check, 5-min human-pace play), at least 3 internal build -> desktop+phone Playwright bot -> honest 9/10 self-score -> fix-weakest loops, result.md standalone, playable build copied into the job folder (`build\hush-hotel\`), no deploy, one Slack thread (reuses Tallowdusk thread ts 1797435721.414229).

## Stage 1 result (2026-12-16 09:45 PT)
- stage1-proto-night-switch - BUILT: result.md + build/ copy in the job folder; Playwright bot won a 60.9 s run (8/8 rooms, score 2030, 0 console errors), the fail run reached the FOUND card in 17.3 s, kit qa-headless pass on all 5 viewports (0 errors, 0 small fonts), ?debug=1 on and absent on plain URL, R7 daily omitted by brief scope. Awaiting Opus gate (7+).


## No-idle check (2026-12-16 09:40 PT)
- Dispatcher alive (09:40 PT). NUC 5 jobs, 64.6% RAM; Scar and Acer idle; queue was empty.
- Research picks 01-05 now in C:\AI\shared\jobs\stage1\20261216-research-picks\. Queued Step A design jobs (easy, review yes): design-pick-01-lantern-drift.md, design-pick-02-crankworks.md. Picks 03-05 next, ahead of Hermes pitches.
- Gate result: flicker-shift - Stage 3 POLISH pass 1/2 - Opus 8/10 (opus-box, 09:30 PT, scored from result.md only) - decision: 8+ reached, ready-for-qa. REPORTED 2026-12-16 09:40 PT.
- Gate result: slop-roll - Step A DESIGN - Opus 6/10 (main gaps: no shareability) - decision: rewrite once (Hermes review-fix attempt 2 running). REPORTED 2026-12-16 09:40 PT.
- Build slots (Step B): 0/2.

## Stage 1 result (2026-12-16 09:54 PT)
- stage1-proto-bulkhead - BUILT: result.md + build/ copy in the job folder; Playwright bot with real mouse hover+click won a 2:15 shift (7/7 seeps boxed, score 3085, 15 seals, 0 console errors), kit qa-headless pass on all 5 viewports (0 errors, 0 small fonts, debug overlay ok, plain URL clean), own layout audit 0 offscreen/0 overlap; R7 daily and R8 unlosable-first-level omitted by brief scope (one 2:35 shift, no shop/meta). Slack thread ts 1797437956.668579. Awaiting Opus gate (7+).

## No-idle check (2026-12-16 10:14 PT)
- Dispatcher alive (10:14 PT). NUC 7 jobs, 63% RAM; Scar/Acer idle (no overflow while NUC < 80%); queue was empty.
- Gate result: night-switch - Stage 1 PROTOTYPE - Opus 6/10 (fixed hand-made rooms kill replay, thin juice) - decision: below 7 gate; Hermes review-fix attempt 2 running, drop if re-score < 7. REPORTED 2026-12-16 10:14 PT.
- Gate result: bulkhead - Stage 1 PROTOTYPE - Opus 6/10 - decision: below 7 gate; Hermes review-fix attempt 2 running, drop if re-score < 7. REPORTED 2026-12-16 10:14 PT.
- Queued 10:14: packaging-flicker-shift (hard, review yes; ads.js + upload kit before QA) -> job 20261216-101442-packaging-flicker-shift. design-pick-03-gear-grove-td (easy, review yes, 11/10 + ads/upload sections) -> job 20261216-101442-design-pick-03-gear-grove-td.
- Tallowdusk packaging job goes in after polish pass 2 finishes. Build slots (Step B): 0/2.

## No-idle check (2026-12-16 10:30 PT)
- Dispatcher alive (10:30 PT). NUC 9 jobs, 71.7% RAM; Scar/Acer idle (no overflow while NUC < 80%); queue empty; all 9 jobs productive.
- Gate result: slop-roll - Step A DESIGN - Opus 7/10 after its one rewrite (physics bug fixed, still under 8) - decision: DROPPED from the build pipeline (no Step B build). Lesson: designs need shareability + 8+ depth on first pass. REPORTED 2026-12-16 10:30 PT.
- Gate result: slopraisal - Stage 1 PROTOTYPE - Opus 5/10 (rounds too short at 60-90 s, weak hit-stop) - decision: below 7 gate; Hermes fix attempt running, drop if re-score < 7. REPORTED 2026-12-16 10:30 PT.
- Build slots (Step B): 0/2.

## No-idle check (2026-12-16 11:02 PT)
- Dispatcher alive (11:02 PT). NUC 8 jobs incl. 2 new builds, ~73-80% RAM; Acer idle; SCAR OFFLINE in router status at 11:02.
- Gate result: lantern-drift - Step A DESIGN - Opus 8/10 - decision: APPROVED -> Step B build queued (20261216-110230-build-pick-01-lantern-drift, hard, 11/10 + ads/upload kit, all 11 Opus fix notes). REPORTED 11:02 PT.
- Gate result: crankworks - Step A DESIGN - Opus 8/10 - decision: APPROVED -> Step B build queued (20261216-110230-build-pick-02-crankworks, incl. offline-earnings/economy fix notes). REPORTED 11:02 PT.
- Gate result: gear-grove-td - Step A DESIGN - Opus 8/10 - decision: APPROVED, waits for a build slot (2/2 full). REPORTED 11:02 PT.
- Gate result: bulkhead - Stage 1 PROTOTYPE - Opus 7/10 after fix pass - decision: passes old 7 gate (promoted); full build waits behind research picks. REPORTED 11:02 PT.
- Build slots (Step B): 2/2 (lantern-drift, crankworks). Next: gear-grove-td build, then bulkhead.

## Slop Roll dropped + slot to research pick 04 (2026-12-16 11:12 PT)
- SLOP ROLL (pitch-07) DROPPED: Opus 7/10 after its one allowed rewrite (gate 8+). Rev 3 archived without building at `C:\AI\shared\jobs\archive\20261216-092001-design-slop-roll\` (status state archived-dropped, ARCHIVED.md note). Lessons line appended to GAME-QUALITY-LESSONS.md.
- Slot refilled: queued `design-pick-04-ricochet-relay.md` (easy, review yes; DESIGN 11/10 Step A for research pick 04 RICOCHET RELAY) in `C:\AI\shared\jobs\queue\`. Pick 05 puddle-planet waits.
- Build slots (Step B) unchanged: 2/2 (lantern-drift, crankworks); next gear-grove-td, then bulkhead.

## No-idle check (2026-12-16 11:36 PT)
- Dispatcher alive (11:36 PT). NUC 8 jobs at 85.9% RAM (over 80% gate, new jobs overflow to Scar/Acer); Scar online 61%, Acer 45%; queue empty.
- Gate result: hush-hotel (Tallowdusk) - POLISH pass 2 - Opus 7/10 (down from pass-1 8) - decision: Hermes review-fix attempt 2 running; pass-1 build (8) stays the fallback. REPORTED 11:36 PT.

## No-idle check (2026-12-16 12:23 PT)
- Dispatcher alive (12:23 PT). NUC 4 jobs, 59% RAM; Scar/Acer idle.
- 6 jobs in needs-review (lantern-drift build, flicker packaging, pick-04 design, bulkhead/night-switch/slopraisal protos): box Opus reviewer hit its 5-hour limit, resets 12:40 PM PT; reviewer loop alive and retries every 5 min. Not stuck.
- Queued 12:22: design-pick-05-puddle-planet (easy, review yes) and marketing-drafts-flicker-tallowdusk (easy, review no, drafts only).
- Research picks all used after 05; next designs come from waiting pitches.

## No-idle check (2026-12-16 12:55 PT)
- Dispatcher alive (12:54 PT). NUC 7 jobs, 68.5% RAM; Scar/Acer online (Acer back after 12:39 blip). Opus box reviewer limit reset 12:40, reviews flowing again.
- Gate result: bulkhead - Stage 1 PROTOTYPE - Opus 8/10 after fix passes - decision: PROMOTED (ready-for-qa); full 11/10 build waits behind picks 03/04. REPORTED 12:55 PT.
- Gate result: night-switch - Stage 1 PROTOTYPE - Opus 7/10 after fix pass - decision: passes old 7 gate, PROMOTED; build waits behind picks. (runner still doing an auto fix pass). REPORTED 12:55 PT.
- Gate result: slopraisal - Stage 1 PROTOTYPE - Opus 6/10 after fix pass - decision: DROPPED (under 7); won't be built even if runner's last auto-fix finishes. REPORTED 12:55 PT.
- Gate result: ricochet-relay - Step A DESIGN - Opus 8/10 - decision: APPROVED, waits for a build slot after gear-grove-td. REPORTED 12:55 PT.
- lantern-drift BUILD attempt 1 FAILED (Hermes gateway 30-min inactivity timeout at API call #21, nothing delivered; venv out of sync with uv.lock in err.log). Opus 1/10 = no deliverable, not a game verdict. Re-queued as build-pick-01-lantern-drift-retry (resume partial work, checkpoint every loop). REPORTED 12:55 PT.
- flicker-shift packaging - Opus 6/10, runner fix loop queued (not a gate).
- Build slots: 2/2 (lantern-drift retry, crankworks). Waiting builds: gear-grove-td, ricochet-relay, bulkhead, night-switch.

## No-idle check (2026-12-16 13:14 PT)
- Dispatcher alive (13:14 PT). NUC 8 jobs, 83.7% RAM (overflow to Scar/Acer now).
- WASTE: runner auto-restarted the failed lantern-drift build (20261216-110230..., attempt 2) while the retry job (20261216-125508...-retry) also runs = 2 builds of the same game. Dropped slopraisal is on runner attempt 4. Asked parent to have Hermes cancel the original lantern attempt 2 and slopraisal. 13:14 PT.


## No-idle check (2026-12-16 14:18 PT)
- Worker alive (heartbeat 14:17 PT, pid 18956, NUC 62.5% RAM, 2 running: lantern-drift retry build, crankworks build a2). device-router-status.json not refreshed since 14:02 (dispatcher.py/worker.py edited 14:12-14:13); router marks Scar and Acer offline.
- Gate result: puddle-planet - Step A DESIGN - Opus 8/10 - decision: APPROVED, waits for a build slot (queue: gear-grove-td, ricochet-relay, puddle-planet, bulkhead, night-switch). Opus note: add 2-3 yard-scale tiers after size 8 so unlocks keep landing in the 2nd half. REPORTED 14:18 PT.
- Gate result: tallowdusk (hush-hotel) - polish pass 2 - Opus 7/10, failed after retry - decision: stop polishing, keep pass-1-level build (Opus 8, B-tier) and package it; queued packaging-hush-hotel (hard, review yes). REPORTED 14:18 PT.
- night-switch a3 ended failed (Opus 7, already promoted 12:55, not a new gate). crankworks build a1 Opus 6 = reviewer could not see build/upload in job folder (not a game verdict); runner fix attempt a2 running 14:01.
- flicker-shift packaging a2 ended 14:06, build\ and upload\ now in the job folder, awaiting review.
