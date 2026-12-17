---
name: phaser-arcade-build
description: Use when building or fixing a Bayline Phaser 3 arcade game. Layout, patterns, bugs.
---

# Phaser arcade build (Bayline style)

Reference implementation: `C:\AI\shared\jobs-tune\20261216-193027-baseline-game-lantern-drift`
(build, upload kit, qa, evidence). Rules card: `C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md`.
Game rules archive: `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md`.

## 1. Project layout (proven)

    build\<slug>\
      index.html            loads lib/ then src/ with classic <script> tags (no bundler)
      lib\phaser.min.js     vendored Phaser 3 (3.9x) + license file
      lib\howler.min.js     vendored Howler + license file
      src\data.js           tunables, level/seed tables, copy (single source of numbers)
      src\audio.js          jsfxr-generated sfx + Howler music, master gain, mute()
      src\ads.js            portal adapter (see portal-ads-and-upload-kit skill)
      src\art.js            canvas-generated sprites/backdrops (no external images)
      src\engine.js         pure state/sim logic, seeded RNG, save/meta (no Phaser types)
      src\render.js         drawing helpers + shared text/layout helpers
      src\main.js           Phaser scene(s), input, HUD, overlays, debug overlay
    upload\  qa\  work\  (delivered into the job root; see job-runbook skill)

Keep gameplay state in plain objects with `update(dt)` so headless bots can drive it.

## 2. Run it

- Serve statically (never file://): `python -m http.server 8080 --directory build/<slug>`
  then open `http://127.0.0.1:8080/` (add `?debug=1` for the overlay, `?ads=local` for the
  local ad stub).
- Headless gate: `node C:\hermes\home\jobs\games\kit\qa-headless.js build\<slug> 20`
  (writes `qa\*.png` and `qa\report.json` inside the folder).
- Full self-review: skill `playwright-game-qa` (Batch A harness).
- Node binary: `C:\hermes\home\tools\node-26.12.1-win32-x64\node.exe`; Playwright core lives
  in `C:\hermes\home\tools\playwright-mcp\node_modules`.

## 3. Patterns that held up

- Phaser `AUTO` renderer, one Scene, `Scale.FIT` + `CENTER_BOTH`, 1280x720 design size with
  DOM-free canvas UI drawn from the scene (or clear portrait/landscape branch).
- One text choke point (`Core.text` / `minText` helper) enforcing 12/13 px on wide screens;
  every direct `ctx.font` path goes through it.
- Ease names: dotted `Phaser.Math.Easing.*` (e.g. `Sine.easeOut`); short strings like
  `Sine.Out` throw `this.ease is not a function`.
- Hit-stop: freeze tweens + camera + sim for ~40-80 ms, then resume; scale shake, particles,
  flash and squash/stretch on actions; prove freeze in a browser test.
- Timed holds (press-and-hold, cooldowns) measured with `performance.now()`; one-shot inputs
  with `JustDown`, not `keydown` listeners.
- Wall-clock budget for `update(dt)` clamped (`Math.min(dt, 50)`), so tab-switch does not
  teleport the sim; pause + mute on `visibilitychange`.
- Seeded RNG (mulberry32) for all random content; validate generated levels (promised
  mechanics, solvable, level-1 pacing) at generation time and expose `window.__game`.
- Save: one namespaced localStorage key per game, versioned, try/catch, `runEnd()` idempotent,
  save on every change, never auto-credit a daily gift.
- Audio: jsfxr-generated blips via Howler with a master gain node; one `mute()` used by the
  ad adapter; unlock audio on first pointer/key input.
- `?debug=1` overlay: FPS, state, score, level-or-seed, playtime mm:ss, clear-save, one
  try/catch button per `window.__game` function; plain URL adds nothing.
- Meta (daily challenge, one-more-try card, coins/skins/missions) goes through the kit
  `kit\meta.js` / `kit\core.js` in `C:\hermes\home\jobs\games\kit` when the brief says to use
  the kit; drive kit skins via `Meta._hits()`/`Meta.hit`, run the kit QA first.

## 4. Top recurring bugs and fixes

1. Text under 12 px on wide screens (11 px labels, meta panels, counters) -> clamp at the
   choke point, re-run `qa-headless.js` until `smallFonts: []`.
2. Text/floats drawn over buttons or results cards -> measure card height from the same term
   list, clear timed overlays before game-over UI, reserve a toast lane.
3. Overlaps/clipping at 360x640, 390x844, 844x390 -> portrait branch, ellipsis to pixel
   budget, re-capture after every layout edit.
4. Level 1 can be lost -> make level 1 a guaranteed win; failure starts at level 2; idle-bot
   test.
5. ReferenceError/NaN hidden by try/catch in the frame loop -> never swallow frame errors;
   avoid shadowed names; bot asserts state changes.
6. Meta progress not saved live / daily gift auto-credited -> save every add/statMax, expire
   the gift, reset streak with a caption.
7. QA bot drives fixed sleeps and misses end states -> poll the scene state machine, assert
   damage, clear, death, revive, share card, new run.
8. Engine cloned from another build with hidden seams -> start from the kit, migrate old
   store keys on load, run kit QA.

## 5. Before you submit

Skill `self-check-before-submit`: numbers ledger, fresh read, 5-viewport playtest with ads
and failing ads, vision review, result.md + done.json.

## Curated rules (auto)

- Clamp meta panel text at the 12px floor, never pure fractions of sf (drops to 9-11px on wide screens); then check the achievement float does not draw over the results card on wide screens.
