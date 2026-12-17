# Headless QA debugging for Bayline game builds

Depth for `kit\qa-headless.js` failures and for bot-driven late-content QA. Run node from
`C:\hermes\home\tools\node-26.12.1-win32-x64\node.exe`; `kit\qa-headless.js <build>` serves
the folder itself on an ephemeral port, so never start another static server for it.

## Read the report, not the console tail

qa-headless prints a summary but the verdict lives in `<build>\qa\report.json`:

```js
const r = require('<build>/qa/report.json');
console.log('pass', r.pass);
for (const x of r.runs) console.log(x.name, x.ok, x.score, x.notes, x.errors);
console.log(JSON.stringify(r.checks), r.errors.length);
```

`r.runs[].notes` names the exact gate that failed (e.g. `text under 12 px on wide screen
(desktop-xl): 11px "? ? ?"`), which is far more useful than re-running with guesses.

## Gate: ?debug=1 overlay

The checker opens `?debug=1` and expects a visible fixed DOM element whose text contains
FPS and state (plus score), and expects the plain URL to have none. Minimum shape inside the
game closure where `state`, `mode`, `curTier()` and score are in scope:

```js
if (/[?&]debug=1/.test(Q)) {
  var dbgEl = document.createElement('div');
  dbgEl.id = 'debug-overlay';
  dbgEl.style.cssText = 'position:fixed;left:8px;bottom:8px;z-index:99999;background:rgba(0,0,0,.72);color:#9fe8ff;font:12px/1.4 monospace;padding:4px 8px;border-radius:6px;pointer-events:none;white-space:pre';
  document.body.appendChild(dbgEl);
  var f = 0; (function t(){ f++; requestAnimationFrame(t); })();
  setInterval(function(){ dbgEl.textContent = 'FPS ' + f + ' | state ' + state + ' | mode ' + mode + ' | tier ' + curTier() + ' | score ' + scoreVar; f = 0; }, 1000);
}
```

## Gate: no text under 12 px on wide screens (canvas AND DOM)

The audit hooks `CanvasRenderingContext2D.fillText` and flags every draw whose font size is
< 12 px while the viewport is wide. Pitfalls:

- The copied kit files count too. The kit copy `meta.js` draws the wardrobe page counter
  `(view+1)+'/'+skins.length` at `sf * 0.6` (about 11 px). Raise that one call in the build
  copy (`Math.max(12, sf * 0.7)`) — do not edit the kit in `kit\`.
- `art.js` in-world labels written as literal `ctx.font = '800 9px system-ui'` (lock boxes,
  bell numbers, FROZEN / SHHH tags) are flagged as soon as that prop is on screen. Make them
  >= 12 px up front.
- Dynamic sizes built from `Math.max(11, h * k)` on a title/over panel are the usual offenders.

## Finding the offender with a stack trace

When the report names a string but not the source line, inject a fillText spy before load
(Playwright `addInitScript` / `page.addInitScript`):

```js
(() => { const o = CanvasRenderingContext2D.prototype.fillText;
  window.__sm = [];
  CanvasRenderingContext2D.prototype.fillText = function (s, x, y) {
    const m = /([0-9.]+)px/.exec(this.font), sz = m ? +m[1] : 16;
    if (sz < 12 && window.__sm.length < 6) window.__sm.push(this.font + ' | ' + s + ' | ' + (new Error()).stack.split('\n').slice(2, 5).join(' << '));
    return o.apply(this, arguments); }; })()
```

Then load the plain title URL and print `window.__sm`. The same spy with `s === 'undefined'`
(or `/undefined|NaN/`) catches placeholder text leaking onto canvas in seconds.

## Deterministic bot QA of late content

- `?seed=N` must actually be parsed: check the regex in the URL parser for a doubled
  backslash (`/[?&]seed=(\\d+)/` never matches). Until it is honoured, every bot sweep uses
  random layouts and a failing tier cannot be reproduced.
- The kit checker only smoke-plays title + tier 1. For late tiers/modes write a small
  Playwright script (playwright-core in `C:/hermes/home/tools/playwright-mcp/node_modules`,
  `chromium.launch({channel:'msedge', headless:true})`, viewport 1280x720) that serves the
  folder on port 0, loads `index.html?bot=1&seed=N`, drives `window.__game` hooks
  (`goto(tier)`, `startDaily/startRush/startZen`, `setLight`, `stats`, `mode`, `forceEvent`),
  polls `info()` every ~250 ms, and appends each room/mode result to one JSON file so a
timeout does not lose earlier progress.
- Make the bot's aim authoritative under `?bot=1`: a real-mouse `updateAim()` call each tick
  overwrites bot aim, so gate it (`if (!isTouch) { if (!BOT) updateAim(); }`). An aim-only
  target (`act:'light'`) must return early from the chooser without walking or re-aiming.
- Puzzle bot branches must read the fields the generator actually writes; dump a room with
  the level module in node and check the object keys before writing a branch (a bot reading
  `pz.pieces` while the generator writes `pz.gearparts` throws inside the bot, not the game).
- Give the event scheduler a breather (`evGap = 2.2` seconds after `endEvent`) so events
  cannot chain with zero gap while an automated player lingers; boss entities surviving
  `endEvent` must not be filtered out.
- When a single tier times out, re-probe just that tier with the fixed seed and verbose
  trace before treating it as a bug: a timeout during an event room can be an event flake,
  and the fix is a breather or a bot branch, not a change to the room generator.

## Fixed-port bot scripts and stale listeners

- A `?bot=1` full-clear script (`qa/bot-full.js`) serves the build on its own fixed port
  (e.g. 9041) and drives every room via `hint()` -> `rotate()` / `toggleFuse()`. Run it in the
  foreground with the absolute node path; a background run launched through a shell that
  cannot resolve `node` exits 127 with a 0-byte log, and it can leave a listener behind.
- `EADDRINUSE` on the fixed port is usually a stale node from a dead run, not a slow run:
  `netstat -ano | grep ":9041"` gives the PID; confirm with `qa/bot-full.json` absent and
  `powershell -NoProfile -Command "Stop-Process -Id <pid> -Force"` to free it.
- End every probe script with `srv.close(); process.exit(0);` — closing only the browser leaves
  node alive holding the fixed port, and the next run's `goto` then hangs until timeout
  ("TimeoutError … waiting until load") or fails ERR_ABORTED: that reads like a broken static
  server, not a leftover process. Before a rerun list node processes and kill only the ones whose
  command line names the probe script:
  `powershell -NoProfile -Command "Get-CimInstance Win32_Process -Filter \"Name='node.exe'\" | Where-Object { $_.CommandLine -match 'probe3-pace' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force }"`
  Same for a stale chrome.exe holding a persistent profile dir (it makes the next launch hang).
- Prefer one JSON result file per run, plus a `ROOMS=` env filter for fast subset smokes
  (`room 1 over true 354 ms` lines prove the driver works before the full sweep).
- Assert the stat that the fast path skips: a fast bot can solve a timing room before the
  moving object ticks, so park in that room longer than one period, read the phase before/after,
  then solve and check the counter incremented.

## Generator solvability (inverse scramble) pitfalls

- Scramble only tiles the player can actually rotate: exclude fuse/switch overlays from the
  rotatable list, or `hint()` returns a rotate for a cell the input path toggles and the bot
  loops with `rotate-fuse` outcomes.
- `hint()` answers must be replayed with the same verb: `{fuse:true}` -> toggle that cell's
  `on`; otherwise `applyTurn(r,c,dir)` on the cell. Skip fuse arms in the hint entirely.
- Enforce `scramble.length <= par` for every room, not just the late/twisty ones; the content
  verifier flags a single over-par room (`room 11: scramble 13 > par 12`) and generation must
  keep drawing until it fits.
- Verify with a node loop over all rooms: `genRoom(spec)` -> repeat `hint()` + apply until
  `evalRoom().litCount === lamps.length` or step cap; a non-zero `bad rooms` count is the proof
  the generator/hint pair disagrees.

## Long probes: headless Chromium dying mid-run, per-viewport isolation

- In long Playwright sessions on this host the Chromium process can be killed (launch exit
  `-1` / `4294967295`, "Target page, context or browser has been closed", no page error, JS heap
  flat at 3-5 MB - it is not a leak in the game). Design probes for it instead of chasing it:
  - geometry / screenshot probes: one fresh browser per viewport, retry that viewport up to 3
    times, keep the row only when it completed, report a viewport that never completes as a
    harness failure instead of writing half a JSON.
  - multi-minute play probes: `launchPersistentContext` on a fresh user-data dir per run
    (`scratch/pw-pace-profile-<Date.now()>`); on a browser/page error relaunch, reload, start a
    run and continue until the wall-clock budget is spent. Record `crashes` and `sessions` in
    the result JSON and disclose restarts in the report. A profile dir still held by a dead
    browser makes `launchPersistentContext` hang silently - kill that chrome.exe and never
    reuse a dir.
  - write the partial JSON every ~15 s (elapsed, max tier, deaths, keys, wallet, last log lines)
    so a kill late in the run still leaves evidence.
- `--disable-gpu` WITHOUT `--disable-software-rasterizer`: disabling the software rasterizer
  leaves the canvas with no renderer at all.

## Real-input (human-pace) probes - joystick + taps, no teleport hooks

Add a small QA surface to `window.__game` first (`path(tx,ty)` waypoints, `puzzle()` carrying the
same data a player reads off the note - code digits, colour order, riddle drawer, plate ids -
container `id`s, `openCard`/`shareInfo`/`cardInfo`) and use `goto(tier)` only to set a tier up.

- Walk by waypoints: recompute `path` every ~300 ms and push the stick at the NEXT node
  (`path[0]`), never at `path[2]` - cutting corners drives the player into furniture.
- Skip a first waypoint that is FARTHER from the goal than the player already is. The cell the
  player stands in can be a nav dead-end pocket (grid coarser than the collision radius), so BFS
  routes "backwards" through the cell behind and the walker oscillates between two cells.
- When the position stops changing for 3 polls, back out toward where the walker was ~4 distinct
  sample positions ago for ~350 ms, then re-path. Sideways or forward wiggling does not free a
  wedge between wall and furniture; reversing does.
- Sprint = drag the stick past the pad radius (games test deflection > ~66 px while the pad
  radius can be ~52): ~1.9x the stick radius on long legs, ~0.7x when close.
- A tap is not a result. After INTERACT verify the intended effect in state (container open, key
  count, plate lit, panel, hidden) and retry from a rotated approach angle (+-0.9 rad, radius =
half-size + ~18 px toward the room centre) because `nearestInteract` can pick a nearer hide
  spot or a neighbouring container. If the retry leaves the player hidden, tap HIDE first.
- Timed puzzles: read back the per-step progress (how many plates lit); a slow walker lets a
  20 s timer expire between flame 1 and flame 3 while the log still shows three taps.
- Note panels: pause ~1 s before closing so the frame after the interaction is the read state.
- Give each puzzle kind its own fresh browser/context, and put the proof screenshot on the solved
  frame plus one mid-sequence frame.

## Darkness / lighting evidence ("real darkness" asks)

- Measure pixels, not impressions: screenshot with Playwright, decode in-page (drawImage to a 2D
  canvas + getImageData) and report room mean luminance, mean within ~90 world px of the player
  ("pool"), share of pool pixels >= 0.40 ("bright fraction"), mean beyond ~160 px ("away"),
  share of room pixels < 0.08 ("dark fraction"), max, mean RGB, and annuli means
  (0-45 / 45-100 / 100-160 / 160-260 / 260+ world px). Targets that read as "real": away mean
  ~0.10, pool ~0.50 with >= 60 % bright, annuli falling 0.70 -> 0.40 -> 0.17 -> 0.13 -> 0.10.
- Measure the states the reviewer named: run start with the base light, the light switched OFF
  through the real key/button, and ON again; assert the toggle took (`lightOnAfterOff === false`).
  If the game has no "lantern pickup", say so and map the requested state onto lamp-off.
- Gate the ambient bubble and the warm halo on the light flag as well as the cone: a toggle that
  only removes the cone leaves the pool almost unchanged and the "off" frame is not a no-light
  state (check pool mean drops 0.52 -> 0.15).

## Share card / async UI assertions

- `canvas.toBlob('image/png')` for a ~1080x1350 card takes 1-2 s: after tapping SHARE poll the
  status message until it changes, never a fixed 900 ms sleep (it reads as "Building card..."
  forever otherwise).
- Headless desktop Chromium exposes `navigator.share` / `canShare` and the returned promise never
  settles without an OS share sheet, so the status line stays at "Building card...". Delete both
  with an init script (`Object.defineProperty(navigator, 'share', {value: undefined, configurable: true})`)
  to exercise the save/download fallback, and stub them (`navigator.share = (d) => { window.__shared = {...}; return Promise.resolve(); }`)
  to prove the native path and record `files[0].name/type/size`.

## Editing probe scripts safely

- Do not build multi-line replacements inside `node -e "..."`: a `\n` inside the JS string becomes
  a real newline and the script dies with a syntax error. Use the patch tool, or rewrite the whole
  probe with write_file.
- Do not splice a probe by `indexOf` markers after earlier edits shifted them - one bad slice
  leaves the old function body under the new header and `node --check` fails at an unrelated line.
  Rewrite the file whole when a probe needs more than one structural change.
- Hooks named like `room.key` / `keys` differ (`key: room.keyTaken` vs `keys: run total`): print
  the whole `info()` object once before writing goal conditions against it.
