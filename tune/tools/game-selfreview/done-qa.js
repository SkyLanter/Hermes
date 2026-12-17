#!/usr/bin/env node
/* game-selfreview / done-qa.js
 * Prints the done.json "qa" block for a finished self-review, per tune/BATCH-A-CONTRACT.md:
 *   { selfreview_json, viewports_passed, console_errors, ad_break_ok, ad_fail_ok, vision_checked, vision_fail }
 *
 * Usage:
 *   node done-qa.js --qa <qa folder>            (run from the job root so the path is qa/selfreview.json)
 *   node done-qa.js --qa <qa folder> --root <job root>
 *
 * Exit 0 when the contract gate rules pass, 1 when any rule fails (the block is still printed).
 * Gate rules (contract §Gate 5):
 *   viewports_passed >= 5, console_errors == 0, ad_break_ok && ad_fail_ok, vision_checked >= 5, vision_fail == 0.
 */
'use strict';
const fs = require('fs');
const path = require('path');

function parseArgs(argv) {
  const a = { qa: null, root: null };
  for (let i = 2; i < argv.length; i++) {
    const k = argv[i];
    if (k === '--qa') a.qa = argv[++i];
    else if (k === '--root') a.root = argv[++i];
    else throw new Error('unknown argument ' + k);
  }
  return a;
}

function main() {
  const a = parseArgs(process.argv);
  if (!a.qa) { console.error('Usage: node done-qa.js --qa <qa folder> [--root <job root>]'); process.exit(2); }
  const qaDir = path.resolve(a.qa);
  const srFile = path.join(qaDir, 'selfreview.json');
  if (!fs.existsSync(srFile)) { console.error('selfreview.json not found in ' + qaDir); process.exit(2); }
  const sr = JSON.parse(fs.readFileSync(srFile, 'utf8'));
  const root = a.root ? path.resolve(a.root) : process.cwd();
  let rel = path.relative(root, srFile).replace(/\\/g, '/');
  if (rel.startsWith('..')) rel = path.basename(path.dirname(srFile)) + '/selfreview.json';
  const block = {
    selfreview_json: rel,
    viewports_passed: sr.viewports_passed != null ? sr.viewports_passed : (Array.isArray(sr.viewports) ? sr.viewports.filter(v => v.ok).length : 0),
    console_errors: sr.console_errors != null ? sr.console_errors : 0,
    ad_break_ok: !!(sr.ads && sr.ads.break_ok),
    ad_fail_ok: !!(sr.ads && sr.ads.fail_ok),
    vision_checked: sr.vision_checked != null ? sr.vision_checked : (Array.isArray(sr.vision) ? sr.vision.length : 0),
    vision_fail: sr.vision_fail != null ? sr.vision_fail : (Array.isArray(sr.vision) ? sr.vision.filter(v => v.verdict === 'fail').length : 0)
  };
  const missing = [];
  if (block.viewports_passed < 5) missing.push('viewports_passed=' + block.viewports_passed + ' (<5)');
  if (block.console_errors !== 0) missing.push('console_errors=' + block.console_errors + ' (!=0)');
  if (!block.ad_break_ok) missing.push('ad_break_ok=false');
  if (!block.ad_fail_ok) missing.push('ad_fail_ok=false');
  if (block.vision_checked < 5) missing.push('vision_checked=' + block.vision_checked + ' (<5)');
  if (block.vision_fail !== 0) missing.push('vision_fail=' + block.vision_fail + ' (!=0)');
  console.log(JSON.stringify(block, null, 2));
  if (missing.length) {
    console.error('QA GATE: FAIL ' + missing.join('; '));
    process.exit(1);
  }
  console.error('QA GATE: PASS');
  process.exit(0);
}

try { main(); } catch (e) { console.error('fatal: ' + (e && e.stack || e)); process.exit(2); }
