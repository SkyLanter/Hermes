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
