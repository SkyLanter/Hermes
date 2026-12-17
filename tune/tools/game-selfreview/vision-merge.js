#!/usr/bin/env node
/* game-selfreview / vision-merge.js
 * Appends one vision judgment (from Hermes's built-in vision tool, DeepSeek V4.1 Flash 1214 via router)
 * to <qa>/selfreview.json and recomputes vision_checked / vision_fail.
 *
 * Usage:
 *   node vision-merge.js --qa <qa folder> --add <screenshot> --verdict pass|fail [--issues "..."]
 *
 * --add accepts a file name inside the qa folder or a full path to an existing image.
 * The screenshot must exist on disk (no judging of files that are not there).
 */
'use strict';
const fs = require('fs');
const path = require('path');

function parseArgs(argv) {
  const a = { qa: null, add: null, verdict: null, issues: '', list: false };
  for (let i = 2; i < argv.length; i++) {
    const k = argv[i];
    if (k === '--qa') a.qa = argv[++i];
    else if (k === '--add') a.add = argv[++i];
    else if (k === '--verdict') a.verdict = argv[++i];
    else if (k === '--issues') a.issues = argv[++i];
    else if (k === '--list') a.list = true;
    else throw new Error('unknown argument ' + k);
  }
  return a;
}

function main() {
  const a = parseArgs(process.argv);
  if (!a.qa) { console.error('Usage: node vision-merge.js --qa <qa folder> --add <screenshot> --verdict pass|fail [--issues "..."]'); process.exit(2); }
  const qaDir = path.resolve(a.qa);
  const file = path.join(qaDir, 'selfreview.json');
  if (!fs.existsSync(file)) { console.error('selfreview.json not found in ' + qaDir); process.exit(2); }
  const sr = JSON.parse(fs.readFileSync(file, 'utf8'));
  if (!Array.isArray(sr.vision)) sr.vision = [];
  if (a.list) {
    console.log(JSON.stringify({ vision_checked: sr.vision.length, vision_fail: sr.vision.filter(v => v.verdict === 'fail').length, vision: sr.vision }, null, 2));
    process.exit(0);
  }
  if (!a.add || !a.verdict) { console.error('--add and --verdict are required'); process.exit(2); }
  const verdict = String(a.verdict).toLowerCase();
  if (verdict !== 'pass' && verdict !== 'fail') { console.error('--verdict must be pass or fail'); process.exit(2); }
  // resolve screenshot: as given (absolute/relative to cwd) or inside the qa folder
  const cands = [path.resolve(a.add), path.join(qaDir, a.add)];
  const found = cands.find(p => fs.existsSync(p) && fs.statSync(p).isFile());
  if (!found) { console.error('screenshot not found: ' + a.add + ' (looked in cwd and ' + qaDir + ')'); process.exit(1); }
  let stored = a.add;
  if (path.dirname(found) === qaDir) stored = path.basename(found);
  else stored = found.replace(/\\/g, '/');
  const entry = {
    screenshot: stored,
    verdict: verdict,
    issues: String(a.issues || '').trim(),
    model: 'deepseek-v4.1-flash-1214',
    at: new Date().toISOString()
  };
  sr.vision.push(entry);
  sr.vision_checked = sr.vision.length;
  sr.vision_fail = sr.vision.filter(v => v.verdict === 'fail').length;
  fs.writeFileSync(file, JSON.stringify(sr, null, 2));
  console.log('VISION MERGE ' + entry.screenshot + ' ' + verdict + ' -> vision_checked=' + sr.vision_checked + ' vision_fail=' + sr.vision_fail);
  process.exit(0);
}

try { main(); } catch (e) { console.error('fatal: ' + (e && e.stack || e)); process.exit(2); }
