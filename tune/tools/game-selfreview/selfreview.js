#!/usr/bin/env node
/* game-selfreview / selfreview.js
 * Headless self-review harness for a HTML5 game folder (index.html).
 * Serves the build on 127.0.0.1 (random free port), plays it with real inputs on 5 viewports,
 * captures console/page/request errors, screenshots, pixel-variance freeze/blank detection,
 * and exercises the ad path with stub CrazyGames SDK v3 + Poki SDKs (working + failing ads).
 *
 * Usage:
 *   node selfreview.js --build <folder with index.html> --out <qa folder>
 *                      [--config selfreview.config.json] [--seconds 20]
 *
 * Writes <out>/selfreview.json + screenshots <out>/<viewport>-{title,mid,mid2,end}.png
 * Prints one summary line. Exit 0 only if every harness check passes.
 */
'use strict';

const fs = require('fs');
const path = require('path');
const http = require('http');
const zlib = require('zlib');

const HARNESS_VERSION = '1.0.0';

function loadPlaywright() {
  const cands = [];
  if (process.env.PLAYWRIGHT_CORE) cands.push(process.env.PLAYWRIGHT_CORE);
  cands.push('playwright-core');
  cands.push('C:/hermes/home/tools/playwright-mcp/node_modules/playwright-core');
  cands.push(path.join(__dirname, 'node_modules', 'playwright-core'));
  for (const c of cands) {
    try { return require(c); } catch (e) { /* try next */ }
  }
  throw new Error('playwright-core not found (looked in PLAYWRIGHT_CORE, playwright-core, C:/hermes/home/tools/playwright-mcp/node_modules)');
}

/* ---------------- args / config ---------------- */
function parseArgs(argv) {
  const a = { seconds: null, config: null, build: null, out: null };
  for (let i = 2; i < argv.length; i++) {
    const k = argv[i];
    if (k === '--build') a.build = argv[++i];
    else if (k === '--out') a.out = argv[++i];
    else if (k === '--config') a.config = argv[++i];
    else if (k === '--seconds') a.seconds = parseFloat(argv[++i]);
    else if (k === '--help' || k === '-h') a.help = true;
    else throw new Error('unknown argument ' + k);
  }
  return a;
}

const DEFAULTS = {
  entry: 'index.html',
  seconds: 20,
  ignoreErrors: [],
  startHooks: [],
  adPause: null,
  adResume: null,
  clockAdvanceMs: 0,
  adPauseWaitMs: 500,
  adPauseTimeoutMs: 6000,
  adResumeWaitMs: 1600,
  adStartDelayMs: 120,
  adDurationMs: 1400,
  frozenDiff: 0.01,
  blankVariance: 4.0,
  viewports: [
    { name: 'desktop', width: 1280, height: 720, mobile: false },
    { name: 'desktop-xl', width: 1920, height: 1080, mobile: false },
    { name: 'tablet', width: 1024, height: 768, mobile: false },
    { name: 'phone-portrait', width: 390, height: 844, mobile: true },
    { name: 'phone-landscape', width: 844, height: 390, mobile: true }
  ]
};

function loadConfig(args) {
  let fileCfg = {};
  let cfgPath = null;
  if (args.config) cfgPath = path.resolve(args.config);
  else if (fs.existsSync(path.resolve('selfreview.config.json'))) cfgPath = path.resolve('selfreview.config.json');
  if (cfgPath) {
    if (!fs.existsSync(cfgPath)) throw new Error('config not found: ' + cfgPath);
    fileCfg = JSON.parse(fs.readFileSync(cfgPath, 'utf8'));
  }
  const cfg = Object.assign({}, DEFAULTS, fileCfg);
  if (args.seconds != null && !isNaN(args.seconds)) cfg.seconds = args.seconds;
  cfg._config_path = cfgPath;
  return cfg;
}

/* ---------------- tiny static server ---------------- */
const MIME = {
  '.html': 'text/html; charset=utf-8', '.htm': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8',
  '.mjs': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8', '.json': 'application/json',
  '.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.gif': 'image/gif', '.webp': 'image/webp',
  '.svg': 'image/svg+xml', '.ico': 'image/x-icon', '.mp3': 'audio/mpeg', '.ogg': 'audio/ogg', '.wav': 'audio/wav',
  '.m4a': 'audio/mp4', '.mp4': 'video/mp4', '.webm': 'video/webm', '.woff': 'font/woff', '.woff2': 'font/woff2',
  '.ttf': 'font/ttf', '.otf': 'font/otf', '.wasm': 'application/wasm', '.map': 'application/json', '.txt': 'text/plain; charset=utf-8'
};

function startServer(root) {
  const server = http.createServer((req, res) => {
    try {
      const u = new URL(req.url, 'http://127.0.0.1');
      let rel = decodeURIComponent(u.pathname);
      if (rel.endsWith('/') || rel === '') rel += 'index.html';
      const file = path.resolve(root, '.' + rel);
      const rootAbs = path.resolve(root);
      if (file !== rootAbs && !file.startsWith(rootAbs + path.sep)) { res.statusCode = 403; return res.end('forbidden'); }
      fs.stat(file, (err, st) => {
        let f = file;
        if (!err && st.isDirectory()) f = path.join(file, 'index.html');
        fs.readFile(f, (e, data) => {
          if (e) {
            if (rel === '/favicon.ico') { res.statusCode = 204; return res.end(); }
            res.statusCode = 404; res.setHeader('Content-Type', 'text/plain'); return res.end('not found');
          }
          res.setHeader('Content-Type', MIME[path.extname(f).toLowerCase()] || 'application/octet-stream');
          res.setHeader('Cache-Control', 'no-store');
          res.end(data);
        });
      });
    } catch (e) { res.statusCode = 500; res.end('server error'); }
  });
  return new Promise((resolve, reject) => {
    server.once('error', reject);
    server.listen(0, '127.0.0.1', () => resolve({ server, port: server.address().port }));
  });
}

/* ---------------- PNG decode + pixel stats ---------------- */
function decodePng(buf) {
  if (!Buffer.isBuffer(buf) || buf.length < 8 || buf.readUInt32BE(0) !== 0x89504e47) throw new Error('not a PNG');
  let pos = 8, w = 0, h = 0, bitDepth = 0, colorType = 0;
  const idat = [];
  while (pos + 8 <= buf.length) {
    const len = buf.readUInt32BE(pos);
    const type = buf.toString('ascii', pos + 4, pos + 8);
    const data = buf.slice(pos + 8, pos + 8 + len);
    if (type === 'IHDR') {
      w = data.readUInt32BE(0); h = data.readUInt32BE(4); bitDepth = data[8]; colorType = data[9];
      if (data[12] !== 0) throw new Error('interlaced PNG unsupported');
    } else if (type === 'IDAT') idat.push(data);
    else if (type === 'IEND') break;
    pos += 12 + len;
  }
  if (bitDepth !== 8) throw new Error('unsupported PNG bit depth ' + bitDepth);
  const bppMap = { 0: 1, 2: 3, 4: 2, 6: 4 };
  const bpp = bppMap[colorType];
  if (!bpp) throw new Error('unsupported PNG color type ' + colorType);
  const raw = zlib.inflateSync(Buffer.concat(idat));
  const stride = w * bpp;
  const rgb = Buffer.alloc(w * h * 3);
  let prev = Buffer.alloc(stride);
  let p = 0;
  for (let y = 0; y < h; y++) {
    const f = raw[p++];
    const line = raw.slice(p, p + stride); p += stride;
    const cur = Buffer.alloc(stride);
    for (let x = 0; x < stride; x++) {
      const a = x >= bpp ? cur[x - bpp] : 0;
      const b = prev[x];
      const c = x >= bpp ? prev[x - bpp] : 0;
      let v = line[x];
      if (f === 1) v += a;
      else if (f === 2) v += b;
      else if (f === 3) v += (a + b) >> 1;
      else if (f === 4) {
        const pa = Math.abs(b - c), pb = Math.abs(a - c), pc = Math.abs(a + b - 2 * c);
        v += (pa <= pb && pa <= pc) ? a : (pb <= pc ? b : c);
      }
      cur[x] = v & 255;
    }
    for (let x = 0; x < w; x++) {
      const o = (y * w + x) * 3;
      if (colorType === 0 || colorType === 4) { const g = cur[x * bpp]; rgb[o] = g; rgb[o + 1] = g; rgb[o + 2] = g; }
      else { rgb[o] = cur[x * bpp]; rgb[o + 1] = cur[x * bpp + 1]; rgb[o + 2] = cur[x * bpp + 2]; }
    }
    prev = cur;
  }
  return { w, h, rgb };
}

function imageStats(pngBuf) {
  const img = decodePng(pngBuf);
  const step = img.w * img.h > 900000 ? 3 : 2;
  let n = 0, sum = 0, sum2 = 0;
  for (let y = 0; y < img.h; y += step) {
    for (let x = 0; x < img.w; x += step) {
      const o = (y * img.w + x) * 3;
      const l = 0.2126 * img.rgb[o] + 0.7152 * img.rgb[o + 1] + 0.0722 * img.rgb[o + 2];
      sum += l; sum2 += l * l; n++;
    }
  }
  const mean = n ? sum / n : 0;
  const variance = n ? Math.max(0, sum2 / n - mean * mean) : 0;
  return { img, w: img.w, h: img.h, mean: +mean.toFixed(3), variance: +variance.toFixed(3), blank: variance < 4.0 };
}

function imageDiff(a, b) {
  if (!a || !b || a.w !== b.w || a.h !== b.h) return null;
  const step = a.w * a.h > 900000 ? 3 : 2;
  let n = 0, sum = 0;
  for (let y = 0; y < a.h; y += step) {
    for (let x = 0; x < a.w; x += step) {
      const o = (y * a.w + x) * 3;
      const la = 0.2126 * a.rgb[o] + 0.7152 * a.rgb[o + 1] + 0.0722 * a.rgb[o + 2];
      const lb = 0.2126 * b.rgb[o] + 0.7152 * b.rgb[o + 1] + 0.0722 * b.rgb[o + 2];
      sum += Math.abs(la - lb); n++;
    }
  }
  return n ? +(sum / n).toFixed(4) : 0;
}

/* ---------------- init scripts injected into every page ---------------- */
const AUDIO_PROBE_SCRIPT = `(function () {
  try {
    var probe = { ctxs: [], masters: [] };
    window.__srAudioProbe = probe;
    var Orig = window.AudioContext || window.webkitAudioContext;
    if (Orig) {
      try {
        if (Orig.prototype && Orig.prototype.createGain && !Orig.prototype.__srPatched) {
          var origCG = Orig.prototype.createGain;
          Orig.prototype.createGain = function () {
            var g = origCG.apply(this, arguments);
            try {
              var origConn = g.connect.bind(g);
              g.connect = function (dest) {
                try { if (dest && g.context && dest === g.context.destination && probe.masters.indexOf(g) < 0) probe.masters.push(g); } catch (e) {}
                return origConn.apply(null, arguments);
              };
            } catch (e) {}
            return g;
          };
          Orig.prototype.__srPatched = true;
        }
      } catch (e) {}
      try {
        var Wrapped = function () {
          var c = Reflect.construct(Orig, arguments, Orig);
          probe.ctxs.push(c);
          return c;
        };
        Wrapped.prototype = Orig.prototype;
        try { Object.setPrototypeOf(Wrapped, Orig); } catch (e) {}
        window.AudioContext = Wrapped;
        if (window.webkitAudioContext) window.webkitAudioContext = Wrapped;
      } catch (e) {}
    }
    window.__srAudioState = function () {
      var out = { available: false, muted: false, signals: [], detail: {} };
      var howlerCtx = null;
      try { if (window.Howler && window.Howler.ctx) howlerCtx = window.Howler.ctx; } catch (e) {}
      // application contexts / destination-connected gains (Howler keeps its own context + master gain)
      var appCtxs = [], ctxStates = [], gains = [];
      for (var i = 0; i < probe.ctxs.length; i++) {
        if (probe.ctxs[i] === howlerCtx) continue;
        appCtxs.push(probe.ctxs[i]);
        try { ctxStates.push(probe.ctxs[i].state); } catch (e) { ctxStates.push('error'); }
      }
      for (var j = 0; j < probe.masters.length; j++) {
        if (howlerCtx && probe.masters[j].context === howlerCtx) continue;
        try { gains.push(probe.masters[j].gain.value); } catch (e) { gains.push(null); }
      }
      out.detail.ctxStates = ctxStates;
      out.detail.masterGains = gains;
      var howler = null, howlerState = null;
      try {
        if (window.Howler) {
          howler = {
            muted: !!window.Howler._muted,
            volume: (typeof window.Howler.volume === 'function') ? window.Howler.volume() : null,
            masterGain: (window.Howler.masterGain && window.Howler.masterGain.gain) ? window.Howler.masterGain.gain.value : null
          };
          if (howlerCtx) howlerState = howlerCtx.state;
        }
      } catch (e) { howler = { error: String(e) }; }
      out.detail.howler = howler;
      out.detail.howlerCtxState = howlerState;
      var media = [];
      try {
        var els = document.querySelectorAll('audio,video');
        for (var k = 0; k < els.length; k++) {
          var m = els[k];
          media.push({ paused: !!m.paused, muted: !!m.muted, volume: m.volume, ended: !!m.ended });
        }
      } catch (e) {}
      out.detail.media = media;
      out.available = appCtxs.length > 0 || !!howler || media.length > 0;
      if (ctxStates.length && ctxStates.every(function (s) { return s === 'suspended' || s === 'closed'; })) out.signals.push('all app AudioContexts suspended/closed');
      if (gains.length && gains.every(function (v) { return v === null || v <= 0.01; })) out.signals.push('all app destination-connected master gains <= 0.01');
      if (howler && (howler.muted || howler.volume === 0 || (howler.masterGain !== null && typeof howler.masterGain === 'number' && howler.masterGain <= 0.01))) out.signals.push('Howler muted/volume 0');
      if (howler && howlerState && (howlerState === 'suspended' || howlerState === 'closed')) out.signals.push('Howler AudioContext suspended/closed');
      if (media.length && media.every(function (m) { return m.paused || m.muted || m.volume <= 0.001; })) out.signals.push('all media elements paused/muted');
      out.muted = out.signals.length > 0;
      return out;
    };
  } catch (e) {}
})();`;

const DATE_SHIFT_SCRIPT = `(function () {
  try {
    var offset = 0;
    var realNow = Date.now.bind(Date);
    window.__srAdvanceClock = function (ms) { offset += (+ms || 0); return offset; };
    Date.now = function () { return realNow() + offset; };
  } catch (e) {}
})();`;

function adStubScript(opts) {
  const mode = JSON.stringify(opts.mode || 'ok');
  const startDelay = Math.max(0, +opts.startDelayMs || 120);
  const duration = Math.max(50, +opts.durationMs || 1400);
  return `(function () {
  try {
    var MODE = ${mode};
    var START_DELAY = ${startDelay};
    var DURATION = ${duration};
    window.__srAds = { mode: MODE, active: false, log: [] };
    function audio() {
      try { return window.__srAudioState ? window.__srAudioState() : { available: false, muted: null, signals: ['no audio probe'], detail: {} }; }
      catch (e) { return { available: false, muted: null, signals: ['audio probe error'], detail: { error: String(e) } }; }
    }
    function rec(sdk, type, extra) {
      var e = { t: Date.now(), type: type, sdk: sdk };
      if (extra) for (var k in extra) if (Object.prototype.hasOwnProperty.call(extra, k)) e[k] = extra[k];
      try { window.__srAds.log.push(e); if (window.__srAds.log.length > 600) window.__srAds.log.shift(); } catch (err) {}
      return e;
    }
    /* ---- CrazyGames HTML5 SDK v3 shaped stub ---- */
    var CG = window.CrazyGames = window.CrazyGames || {};
    CG.SDK = {
      environment: 'crazygames',
      init: function () { rec('crazygames', 'init'); return Promise.resolve(); },
      game: {
        gameplayStart: function () { rec('crazygames', 'gameplayStart'); },
        gameplayStop: function () { rec('crazygames', 'gameplayStop'); },
        loadingStart: function () { rec('crazygames', 'loadingStart'); },
        loadingStop: function () { rec('crazygames', 'loadingStop'); },
        sdkGameLoadingStart: function () { rec('crazygames', 'loadingStart'); },
        sdkGameLoadingStop: function () { rec('crazygames', 'loadingStop'); },
        happytime: function () { rec('crazygames', 'happytime'); }
      },
      ad: {
        requestAd: function (type, callbacks) {
          callbacks = callbacks || {};
          rec('crazygames', 'requestAd', { adType: type, audio: audio() });
          if (MODE === 'fail') {
            rec('crazygames', 'requestAdThrew', { adType: type });
            throw new Error('selfreview stub: requestAd threw (ad failure mode)');
          }
          window.__srAds.active = true;
          return new Promise(function (resolve) {
            setTimeout(function () {
              rec('crazygames', 'adStarted', { adType: type });
              try { if (typeof callbacks.adStarted === 'function') callbacks.adStarted(); } catch (e) {}
            }, START_DELAY);
            setTimeout(function () {
              window.__srAds.active = false;
              rec('crazygames', 'adFinished', { adType: type, audio: audio() });
              try { if (typeof callbacks.adFinished === 'function') callbacks.adFinished(); } catch (e) {}
              resolve();
            }, START_DELAY + DURATION);
          });
        },
        hasAdblock: function () { return Promise.resolve(false); },
        addAdEventListener: function () {},
        removeAdEventListener: function () {}
      },
      user: { isUserAccountAvailable: false, getUser: function () { return Promise.resolve(null); }, showLogin: function () { return Promise.resolve(); } },
      data: { clear: function () {} }
    };
    /* ---- Poki SDK shaped stub ---- */
    window.PokiSDK = {
      init: function () { rec('poki', 'init'); return Promise.resolve(); },
      gameplayStart: function () { rec('poki', 'gameplayStart'); },
      gameplayStop: function () { rec('poki', 'gameplayStop'); },
      gameLoadingStart: function () { rec('poki', 'loadingStart'); },
      gameLoadingFinished: function () { rec('poki', 'loadingStop'); },
      happyTime: function () { rec('poki', 'happytime'); },
      setDebug: function () {},
      setGameLoadingProgress: function () {},
      commercialBreak: function () {
        rec('poki', 'commercialBreak', { audio: audio() });
        if (MODE === 'fail') {
          rec('poki', 'commercialBreakRejected');
          return Promise.reject(new Error('selfreview stub: commercialBreak rejected (ad failure mode)'));
        }
        window.__srAds.active = true;
        return new Promise(function (resolve) {
          setTimeout(function () {
            window.__srAds.active = false;
            rec('poki', 'adFinished', { audio: audio() });
            resolve();
          }, DURATION);
        });
      },
      rewardedBreak: function () {
        rec('poki', 'rewardedBreak', { audio: audio() });
        if (MODE === 'fail') {
          rec('poki', 'rewardedBreakRejected');
          return Promise.reject(new Error('selfreview stub: rewardedBreak rejected (ad failure mode)'));
        }
        window.__srAds.active = true;
        return new Promise(function (resolve) {
          setTimeout(function () {
            window.__srAds.active = false;
            rec('poki', 'adFinished', { audio: audio() });
            resolve(true);
          }, DURATION);
        });
      }
    };
  } catch (e) {}
})();`;
}

/* ---------------- small utils ---------------- */
const sleep = ms => new Promise(r => setTimeout(r, ms));

function makeErrorFilter(cfg) {
  const res = (cfg.ignoreErrors || []).map(s => { try { return new RegExp(s); } catch (e) { return null; } }).filter(Boolean);
  return text => res.some(r => r.test(text));
}

function attachErrorCollectors(page, cfg) {
  const ignored = makeErrorFilter(cfg);
  const errs = { console_errors: [], page_errors: [], failed_requests: [] };
  page.on('console', m => {
    if (m.type() !== 'error') return;
    const t = m.text();
    if (!ignored(t)) errs.console_errors.push(String(t).slice(0, 500));
  });
  page.on('pageerror', e => {
    const t = String((e && e.stack) || e);
    if (!ignored(t)) errs.page_errors.push(t.slice(0, 800));
  });
  page.on('requestfailed', r => {
    const u = r.url();
    if (ignored(u)) return;
    const why = (r.failure() && r.failure().errorText) || 'failed';
    errs.failed_requests.push(u + ' (' + why + ')');
  });
  page.on('response', r => {
    if (r.status() >= 400 && !ignored(r.url())) errs.failed_requests.push('HTTP ' + r.status() + ' ' + r.url());
  });
  return errs;
}

async function getState(page) {
  try { return await page.evaluate(() => { try { return window.__game && typeof window.__game === 'object' ? (window.__game.state === undefined ? null : window.__game.state) : undefined; } catch (e) { return undefined; } }); }
  catch (e) { return undefined; }
}

const TITLE_STATES = ['title', 'menu', 'mainmenu', 'main-menu', 'start', 'splash', 'home'];

/* ---------------- start / play helpers ---------------- */
async function startGame(page, cfg, mobile) {
  const vp = page.viewportSize();
  const cx = Math.round(vp.width / 2), cy = Math.round(vp.height / 2);
  const attempts = [];
  const s0 = await getState(page);
  const titleShot = await page.screenshot();
  await page.keyboard.press('Space'); attempts.push('key:Space'); await sleep(300);
  await page.keyboard.press('Enter'); attempts.push('key:Enter'); await sleep(300);
  await page.mouse.click(cx, cy); attempts.push('click:center'); await sleep(300);
  if (mobile) { try { await page.touchscreen.tap(cx, cy); attempts.push('tap:center'); await sleep(300); } catch (e) { attempts.push('tap:center:error'); } }
  if (Array.isArray(cfg.startHooks)) {
    for (const h of cfg.startHooks) {
      try { const r = await page.evaluate(h); attempts.push('hook:' + JSON.stringify(r === undefined ? null : r)); }
      catch (e) { attempts.push('hook-error:' + e.message); }
      await sleep(250);
    }
  }
  await sleep(400);
  const s1 = await getState(page);
  const afterShot = await page.screenshot();
  let started;
  if (typeof s1 === 'string' && s1.length) {
    const low = s1.toLowerCase();
    started = (s1 !== s0) || !TITLE_STATES.includes(low);
  } else {
    try { started = imageDiff(decodePng(titleShot), decodePng(afterShot)) > 0.2; } catch (e) { started = true; }
  }
  return { attempts, state_before: s0 === undefined ? null : s0, state_after: s1 === undefined ? null : s1, started: !!started };
}

const RANDOM_KEYS = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown', ' ', 'a', 'd', 'w', 's', 'Enter', '1', '2', '3'];

async function randomInput(page, mobile) {
  const vp = page.viewportSize();
  const r = Math.random();
  if (r < 0.55) {
    const k = RANDOM_KEYS[Math.floor(Math.random() * RANDOM_KEYS.length)];
    await page.keyboard.down(k);
    await sleep(35 + Math.random() * 110);
    await page.keyboard.up(k);
  } else if (mobile && r < 0.85) {
    const x = Math.round(vp.width * (0.08 + Math.random() * 0.84));
    const y = Math.round(vp.height * (0.08 + Math.random() * 0.84));
    await page.touchscreen.tap(x, y);
  } else {
    const x = Math.round(vp.width * (0.08 + Math.random() * 0.84));
    const y = Math.round(vp.height * (0.08 + Math.random() * 0.84));
    await page.mouse.click(x, y);
  }
}

async function playFor(page, totalMs, mobile, opts) {
  const opts2 = opts || {};
  const onCheckpoint = opts2.onCheckpoint || null;
  const t0 = Date.now();
  let inputs = 0, checkpoints = 0;
  const cpInterval = opts2.checkpointMs || Math.max(1500, Math.floor(totalMs / 4));
  let nextCp = t0 + cpInterval;
  while (Date.now() - t0 < totalMs) {
    await randomInput(page, mobile);
    inputs++;
    // keep the game moving past cards / over screens
    if (inputs % 7 === 0) { await page.keyboard.press(Math.random() < 0.5 ? 'Enter' : 'Space'); }
    await sleep(25 + Math.random() * 70);
    if (onCheckpoint && Date.now() >= nextCp) {
      nextCp = Date.now() + cpInterval;
      checkpoints++;
      try { await onCheckpoint(checkpoints); } catch (e) { /* checkpoint errors are non-fatal */ }
    }
  }
  return { inputs, checkpoints };
}

async function sampleFrames(page, mobile, frozenDiff) {
  // two shots separated by real input so turn-based games get a chance to animate
  const b1 = await page.screenshot();
  await randomInput(page, mobile);
  await sleep(120);
  await randomInput(page, mobile);
  await sleep(220);
  const b2 = await page.screenshot();
  const s1 = imageStats(b1), s2 = imageStats(b2);
  const d = imageDiff(s1.img, s2.img);
  return { b1, b2, stats1: s1, stats2: s2, diff: d === null ? 0 : d, changed: d !== null && d >= frozenDiff };
}

/* ---------------- viewport run ---------------- */
async function runViewport(browser, baseUrl, cfg, vp, outDir) {
  const mobile = !!vp.mobile;
  const context = await browser.newContext({
    viewport: { width: vp.width, height: vp.height },
    screen: { width: vp.width, height: vp.height },
    isMobile: mobile,
    hasTouch: mobile,
    deviceScaleFactor: mobile ? 2 : 1
  });
  await context.addInitScript(AUDIO_PROBE_SCRIPT);
  await context.addInitScript(DATE_SHIFT_SCRIPT);
  await context.addInitScript(adStubScript({ mode: 'ok', startDelayMs: cfg.adStartDelayMs, durationMs: cfg.adDurationMs }));
  const page = await context.newPage();
  const errs = attachErrorCollectors(page, cfg);
  const screenshots = [];
  const notes = [];
  const result = {
    name: vp.name, w: vp.width, h: vp.height, ok: false,
    console_errors: [], page_errors: [], failed_requests: [],
    frozen: false, blank: false, screenshots: [], started: false,
    state_after_start: null, notes: []
  };
  try {
    await page.goto(baseUrl, { waitUntil: 'load', timeout: 30000 });
    await sleep(1200);
    // title shot
    const titleBuf = await page.screenshot({ path: path.join(outDir, vp.name + '-title.png') });
    screenshots.push(vp.name + '-title.png');
    let titleStats = null;
    try { titleStats = imageStats(titleBuf); } catch (e) { notes.push('title png decode failed: ' + e.message); }

    // start
    const st = await startGame(page, cfg, mobile);
    result.started = st.started;
    result.state_after_start = st.state_after;
    result.notes.push('start attempts: ' + st.attempts.join(', ') + ' | state ' + JSON.stringify(st.state_before) + ' -> ' + JSON.stringify(st.state_after));
    if (!st.started) notes.push('game did not leave the title/menu state after generic start inputs and hooks');

    // play with checkpoints
    const samples = [];
    let midBuf = null, mid2Buf = null;
    const totalMs = Math.max(1000, Math.round(cfg.seconds * 1000));
    const cpInterval = Math.max(1200, Math.floor(totalMs / 4));
    let nextCp = Date.now() + Math.min(cpInterval, 1500);
    const playRes = await playFor(page, totalMs, mobile, {
      checkpointMs: cpInterval,
      onCheckpoint: async (n) => {
        const s = await sampleFrames(page, mobile, cfg.frozenDiff);
        samples.push({ ok: true, diff: s.diff, changed: s.changed, var1: s.stats1.variance, var2: s.stats2.variance, mean1: s.stats1.mean });
        if (n === 2) { midBuf = s.b1; mid2Buf = s.b2; }
      }
    });
    // ensure we have a mid sample even if checkpoints were odd
    if (!midBuf) {
      const s = await sampleFrames(page, mobile, cfg.frozenDiff);
      samples.push({ ok: true, diff: s.diff, changed: s.changed, var1: s.stats1.variance, var2: s.stats2.variance, mean1: s.stats1.mean });
      midBuf = s.b1; mid2Buf = s.b2;
    }
    if (midBuf) { fs.writeFileSync(path.join(outDir, vp.name + '-mid.png'), midBuf); screenshots.push(vp.name + '-mid.png'); }
    if (mid2Buf) { fs.writeFileSync(path.join(outDir, vp.name + '-mid2.png'), mid2Buf); screenshots.push(vp.name + '-mid2.png'); }

    // end/pause shot
    try { await page.keyboard.press('Escape'); await sleep(250); } catch (e) {}
    const endBuf = await page.screenshot({ path: path.join(outDir, vp.name + '-end.png') });
    screenshots.push(vp.name + '-end.png');
    let endStats = null;
    try { endStats = imageStats(endBuf); } catch (e) { notes.push('end png decode failed: ' + e.message); }

    // pixel analysis
    const maxDiff = samples.length ? Math.max.apply(null, samples.map(s => s.diff)) : 0;
    const maxVar = samples.length ? Math.max.apply(null, samples.map(s => Math.max(s.var1, s.var2))) : 0;
    result.frozen = samples.length > 0 && samples.every(s => s.diff < cfg.frozenDiff);
    const playVar = samples.length > 0 ? maxVar : (endStats ? endStats.variance : 0);
    result.blank = playVar < cfg.blankVariance;
    if (result.frozen) notes.push('frames never changed during play (max pixel diff ' + maxDiff + ' < ' + cfg.frozenDiff + ')');
    if (result.blank) notes.push('canvas/screen looks blank (max luminance variance ' + maxVar + ' < ' + cfg.blankVariance + ')');
    result.pixel = {
      title: titleStats ? { mean: titleStats.mean, variance: titleStats.variance } : null,
      end: endStats ? { mean: endStats.mean, variance: endStats.variance } : null,
      play_samples: samples.map(s => ({ diff: s.diff, variance: s.var1 })),
      max_frame_diff: maxDiff, max_variance: +maxVar.toFixed(3)
    };
    result.inputs = playRes.inputs;
    result.state_at_end = await getState(page);
    result.screenshots = screenshots;
  } catch (e) {
    result.notes.push('viewport run error: ' + (e && e.stack || e));
  }
  result.console_errors = errs.console_errors;
  result.page_errors = errs.page_errors;
  result.failed_requests = errs.failed_requests;
  result.notes = result.notes.concat(notes);
  result.ok = result.started && !result.frozen && !result.blank &&
    result.console_errors.length === 0 && result.page_errors.length === 0 && result.failed_requests.length === 0 && screenshots.length >= 3;
  await context.close().catch(() => {});
  return result;
}

/* ---------------- ad phase helpers ---------------- */
async function triggerAdPause(page, cfg) {
  if (cfg.adPause) {
    try { const r = await page.evaluate(cfg.adPause); return { method: 'config.adPause', result: r === undefined ? null : r }; }
    catch (e) { return { method: 'config.adPause', error: e.message }; }
  }
  try {
    const r = await page.evaluate(() => {
      try {
        var g = window.__game;
        if (g && typeof g.die === 'function') { g.die(); return 'game.die'; }
        if (g && typeof g.pauseToggle === 'function') { g.pauseToggle(); return 'game.pauseToggle'; }
      } catch (e) { return 'error:' + e; }
      return null;
    });
    if (r) return { method: r };
  } catch (e) { /* fall through */ }
  await page.keyboard.press('Escape');
  return { method: 'key:Escape' };
}

async function triggerAdResume(page, cfg, mobile) {
  if (cfg.adResume) {
    try { const r = await page.evaluate(cfg.adResume); return { method: 'config.adResume', result: r === undefined ? null : r }; }
    catch (e) { return { method: 'config.adResume', error: e.message }; }
  }
  try {
    const r = await page.evaluate(() => {
      try {
        var g = window.__game;
        if (g && typeof g.oneMore === 'function') { g.oneMore(); return 'game.oneMore'; }
      } catch (e) { return 'error:' + e; }
      var re = /one more|retry|play again|continue|resume|watch ad|next/i;
      var els = Array.prototype.slice.call(document.querySelectorAll('button,[role=button],a,div,span'));
      for (var i = els.length - 1; i >= 0; i--) {
        var el = els[i], t = (el.textContent || '').trim();
        if (!t || t.length > 40 || !re.test(t)) continue;
        var r = el.getBoundingClientRect();
        if (r.width < 4 || r.height < 4) continue;
        var cs = getComputedStyle(el);
        if (cs.display === 'none' || cs.visibility === 'hidden' || parseFloat(cs.opacity) === 0) continue;
        el.click();
        return 'click:' + t;
      }
      return null;
    });
    if (r) return { method: r };
  } catch (e) { /* fall through */ }
  await page.keyboard.press('Enter');
  const vp = page.viewportSize();
  await page.mouse.click(Math.round(vp.width / 2), Math.round(vp.height / 2));
  return { method: 'key:Enter+click:center' };
}

const AD_REQUEST_TYPES = ['requestAd', 'commercialBreak', 'rewardedBreak'];

async function waitForAdEvent(page, pred, timeoutMs) {
  const t0 = Date.now();
  let log = [];
  while (Date.now() - t0 < timeoutMs) {
    log = await page.evaluate(() => (window.__srAds && window.__srAds.log) ? window.__srAds.log.slice() : []);
    if (log.some(pred)) return { found: true, log };
    await sleep(100);
  }
  return { found: false, log };
}

function analyzeBreakLog(log, reqAudioAtRequest) {
  const idxReq = log.findIndex(e => AD_REQUEST_TYPES.includes(e.type));
  const out = { requested: idxReq >= 0, stop_before: false, start_after: false, audio_muted: false, details: {} };
  if (idxReq < 0) return out;
  const req = log[idxReq];
  const before = log.slice(0, idxReq);
  let lastGp = null;
  for (let i = before.length - 1; i >= 0; i--) {
    if (before[i].type === 'gameplayStop' || before[i].type === 'gameplayStart') { lastGp = before[i]; break; }
  }
  out.stop_before = !!lastGp && lastGp.type === 'gameplayStop';
  const after = log.slice(idxReq + 1);
  const idxFin = after.findIndex(e => e.type === 'adFinished');
  out.finished = idxFin >= 0;
  out.start_after = after.some((e, i) => e.type === 'gameplayStart' && (idxFin < 0 || i > idxFin));
  const audio = req.audio || reqAudioAtRequest || {};
  out.audio_available = audio.available !== false;
  out.audio_muted = !!audio.muted || audio.available === false;
  out.details = {
    request_type: req.type, request_sdk: req.sdk, ad_type: req.adType || null,
    last_gameplay_event_before_request: lastGp ? lastGp.type : null,
    ad_finished: out.finished,
    gameplay_start_after_ad: out.start_after,
    audio_at_request: audio,
    event_order: log.map(e => e.type + (e.adType ? '(' + e.adType + ')' : ''))
  };
  return out;
}

async function runAdsWorking(browser, baseUrl, cfg, outDir) {
  const detail = { ok: false, screenshots: [], steps: {} };
  const context = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1 });
  await context.addInitScript(AUDIO_PROBE_SCRIPT);
  await context.addInitScript(DATE_SHIFT_SCRIPT);
  await context.addInitScript(adStubScript({ mode: 'ok', startDelayMs: cfg.adStartDelayMs, durationMs: cfg.adDurationMs }));
  const page = await context.newPage();
  const errs = attachErrorCollectors(page, cfg);
  try {
    await page.goto(baseUrl, { waitUntil: 'load', timeout: 30000 });
    await sleep(1200);
    await startGame(page, cfg, false);
    await playFor(page, 1400, false, { checkpointMs: 6000 });
    detail.steps.state_before_pause = await getState(page);
    detail.steps.audio_before_pause = await page.evaluate(() => window.__srAudioState());

    const pauseInfo = await triggerAdPause(page, cfg);
    detail.steps.pause = pauseInfo;
    await sleep(cfg.adPauseWaitMs);
    detail.steps.state_at_pause = await getState(page);
    detail.steps.audio_at_pause = await page.evaluate(() => window.__srAudioState());

    if (cfg.clockAdvanceMs) {
      detail.steps.clock_advance_ms = await page.evaluate(ms => window.__srAdvanceClock(ms), cfg.clockAdvanceMs);
    }
    const resumeInfo = await triggerAdResume(page, cfg, false);
    detail.steps.resume = resumeInfo;

    const waited = await waitForAdEvent(page, e => AD_REQUEST_TYPES.includes(e.type), cfg.adPauseTimeoutMs);
    detail.steps.ad_request_seen = waited.found;
    let during = null;
    if (waited.found) {
      await sleep(Math.min(500, Math.max(150, cfg.adStartDelayMs + 150)));
      during = await page.evaluate(() => window.__srAudioState());
      detail.steps.audio_during_ad = during;
      try {
        await page.screenshot({ path: path.join(outDir, 'adbreak-during.png') });
        detail.screenshots.push('adbreak-during.png');
      } catch (e) {}
      await waitForAdEvent(page, e => e.type === 'adFinished', cfg.adDurationMs + 4000);
    }
    await sleep(cfg.adResumeWaitMs);
    const log = await page.evaluate(() => (window.__srAds && window.__srAds.log) ? window.__srAds.log.slice() : []);
    detail.steps.state_after_ad = await getState(page);
    const analysis = analyzeBreakLog(log);
    const duringMuted = !during || during.available === false || !!during.muted;
    // frames after the ad should still move (game resumed)
    const after = await sampleFrames(page, false, cfg.frozenDiff);
    detail.steps.game_running_after_ad = after.changed;
    detail.log = analysis.details.event_order || [];
    detail.analysis = Object.assign({
      requested: analysis.requested, stop_before: analysis.stop_before, finished: analysis.finished,
      start_after: analysis.start_after, audio_muted: analysis.audio_muted, audio_available: analysis.audio_available,
      during_ad_muted: duringMuted
    });
    detail.request_detail = analysis.details;
    detail.errors = { console_errors: errs.console_errors, page_errors: errs.page_errors, failed_requests: errs.failed_requests };
    detail.ok = !!(analysis.requested && analysis.stop_before && analysis.finished && analysis.start_after && analysis.audio_muted && duringMuted && after.changed);
    if (!detail.ok) {
      const why = [];
      if (!analysis.requested) why.push('no ad break was requested at the pause');
      if (analysis.requested && !analysis.stop_before) why.push('gameplayStop did not come before the ad request');
      if (analysis.requested && !analysis.finished) why.push('ad never finished');
      if (analysis.requested && !analysis.start_after) why.push('gameplayStart did not come after the ad');
      if (analysis.requested && !analysis.audio_muted) why.push('audio was not muted when the ad was requested');
      if (analysis.requested && !duringMuted) why.push('audio was not muted during the ad');
      if (!after.changed) why.push('game did not resume animating after the ad');
      detail.why = why;
    }
  } catch (e) {
    detail.error = String(e && e.stack || e);
  }
  await context.close().catch(() => {});
  return detail;
}

async function runAdsFailing(browser, baseUrl, cfg, outDir) {
  const detail = { ok: false, screenshots: [], steps: {} };
  const context = await browser.newContext({ viewport: { width: 1280, height: 720 }, deviceScaleFactor: 1 });
  await context.addInitScript(AUDIO_PROBE_SCRIPT);
  await context.addInitScript(DATE_SHIFT_SCRIPT);
  await context.addInitScript(adStubScript({ mode: 'fail', startDelayMs: cfg.adStartDelayMs, durationMs: cfg.adDurationMs }));
  const page = await context.newPage();
  const errs = attachErrorCollectors(page, cfg);
  try {
    await page.goto(baseUrl, { waitUntil: 'load', timeout: 30000 });
    await sleep(1200);
    await startGame(page, cfg, false);
    await playFor(page, 1400, false, { checkpointMs: 6000 });
    detail.steps.state_before_pause = await getState(page);

    const pauseInfo = await triggerAdPause(page, cfg);
    detail.steps.pause = pauseInfo;
    await sleep(cfg.adPauseWaitMs);
    if (cfg.clockAdvanceMs) detail.steps.clock_advance_ms = await page.evaluate(ms => window.__srAdvanceClock(ms), cfg.clockAdvanceMs);
    const errCountBefore = errs.page_errors.length;
    const resumeInfo = await triggerAdResume(page, cfg, false);
    detail.steps.resume = resumeInfo;

    const waited = await waitForAdEvent(page, e => AD_REQUEST_TYPES.includes(e.type), cfg.adPauseTimeoutMs);
    detail.steps.ad_call_attempted = waited.found;
    detail.steps.state_after_ad_fail = await getState(page);

    // did the game survive? frames must keep changing and no uncaught errors
    await sleep(500);
    const s1 = await sampleFrames(page, false, cfg.frozenDiff);
    fs.writeFileSync(path.join(outDir, 'adfail-1.png'), s1.b1);
    fs.writeFileSync(path.join(outDir, 'adfail-2.png'), s1.b2);
    detail.screenshots.push('adfail-1.png', 'adfail-2.png');
    // try to keep playing / continue after the failed ad
    await page.keyboard.press('Enter'); await sleep(120);
    await randomInput(page, false); await sleep(200);
    const s2 = await sampleFrames(page, false, cfg.frozenDiff);
    const framesChanged = s1.changed || s2.changed;
    const maxDiff = Math.max(s1.diff, s2.diff);
    let adActiveLeft = null;
    try { adActiveLeft = await page.evaluate(() => (window.PortalAds && typeof window.PortalAds.isAdActive === 'function') ? !!window.PortalAds.isAdActive() : ((window.__srAds && window.__srAds.active) ? true : null)); } catch (e) {}
    const stateAfter = await getState(page);
    const log = await page.evaluate(() => (window.__srAds && window.__srAds.log) ? window.__srAds.log.slice() : []);
    const newPageErrors = errs.page_errors.slice(errCountBefore);
    detail.log = log.map(e => e.type + (e.adType ? '(' + e.adType + ')' : ''));
    detail.analysis = {
      ad_call_attempted: waited.found,
      frames_changed: framesChanged,
      frames_changed_before_input: s1.changed,
      frames_changed_after_input: s2.changed,
      max_frame_diff: maxDiff,
      uncaught_errors_after_fail: newPageErrors,
      ad_active_left_over: adActiveLeft,
      state_right_after_fail: detail.steps.state_after_ad_fail === undefined ? null : detail.steps.state_after_ad_fail,
      state_at_end: stateAfter === undefined ? null : stateAfter
    };
    detail.errors = { console_errors: errs.console_errors, page_errors: errs.page_errors, failed_requests: errs.failed_requests };
    const continued = framesChanged && newPageErrors.length === 0 && adActiveLeft !== true;
    detail.ok = !!(waited.found && continued);
    if (!detail.ok) {
      const why = [];
      if (!waited.found) why.push('no ad call was attempted when the ad failed');
      if (!framesChanged) why.push('game froze after the ad failure (frames stopped changing)');
      if (newPageErrors.length) why.push('uncaught page error after ad failure: ' + newPageErrors[0].slice(0, 200));
      if (adActiveLeft === true) why.push('ad-active flag stayed stuck true after ad failure');
      detail.why = why;
    }
  } catch (e) {
    detail.error = String(e && e.stack || e);
  }
  await context.close().catch(() => {});
  return detail;
}

/* ---------------- main ---------------- */
async function main() {
  const args = parseArgs(process.argv);
  if (args.help || !args.build || !args.out) {
    console.log('Usage: node selfreview.js --build <folder with index.html> --out <qa folder> [--config selfreview.config.json] [--seconds 20]');
    process.exit(args.help ? 0 : 2);
  }
  const buildDir = path.resolve(args.build);
  const outDir = path.resolve(args.out);
  if (!fs.existsSync(path.join(buildDir, 'index.html'))) throw new Error('no index.html in build folder: ' + buildDir);
  fs.mkdirSync(outDir, { recursive: true });
  const cfg = loadConfig(args);
  const pw = loadPlaywright();
  const { server, port } = await startServer(buildDir);
  const baseUrl = 'http://127.0.0.1:' + port + '/' + cfg.entry.replace(/^\/+/, '');
  const startedAt = new Date().toISOString();
  let browser = null;
  const report = {
    schema: 'game-selfreview/1', harness_version: HARNESS_VERSION,
    build: buildDir, url: baseUrl, at: startedAt, seconds: cfg.seconds,
    config: cfg._config_path,
    viewports: [], viewports_passed: 0, console_errors: 0,
    error_breakdown: { console: 0, page: 0, failed_request: 0 },
    ads: { break_ok: false, fail_ok: false, details: {} },
    vision: [], vision_checked: 0, vision_fail: 0
  };
  let exitCode = 1;
  try {
    const launchOpts = { headless: true };
    // prefer the system Edge when the bundled Chromium is absent; allow env override
    if (process.env.SELFREVIEW_CHANNEL) launchOpts.channel = process.env.SELFREVIEW_CHANNEL;
    else launchOpts.channel = 'msedge';
    try { browser = await pw.chromium.launch(launchOpts); }
    catch (e) {
      // retry with default bundled chromium if Edge channel is unavailable
      browser = await pw.chromium.launch({ headless: true });
    }
    for (const vp of cfg.viewports) {
      const res = await runViewport(browser, baseUrl, cfg, vp, outDir);
      report.viewports.push(res);
      if (res.ok) report.viewports_passed++;
    }
    report.error_breakdown.console = report.viewports.reduce((a, v) => a + v.console_errors.length, 0);
    report.error_breakdown.page = report.viewports.reduce((a, v) => a + v.page_errors.length, 0);
    report.error_breakdown.failed_request = report.viewports.reduce((a, v) => a + v.failed_requests.length, 0);
    report.console_errors = report.error_breakdown.console + report.error_breakdown.page + report.error_breakdown.failed_request;

    const adBreak = await runAdsWorking(browser, baseUrl, cfg, outDir);
    const adFail = await runAdsFailing(browser, baseUrl, cfg, outDir);
    report.ads = {
      break_ok: !!adBreak.ok, fail_ok: !!adFail.ok,
      details: { working: adBreak, failing: adFail }
    };
    const reasons = [];
    if (report.viewports_passed < cfg.viewports.length) reasons.push('viewports_passed=' + report.viewports_passed + '/' + cfg.viewports.length);
    if (report.console_errors !== 0) reasons.push('console_errors=' + report.console_errors);
    if (!report.ads.break_ok) reasons.push('ad_break_ok=false');
    if (!report.ads.fail_ok) reasons.push('ad_fail_ok=false');
    report.pass = reasons.length === 0;
    report.fail_reasons = reasons;
    exitCode = report.pass ? 0 : 1;
  } catch (e) {
    report.error = String(e && e.stack || e);
    report.pass = false;
    console.error('selfreview error: ' + (e && e.stack || e));
  } finally {
    try { fs.writeFileSync(path.join(outDir, 'selfreview.json'), JSON.stringify(report, null, 2)); } catch (e) {}
    if (browser) await browser.close().catch(() => {});
    await new Promise(r => server.close(r));
  }
  const line = 'SELFREVIEW ' + (report.pass ? 'PASS' : 'FAIL') +
    ' viewports=' + report.viewports_passed + '/' + report.viewports.length +
    ' console_errors=' + report.console_errors +
    ' ad_break=' + (report.ads.break_ok ? 'ok' : 'FAIL') +
    ' ad_fail=' + (report.ads.fail_ok ? 'ok' : 'FAIL') +
    (report.pass ? '' : ' reasons=[' + (report.fail_reasons || ['error']).join('; ') + ']') +
    ' -> ' + path.join(outDir, 'selfreview.json');
  console.log(line);
  process.exit(exitCode);
}

main().catch(e => { console.error('fatal: ' + (e && e.stack || e)); process.exit(2); });
