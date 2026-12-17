---
name: game-quality-lessons
description: "Use when building, fixing or QA-ing Bayline games."
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [games, quality, qa, lessons]
    related_skills: [hermes-job-queues]
---

# Game Quality Lessons (Bayline Arcade)

## When to Use

Every new game brief, every G-FIX job, every game QA pass, and whenever logging a game
job or runner/router failure in `C:\hermes\home\jobs\games\`.

## Canonical file

`C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md` — the single append-only lessons file.
The runner prompt and every G-FIX brief point at it. Read it FIRST before planning, editing
or running QA; it is the source of truth if this skill and the file ever differ.

## Stage gate (money lab)

`C:\AI\shared\jobs\game-pipeline.md` is the tracker: every build's stage, in-flight jobs and
their Slack threads, polish candidates, parked/dropped lists. Read it before proposing or
queueing game work and update it when a job is queued or ends.

- **Stage 1 PROTOTYPE** — 1-page pitch + rough playable core loop (one level, no shop). Opus
  must score it 7/10 or higher or the concept is dropped. Max 3 prototypes in flight.
- **Stage 2 FULL BUILD** — only for prototypes scoring 7+. Full G42 bar: Phaser juice,
  jsfxr/Howler sound, a Playwright playtest bot, the 9-point addiction checklist, coins,
  missions, skins, daily rewards and ad breaks.
- **Stage 3 POLISH** — at most 2 passes to reach the Opus target (tracker headline is 8/10 or
  higher; a later Boss/Retard directive can raise it — e.g. the polish goal was moved to 9/10).
  Always score against the target the brief/tracker names and say which one. Still under target
  after 2 passes means park it and append a lesson line.
- **Polish / follow-up pass briefs** (class checklist): open with the lessons gate line; name the
  build folder, prior Opus score and new target; order fixes so blocking layout defects come
  first with measurable proofs (e.g. for phone play: playfield/room rect fully inside the
  viewport and no control rect intersecting it at each named viewport — portrait, landscape,
  800x450 — via a geometry probe in the Playwright script plus screenshots opened by eye), then
  the weakest score-gap areas (game feel, first 30 seconds, one-more-run pull); paste the prior
  reviewer's notes verbatim because the job may run on a device that cannot read
  `C:\AI\shared\jobs\<id>\review.md`; require at least N internal loops of build → Playwright
  bot on desktop and phone → honest score vs target → fix weakest area, logged per loop; demand
  the exact `qa-headless.js <dir> 30` duration on final files, screenshots retaken on the final
  build, an R1-R9 PASS/FAIL table with numbers, a self-contained `result.md`, the playable build
  copied into the job folder (`build\<slug>\`), one lessons line in the brief's exact bracketed
  format, a `progress.md` line at least every 10 minutes, the game's single existing Slack
  thread, and no deploy/publish/push.
- **Skip list for new pitches:** every existing build in the pipeline tables, the paused
  concepts under `briefs\paused\`, anything dropped, and near-copies (R5).
- New work is queued through the device router (`C:\AI\shared\jobs\queue\`), not the old
  runners — see `hermes-job-queues` and its `references/device-router-queue.md`.

## Portal packaging (Stage 4: CrazyGames / Poki upload kit)

Packaging a finished build is a recurring job class (see `references/portal-packaging.md` for
the full procedure, test suite shape and pitfalls). Always-on rules:

- One `ads.js` adapter owns every portal SDK call (CrazyGames v3, Poki v2, local no-op);
  detect SDK object first, then hostname (include `*.poki-gdn.com`), `?ads=local` forces no-op
  with zero external requests. Delete any old inline SDK block from the game files.
- Midgame ads only at natural breaks (results screen / next run), never mid-run, never in the
  first 60 s, cooldown >= 90 s (use 100 s). Rewarded ads only on the player-chosen hooks the
  polish pass shipped — never add, move or relabel them.
- Never time out an ad after `adStarted` fired (hard cap + late-callback lock); ad errors,
  adblock, missing SDK and hangs must leave the game playable with 0 console errors.
- Mute all audio and block input during any ad, restore after; visibilitychange pauses and
  mutes, pagehide never double-credits.
- Rewarded button geometry: never green, video ▶ icon, standard continue card in the same
  width or wider and above it, min 44 px touch height; after changing button sizes re-check
  the 360x640 + 390x844 results screenshots by eye (fixed textH panels overlap).
- Ship in `upload/`: one zip per portal (index.html at root, relative paths, <=10 MB, SDK tag
  in `<head>` only for the portal zips), covers 1920x1080 / 800x450 / 512x512 + icon, a
  15-30 s 1280x720 H.264 gameplay video, upload-copy.md, submission-checklist.md (requirement
  -> PASS/MANUAL + evidence), README.md. Copy build/, upload/, qa/, result.md to BOTH the
  shared job folder (`C:\AI\shared\jobs\<this job>\`) and the local job root in the same pass;
  verify with listings and diff.

## Hard rules (summary — full text in the file)

- R1: no text under 12 px on desktop (>900 px wide), 13 px minimum body text.
- R2: no text under buttons, no overlapping toasts; verify 360x640, 390x844, 1280x720, 1920x1080 (plus 1024x768).
- R3: every game ships with the `?debug=1` overlay; plain URL unchanged.
- R4: first fun action under 5 s, taught by doing, never text blocks.
- R5: no near-copies of Knife Hit, Helix Jump, hole.io, Flappy in look, names or currency.
- R6: 13+ audience only.
- R7: daily challenge and a "one more try" card are required.
- R8: the first level can't be lost.
- R9: QA gates — qa-headless 0 errors at all five viewports + focused screenshots + debug on/off + wide-screen font audit.

## Headless QA gotchas (details: references/headless-qa-debugging.md)

- Judge qa-headless from `qa/report.json` (`pass`, `runs[].notes`, `checks`), not from the
  console tail — the note names the exact failing gate and viewport.
- The wide-screen font audit covers canvas `fillText` and DOM, INCLUDING the copied kit files:
  the kit's `meta.js` wardrobe counter is drawn at `sf * 0.6` (11 px) — raise it in the build copy.
- Ship `?debug=1` from the start (fixed DOM panel with FPS / state / score; plain URL none).
- Stacked (phone) title/list layouts: compute the height budget by summing every block actually
  drawn (chip rows count twice, plus a next-goal line) — undercounting clips the last line on
  390 px. Row of >8 tabs on a phone: wrap into two rows and keep each tab >= 44 px tall/wide;
  any label sitting directly on a wallpaper gets a dark rounded backing pill for contrast.
- Layout geometry: have the tab helper return its measured height and shift the grid under it,
  rather than hard-coding offsets that later collide with the footer.
- `?seed=N` must be verified as actually parsed before trusting any bot sweep; a doubled
  backslash in the regex makes every run non-deterministic.
- Puzzle generators: the scramble may only rotate tiles the player can rotate (and `hint()` must
  return the same verb the input path applies) — a fuse tile that `hint` asks to rotate but
  `turn` toggles makes the bot loop forever. Enforce `scramble.length <= par` for every room,
  and prove solvability by replaying the hint through the real rotate/toggle hooks.
- Full-clear bot scripts need a fixed port: a stale node from a dead run holds it (`EADDRINUSE`).
  Run bots in the foreground with the absolute node path; kill a stale listener by PID via
  `powershell -NoProfile -Command "Stop-Process -Id <pid> -Force"` (git-bash mangles `taskkill //PID`).
- Screenshot timing matters: wait out floor/transition wipes (~850 ms) before capturing, and
  keep the bot's per-move pace slow enough that the harness's mid-play shot is not already the
  result card. Trust whole-image vision reads over crops and over its numeric misreads
  (HUD `42s` read as `42%`); confirm layout geometry from the drawing code.
- The kit and the brief can tighten while a job is in flight — re-read the brief and rerun the
  harness after the final code edit; judge from `qa/report.json`, never an earlier green run.
- The kit checker plays only title + tier 1; late content needs your own Playwright bot script
  driving `window.__game` hooks with a per-item JSON append so a timeout keeps earlier results.
- End every probe script with `srv.close(); process.exit(0);` — a script that only closes the
  browser leaves node alive holding the fixed port, and the next run's `goto` hangs until
  timeout on it. Kill stale probe nodes by script name only (never all `node.exe`).
- Long probes on this host can lose the headless Chromium process mid-run (exit -1, no page
  error, flat JS heap): one fresh browser per viewport with retry for geometry probes, a
  persistent profile + resume on the title screen for multi-minute probes, restarts recorded
  in the JSON. Recipe in the reference.
- Real-input (joystick + taps) probes and "real darkness" evidence have their own recipe in
  the reference: waypoint walking that skips backwards nodes, back-out escape on a wedge,
  verify state after every tap and retry from a rotated approach, luminance vision numbers
  (pool / away / bright fraction / annuli) for run-start, light-off and light-on-again.
- Use the fillText spy recipe in the reference when a gate names text you cannot locate.

## Procedure

1. Before any game brief or G-FIX job: `skill_view('game-quality-lessons')`, then read
   `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md`. Open the brief with the line:
   `FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and obey every rule.`
2. QA each game against R1-R9 with PASS/FAIL + evidence; `kit\qa-headless.js` covers the
   viewports, console errors, wide-screen font sizes and `?debug=1` overlay checks.
3. After every job pass or fail (including runner/router failures), append ONE line to the
   Lessons log at the end of the file:
   `- YYYY-MM-DD HH:MM [source] what went wrong — rule that prevents it`
   Append only; never rewrite or delete old lines. The runner does this automatically for
   job ends/failures; agent jobs still add their own concrete lesson (clean pass →
   `clean, keep gate Rn`).

## Pitfalls

- Run the lessons-file update with a quoted heredoc or write_file append helper; do not use
  PowerShell `>>` on vault notes (not applicable here) and do not overwrite the file.
- A passing qa-headless run that predates the lessons file does not count as checked against it.
- Do not log secrets or tokens in lesson lines.
- **`result.md` answers each reviewer note in ONE table** (note -> status -> proof: probe file
  + measured value), then changes per file, per-loop self-scores with the weakest area, the
  R1-R9 PASS/FAIL table with evidence, QA commands with exact numbers, the screenshot list
  (name + what it shows), known issues, the verbatim lessons line and the Slack send status
  (STARTED/PROGRESS/RESULT, including any send that failed and how it was fixed). Prose
  scattered through the report does not satisfy these sections.
- **A Hermes playtest score is not an Opus score.** `hermes-funtest-dec15.md` ranks games by a
  headless bot playtest (FUN /10 and a 9-point checklist); the stage gates (7+ prototype, 8+
  polish) are Opus scores from the router's `review: yes` gate. Keep the two labels apart and
  never report a game as passing a gate on a playtest score.
- **R6 (13+ only) overrides portal-trend briefs that ask for 'brainrot for kids'.** Pitch the
  genre with teen/adult framing, state the conflict in the reply to Retard, and never carry a
  kids/6-11 framing into a brief.
