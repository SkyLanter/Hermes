#!/usr/bin/env node
// Review-signature gate for pull requests against main.
// Reads the PR body, then review bodies, then issue comments, and requires
// the reviewer signature fields described in docs/PR-FLOW.md:
//   Reviewer, Model, Verdict (PASS|FAIL), Date (PT), Signed-off (Commit reviewed optional, checked when present).
// Exits 0 when the PR carries a complete PASS signature, 1 otherwise.
// Env: GITHUB_TOKEN, GITHUB_REPOSITORY (owner/repo), PR_NUMBER, PR_DRAFT.
// Special: GATE_SELF_TEST=1 runs built-in fixture tests and needs no network.

'use strict';

const REQUIRED = ['reviewer', 'model', 'verdict', 'date', 'signed_off'];
const FIELD_LABELS = {
  'reviewer': 'reviewer',
  'reviewer name': 'reviewer',
  'model': 'model',
  'reviewer model': 'model',
  'verdict': 'verdict',
  'date (pt)': 'date',
  'time (pt)': 'date',
  'date/time (pt)': 'date',
  'date / time (pt)': 'date',
  'reviewed at (pt)': 'date',
  'date': 'date',
  'time': 'date',
  'signed-off': 'signed_off',
  'signed off': 'signed_off',
  'signed-off-by': 'signed_off',
  'signed off by': 'signed_off',
  'signed-off by': 'signed_off',
  'commit reviewed': 'commit',
  'commit': 'commit',
  'sha': 'commit',
  'head sha': 'commit',
};

function cleanValue(v) {
  let s = String(v || '').trim();
  s = s.replace(/^[-*>\s]+/, '');
  s = s.replace(/\*\*|__|`/g, '').trim();
  s = s.replace(/[.,;]+$/, '').trim();
  return s;
}

function isPlaceholder(v) {
  const s = cleanValue(v);
  if (!s) return true;
  if (/^<.*>$/.test(s)) return true;
  if (/<[^>]+>/.test(s)) return true;
  if (/^(tbd|todo|n\/a|na|none|pending|unknown|fill (this )?in|\?+)$/i.test(s)) return true;
  if (/^yyyy/i.test(s)) return true;
  if (/^pass or fail$/i.test(s)) return true;
  if (/^reviewer( name| model)?$/i.test(s)) return true;
  return false;
}

function parseFields(text) {
  const out = {};
  const stripped = String(text || '').replace(/<!--[\s\S]*?-->/g, '');
  for (const rawLine of stripped.split(/\r?\n/)) {
    let line = rawLine.trim();
    line = line.replace(/\*\*|__|`/g, '');
    line = line.replace(/^[-*+]\s+/, '').replace(/^#{1,6}\s+/, '');
    const m = line.match(/^([A-Za-z][A-Za-z0-9 _\/()-]{0,40}?)\s*:\s*(.*)$/);
    if (!m) continue;
    const label = m[1].replace(/\*\*|__|`/g, '').trim().toLowerCase().replace(/\s+/g, ' ');
    const field = FIELD_LABELS[label];
    if (!field) continue;
    out[field] = cleanValue(m[2]);
  }
  return out;
}

function validDate(v) {
  if (isPlaceholder(v)) return false;
  if (!/\b\d{4}-\d{2}-\d{2}\b/.test(v)) return false;
  if (!/\b\d{1,2}:\d{2}\b/.test(v)) return false;
  if (!/\bPT\b/.test(v)) return false;
  const dm = v.match(/\b(\d{4})-(\d{2})-(\d{2})\b/);
  const y = Number(dm[1]), mo = Number(dm[2]), d = Number(dm[3]);
  if (mo < 1 || mo > 12 || d < 1 || d > 31) return false;
  const t = new Date(Date.UTC(y, mo - 1, d));
  return t.getUTCFullYear() === y && t.getUTCMonth() === mo - 1 && t.getUTCDate() === d;
}

function validCommitToken(v) {
  const m = cleanValue(v).match(/\b([0-9a-f]{7,40})\b/i);
  return m ? m[1].toLowerCase() : null;
}

function analyse({ body, reviews = [], comments = [], headSha = '' }) {
  // The PR body is the fallback and comes first; reviews and comments share one
  // timeline sorted by timestamp, so any review/comment verdict overrides the body.
  const timeline = [];
  for (const r of reviews || []) {
    if (!r || !r.body) continue;
    const state = String(r.state || '').toUpperCase();
    if (state === 'DISMISSED' || state === 'PENDING') continue; // a dismissed review never counts
    timeline.push({ kind: 'review', text: r.body, ts: String(r.submitted_at || r.submittedAt || '') });
  }
  for (const c of comments || []) if (c && c.body) timeline.push({ kind: 'comment', text: c.body, ts: String(c.created_at || c.createdAt || '') });
  timeline.sort((a, b) => a.ts.localeCompare(b.ts));
  const sources = [{ kind: 'pull request body', text: body || '', ts: '' }].concat(timeline);

  // One signature block is one source. Fields are never stitched across sources, so a
  // later partial comment cannot rebind an old PASS to a new head SHA. The newest
  // source that carries a non-placeholder Verdict is the signature that counts.
  let chosen = null;
  for (const s of sources) {
    const parsed = parseFields(s.text);
    const clean = {};
    for (const key of Object.keys(parsed)) {
      if (!isPlaceholder(parsed[key])) clean[key] = parsed[key];
    }
    const block = { kind: s.kind, fields: clean };
    if (Object.prototype.hasOwnProperty.call(clean, 'verdict')) chosen = block;
    else if (!chosen && Object.keys(clean).length) chosen = block;
  }
  const fields = {};
  const where = {};
  if (chosen) {
    for (const key of Object.keys(chosen.fields)) {
      fields[key] = chosen.fields[key];
      where[key] = chosen.kind;
    }
  }

  const reasons = [];
  for (const key of ['reviewer', 'model', 'signed_off']) {
    if (!fields[key]) reasons.push('missing or placeholder: ' + key.replace('_', '-'));
  }
  if (!fields.date) {
    reasons.push('missing or placeholder: date (PT)');
  } else if (!validDate(fields.date)) {
    reasons.push('date (PT) must look like 2026-12-26 02:10 PT, got: ' + fields.date);
  }
  let verdict = null;
  if (!fields.verdict) {
    reasons.push('missing or placeholder: verdict');
  } else {
    const vm = fields.verdict.match(/^(pass|fail)\b/i);
    if (!vm) reasons.push('verdict must be PASS or FAIL, got: ' + fields.verdict);
    else verdict = vm[1].toUpperCase();
    if (verdict === 'FAIL') reasons.push('reviewer verdict is FAIL');
  }
  if (fields.commit && headSha) {
    const tok = validCommitToken(fields.commit);
    const head = String(headSha).toLowerCase();
    if (!tok) {
      reasons.push('commit reviewed is not a sha: ' + fields.commit);
    } else if (!head.startsWith(tok) && !tok.startsWith(head)) {
      reasons.push('signature is for commit ' + tok.slice(0, 12) + ' but head is ' + head.slice(0, 12) + '; re-review the new head');
    }
  }
  const ok = reasons.length === 0 && verdict === 'PASS';
  return { ok, reasons, fields, where, verdict };
}

const ENFORCE_LABELS = ['ready-to-merge'];

// Enforce only when asked: a manual workflow_dispatch, or a PR that carries the
// ready-to-merge label. Every other run is advisory and never fails a PR.
function isEnforced({ mode, labels, eventName } = {}) {
  if (String(mode || '').toLowerCase() === 'enforce') return true;
  if (String(eventName || '').toLowerCase() === 'workflow_dispatch') return true;
  const names = (labels || []).map((l) => String(typeof l === 'string' ? l : (l && l.name) || '').trim().toLowerCase());
  return names.some((n) => ENFORCE_LABELS.includes(n));
}

function decide({ pr = {}, body = '', reviews = [], comments = [], mode = 'advisory', eventName = '' } = {}) {
  const labels = Array.isArray(pr.labels) ? pr.labels : [];
  if (pr.draft) {
    return { exitCode: 0, ok: false, skipped: true, enforce: false, message: 'PR is a draft; review-signature gate skipped until ready for review.' };
  }
  const enforce = isEnforced({ mode, labels, eventName });
  const res = analyse({ body: body || pr.body || '', reviews, comments, headSha: pr.head && pr.head.sha });
  if (res.ok) {
    return { exitCode: 0, ok: true, skipped: false, enforce, result: res,
             message: 'Review signature OK (verdict PASS, signed off by ' + res.fields.signed_off + ').' };
  }
  if (!enforce) {
    return { exitCode: 0, ok: false, skipped: false, enforce: false, result: res,
             message: 'Advisory: no valid review signature yet; not failing this run (gate enforces only on workflow_dispatch or the ready-to-merge label).' };
  }
  return { exitCode: 1, ok: false, skipped: false, enforce: true, result: res,
           message: 'Review signature gate FAILED: missing, placeholder or non-PASS review signature.' };
}

function selfTest() {
  const sha = 'a1b2c3d4e5f6a7b8c9d0a1b2c3d4e5f6a7b8c9d0';
  const good = ['Reviewer: Neon', 'Model: Opus 4.5', 'Commit reviewed: ' + sha.slice(0, 12), 'Date (PT): 2026-12-26 02:10 PT', 'Verdict: PASS', 'Signed-off: Neon'].join('\n');
  const emptyTpl = ['## Review signature', 'Reviewer:', 'Model:', 'Commit reviewed:', 'Date (PT):', 'Verdict:', 'Signed-off:'].join('\n');
  const cases = [
    ['body filled', { body: good, headSha: sha }, true],
    ['empty template body', { body: emptyTpl, headSha: sha }, false],
    ['body plus comment filled', { body: emptyTpl, comments: [{ body: good }], headSha: sha }, true],
    ['review body filled', { body: emptyTpl, reviews: [{ body: good }], headSha: sha }, true],
    ['placeholders only', { body: 'Reviewer: <reviewer name>\nModel: <model>\nDate (PT): YYYY-MM-DD HH:MM PT\nVerdict: PASS or FAIL\nSigned-off: TBD', headSha: sha }, false],
    ['verdict FAIL', { body: good.replace('Verdict: PASS', 'Verdict: FAIL'), headSha: sha }, false],
    ['stale commit', { body: good, headSha: 'ffffffffffffffffffffffffffffffffffffffff' }, false],
    ['bold labels and Time (PT)', { body: ['**Reviewer:** Neon', '**Model:** Opus', '**Time (PT):** 2026-12-26 02:10 PT', '**Verdict:** PASS', '**Signed-off:** Neon'].join('\n'), headSha: sha }, true],
    ['no PT letters', { body: good.replace('2026-12-26 02:10 PT', '2026-12-26 02:10'), headSha: sha }, false],
    ['html comment ignored', { body: '<!-- Reviewer: Ghost\nSigned-off: Ghost -->\n' + good, headSha: sha }, true],
    ['signed-off-by label', { body: good.replace('Signed-off:', 'Signed-off-by:'), headSha: sha }, true],
    ['dismissed review does not count', { body: '', reviews: [{ body: good, state: 'DISMISSED' }], headSha: sha }, false],
    ['pending review does not count', { body: '', reviews: [{ body: good, state: 'PENDING' }], headSha: sha }, false],
    ['newer FAIL review beats older PASS comment', { body: '', reviews: [{ body: good.replace('Verdict: PASS', 'Verdict: FAIL'), state: 'COMMENTED', submitted_at: '2026-12-27T10:00:00Z' }], comments: [{ body: good, created_at: '2026-12-27T09:00:00Z' }], headSha: sha }, false],
    ['comment verdict overrides PR body signature', { body: good, comments: [{ body: good.replace('Verdict: PASS', 'Verdict: FAIL'), created_at: '2026-12-27T08:00:00Z' }], headSha: sha }, false],
    ['newer PASS comment beats older FAIL review', { body: '', reviews: [{ body: good.replace('Verdict: PASS', 'Verdict: FAIL'), state: 'COMMENTED', submitted_at: '2026-12-27T09:00:00Z' }], comments: [{ body: good, created_at: '2026-12-27T10:00:00Z' }], headSha: sha }, true],
  ];
  let bad = 0;
  for (const [name, input, want] of cases) {
    const res = analyse(input);
    const got = res.ok;
    if (got !== want) {
      bad++;
      console.log('SELFTEST FAIL ' + name + ' want=' + want + ' got=' + got + ' reasons=' + res.reasons.join('; '));
    } else {
      console.log('SELFTEST ok   ' + name + ' -> ' + (got ? 'PASS' : 'FAIL: ' + res.reasons.join('; ')));
    }
  }
  const triggerCases = [
    ['advisory pull_request opened no signature', { eventName: 'pull_request', mode: 'advisory', pr: { number: 1, draft: false, labels: [], head: { sha } } }, 0, false],
    ['advisory pull_request synchronize no signature', { eventName: 'pull_request', mode: 'advisory', pr: { number: 1, draft: false, labels: [], head: { sha } } }, 0, false],
    ['draft PR with ready-to-merge label skipped', { eventName: 'pull_request', mode: 'advisory', pr: { number: 1, draft: true, labels: ['ready-to-merge'], head: { sha } } }, 0, false],
    ['ready-to-merge label enforces, no signature fails', { eventName: 'pull_request', mode: 'advisory', pr: { number: 1, draft: false, labels: ['ready-to-merge'], head: { sha } } }, 1, true],
    ['workflow_dispatch enforces, no signature fails', { eventName: 'workflow_dispatch', mode: 'enforce', pr: { number: 1, draft: false, labels: [], head: { sha } } }, 1, true],
    ['enforce with valid signature passes', { eventName: 'workflow_dispatch', mode: 'enforce', pr: { number: 1, draft: false, labels: [], head: { sha } }, body: good }, 0, true],
    ['advisory with valid signature passes', { eventName: 'pull_request', mode: 'advisory', pr: { number: 1, draft: false, labels: [], head: { sha } }, body: good }, 0, false],
  ];
  for (const [name, input, wantCode, wantEnforce] of triggerCases) {
    const d = decide(input);
    if (d.exitCode !== wantCode || d.enforce !== wantEnforce) {
      bad++;
      console.log('SELFTEST FAIL ' + name + ' want exit=' + wantCode + ' enforce=' + wantEnforce + ' got exit=' + d.exitCode + ' enforce=' + d.enforce);
    } else {
      console.log('SELFTEST ok   ' + name + ' -> exit ' + d.exitCode + (d.enforce ? ' (enforce)' : ' (advisory)'));
    }
  }
  const total = cases.length + triggerCases.length;
  if (bad) { console.error('self-test failures: ' + bad); process.exit(1); }
  console.log('gate self-test: ' + total + ' cases passed');
  process.exit(0);
}

async function api(url) {
  const res = await fetch(url, {
    headers: {
      'Accept': 'application/vnd.github+json',
      'Authorization': 'Bearer ' + process.env.GITHUB_TOKEN,
      'User-Agent': 'hermes-review-signature-gate',
      'X-GitHub-Api-Version': '2022-11-28',
    },
  });
  if (!res.ok) throw new Error('GET ' + url + ' -> HTTP ' + res.status + ' ' + (await res.text()).slice(0, 200));
  return res.json();
}

async function fetchAll(url) {
  const out = [];
  for (let page = 1; page <= 10; page++) {
    const sep = url.includes('?') ? '&' : '?';
    const batch = await api(url + sep + 'per_page=100&page=' + page);
    if (!Array.isArray(batch) || batch.length === 0) break;
    out.push(...batch);
    if (batch.length < 100) break;
  }
  return out;
}

async function main() {
  if (process.env.GATE_SELF_TEST === '1') return selfTest();
  const token = process.env.GITHUB_TOKEN;
  const repo = process.env.GITHUB_REPOSITORY;
  const num = process.env.PR_NUMBER;
  if (!token || !repo || !num) {
    console.error('missing GITHUB_TOKEN, GITHUB_REPOSITORY or PR_NUMBER');
    process.exit(2);
  }
  if (String(process.env.PR_DRAFT || '').toLowerCase() === 'true') {
    console.log('PR #' + num + ' is a draft; review-signature gate skipped until ready for review.');
    process.exit(0);
  }
  const base = (process.env.GATE_API_URL || 'https://api.github.com') + '/repos/' + repo;
  const pr = await api(base + '/pulls/' + num);
  if (pr.draft) {
    console.log('PR #' + num + ' is a draft; review-signature gate skipped until ready for review.');
    process.exit(0);
  }
  const reviews = await fetchAll(base + '/pulls/' + num + '/reviews');
  const comments = await fetchAll(base + '/issues/' + num + '/comments');
  reviews.sort((a, b) => String(a.submitted_at || '').localeCompare(String(b.submitted_at || '')));
  comments.sort((a, b) => String(a.created_at || '').localeCompare(String(b.created_at || '')));
  const decision = decide({
    pr, body: pr.body || '', reviews, comments,
    mode: process.env.GATE_MODE || 'advisory',
    eventName: process.env.GATE_EVENT_NAME || '',
  });
  const res = decision.result || { fields: {}, where: {}, reasons: [] };
  console.log('PR #' + num + ' head ' + String(pr.head && pr.head.sha).slice(0, 12) + ' mode ' + (decision.enforce ? 'enforce' : 'advisory'));
  for (const k of Object.keys(res.fields)) console.log('  ' + k + ': ' + res.fields[k] + '  [' + res.where[k] + ']');
  if (decision.exitCode === 0) {
    console.log(decision.message);
    process.exit(0);
  }
  console.error('Review signature gate FAILED for PR #' + num + ':');
  for (const r of res.reasons) console.error('  - ' + r);
  console.error('Fill the Review signature section in the PR body (see docs/PR-FLOW.md) or post it in a review comment, then add the ready-to-merge label or run the workflow manually.');
  process.exit(1);
}

if (require.main === module) {
  main().catch((err) => { console.error('gate error: ' + (err && err.message ? err.message : err)); process.exit(2); });
}
module.exports = { analyse, parseFields, isPlaceholder, validDate, isEnforced, decide };
