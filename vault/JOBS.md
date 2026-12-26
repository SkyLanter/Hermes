# JOBS — the one job board (only Hermes edits this file)

Rule: no job is handed to anyone (subagent, fleet worker, Sonnet loop, cron) without a row here.
Workers write their result to C:\AI\shared\jobs\<job folder>\result.md (Hermes/Jobs does not exist); the orchestrator summarises finished work in C:\AI\orchestrator-home\orchestrator\RESULTS-FOR-HERMES.md; Hermes checks the proof before marking done.
Every row must say when it is due, when it gets checked next, what the very next step is, and whether Boss is needed. A blocked row without a next step is a bug.
The 15-min watcher reads the Status/Updated/Next check columns and flags rows that are overdue, blocked without a Next step, or unchanged for 24h+.

| ID | Goal | Owner / where | Status | Updated | Due | Next check | Needs Boss? | Next step | Proof |
|---|---|---|---|---|---|---|---|---|---|
| J-2026-12-21-1 | slime-hybrid realism: vein meander | Sonnet 5.6 loop on Scar | DONE (PR #17 merged d0556ef 12/22 11:08) | 2026-12-22 | closed | closed | no | none, closed | PR #17 merged, alert sent to Boss |
| J-2026-12-21-2 | proactive watcher 15m + 8am digest | cron jobs bbb8c5b9cc47, dbb91b72b8c6 | running (watcher live on python script; Rust sentinel built and passed, see J-2026-12-23-1) | 2026-12-23 | ongoing | 2026-12-24 | no | watch is healthy; offer Boss the switch to the Rust sentinel when he asks | cron list ok |
| J-2026-12-21-3 | vault organize (Life/, JOBS.md, rules) | Hermes | in progress (rules + tidy done; full cleanup awaits Boss OK) | 2026-12-21 | 2026-12-24 | 2026-12-22 | yes (full cleanup OK) | ask Boss once whether to do the full vault cleanup | files in Hermes/Life |
| J-2026-12-22-1 | one rulebook: trim SOUL.md to core rules, move project/tech detail out; stop saving lasting facts in two places (Life/ vs HERMES-PERMANENT.md); merge 6am brief into the 8am digest (6am is inside quiet hours) | Hermes (Opus 5.6 suggestion 12/22) | proposed | 2026-12-22 | 2026-12-29 | 2026-12-23 | yes (changes standing rules) | draft a short trimmed SOUL.md on a scratch copy, show Boss the diff before replacing | Opus 5.6 report 12/22 |
| J-2026-12-22-3 | read-only audit of NUC 2 and NUC 3 (disk, RAM, Windows build, Python/Git/Rust versions) with mismatch report; no changes, no Slack/external posts | orchestrator | DONE (3/3 PASS, verified 12/23 07:07) | 2026-12-23 | closed | closed | no | none, closed | result.md p2s3 PASS; mismatches: Windows build 26300 vs 26200, small disk/RAM totals differ, Python/Git/Rust match; C:/AI/shared/jobs/20261222-185446-o-3e05a6c7a76c-p2s3/result.md |
| J-2026-12-22-2 | merge OMH strengths into Hermes (Sonnet 5.6 review on Scar): applied OMH memory off in .omh/setup-profile.json + closed example APPROVALS row 14; 6 suggestions await Boss (trim 160 OMH skills to core and drop omh-heretic, omh-github-event-ops into watcher, omh-verification-gate into job-board rule, SOUL.md trim with context-budget/rules-distill, omh-spend-gate into approval rule, failure-signal-audit on watcher); also fix 6-cell row J-2026-12-21-1 and stale HARD-SOUL.md | Hermes | review done; 2 safe fixes applied, rest awaiting Boss | 2026-12-22 | 2026-12-29 | 2026-12-23 | yes (which suggestions to adopt) | show Boss the ranked list; adopt only what he picks | C:/hermes/home/cache/scratch/omh-report.md |
| J-2026-12-23-1 | proactive watch as Rust sentinel (GOALS #2) with one alert per event, plus comment and failed-test signals | orchestrator (W-20261223-072631-3f03c2 done; earlier W-20261223-070756-1a2388 blocked, retried) | DONE (retry PASS, proof verified 12/23 14:10; Boss told 07:42) | 2026-12-23 | closed | closed | no | none for the build. Wiring the binary into the live 15-min watch was out of scope and needs Boss OK first | C:/AI/shared/jobs/20261223-072651-o-8cf00e248544-p1s1/result.md Verdict PASS: cargo test --offline exit 0, 19 passed 0 failed; cargo build --offline exit 0; smoke run alerts once then silent |

- 2026-12-23 18:50 PT | slime mold page full audit (every problem, P0/P1/P2) | owner: orchestrator | due: today | next check: when results land

- 2026-12-23 23:05 PT | clean up leftover browser tabs on every device, keep only the tabs Boss actually uses | owner: orchestrator | DONE (NUC2 + NUC3 audited: no leftover tabs to close; NUC1: only my one blank tab; Scar/Acer not in job rotation) | 2026-12-24

- 2026-12-24 PT | NUC3 tab audit verified PASS (job result 20261223-235958-o-f23038f6bf1d-p1s1): zero browser tabs open on NUC3, 0 closed; only Grok Bot and Copilot app windows kept; Edge autostart background process left alone. Tab cleanup now fully closed.

- 2026-12-24 PT | get Codex CLI (OpenAI) installed and working on all five devices | owner: orchestrator | status: NUC2 + NUC3 installed codex-cli 0.180.0 on 12/24; Acer blocked (NUC3 has no SSH key) | updated: 2026-12-24 | due: tomorrow | next check: when results land

- 2026-12-24 PT | authorize Codex CLI on all devices after install (Boss approved sign-in) | owner: orchestrator | status: blocked on Boss; device codes captured 21:56 and 22:00 PT expired without sign-in (huynhthangt164@gmail.com) | updated: 2026-12-24 | due: tomorrow | next check: when results land

- 2026-12-25 PT | Retard handoff: finish PROACTIVE orchestrator (fix brain PermissionError + retry of dropped pieces, staging, Opus review, backed-up 5/5 rollout), OMH 7.0.0 steals, swarm-audit-v2 bug hunt | owner: orchestrator | due: tomorrow | next check: when results land

- 2026-12-25 PT | Retard handoff part 2: finish OMH 7.0.0 steals then swarm-audit-v2 bug hunt (To-Do #2 is live via Retard, do not touch it) | owner: orchestrator | due: tomorrow | next check: when results land

- 2026-12-25 PT | repair the broken worker Python install (env out of sync with lockfile, retries used up) so OMH 7.0.0 steals and the swarm-audit-v2 bug hunt can finish | owner: orchestrator | status: FAIL 20:46 PT — hermes pm repair exit 1 on NUC3, pilk 0.2.4 needs Microsoft C++ Build Tools 14.0+ (uv sync exit 1); approved reviewer diff still staged only on NUC3; live read-backs on NUC1/NUC2/Scar/Acer open | updated: 2026-12-25 | due: tomorrow | next check: when results land

- 2026-12-25 PT | resume stalled backlog W-20261225-143132-a27c08 from its PASSed phase-1 staged results (OMH steals diff + swarm-audit-v2 findings), Opus review compact diffs, 5/5 rollout | owner: orchestrator | due: tomorrow | next check: when results land

- 2026-12-25 PT | swarm: finish OMH 7.0.0 steals and swarm-audit-v2 bug hunt (fixes in flight, Opus round 2) across as many workers as safe | owner: orchestrator | due: today | next check: when results land

- 2026-12-25 PT | swarm: finish remaining backlog now: roll out Opus-approved OMH steals fix 5/5, verify reviewer slot fix live, finish max-parallel tuning | owner: orchestrator | due: today | next check: when results land

- 2026-12-25 PT | swarm: prebuild the wake plugin (hidden nudge every 5 min or on any nudge, reads and writes a dedicated Obsidian wake-note, scans, speaks only on change) staged only, not live | owner: orchestrator | Boss Dec 25: basically like the 15m watcher but the wake also shows the watcher snapshot plus the note Hermes wrote before session end; Boss Dec 25: this plugin makes Hermes a true 24/7 personal agent that manages tasks; it smartly filters what to do but the wake must carry real information (watcher snapshot, own end-of-session note, latest results) | due: today | next check: when results land

- 2026-12-25 PT | swarm: push the wake plugin prebuild to done (all pieces in parallel, tests + Opus review, staged only) and report | owner: orchestrator | due: today | next check: when results land

- 2026-12-25 PT | give Hermes full admin rights on all five devices: check which already run elevated, set the rest (scheduled tasks/gateway), tell Boss where a UAC click is needed | owner: orchestrator | due: tomorrow | next check: when results land

- 2026-12-25 PT | swarm: build the wake plugin fully (staged only, NOT live): hidden wake every 5 min and on any nudge, reads/writes the Obsidian wake note (priorities, tasks with details, background/QoL info, last session notes) plus the 15m watcher snapshot and latest results, speaks only on real change; when live, pause/silence the 15-minute watcher cron so nothing pops in chat | owner: orchestrator | due: today | next check: when results land

- 2026-12-25 PT | swarm: finish the wake plugin prebuild to done, high-end proactive, fit to our setup, bug check with tests; staged only | owner: orchestrator | due: today | next check: when results land

- 2026-12-26 PT | swarm test both new changes live: wake plugin (hidden wake, wake note) and smart router subagent OpenKodo-first | owner: orchestrator | due: today | next check: when results land

- 2026-12-26 PT | reviewer slot: support many reviewer slots (list of reviewers, Opus 5.6 first, then Codex etc), each independent; build staged then rollout | owner: orchestrator | due: today | next check: when results land

- 2026-12-26 PT | OMH 7.0.0 big steals design only (lazy-loaded skills, handover mode, approve-once drift-checking goals): staged design + diffs, NO live until Boss allows | owner: orchestrator | due: today | next check: when results land

- 2026-12-26 PT | review signatures: every PR and code change records who reviewed it and when (reviewer name, model, time, sha, verdict), plus a ledger to see what to re-review first | owner: orchestrator | due: today | next check: when results land

- 2026-12-26 PT | private GitHub repo for the Hermes parts (plugins code, orchestrator scripts, rules notes), secrets and private vault notes excluded; then PR flow | owner: orchestrator | due: today | next check: when results land

- 2026-12-26 PT | make orchestrator faster: pick up everything and run in parallel instead of queued/sequential phases | owner: orchestrator | due: today | next check: when results land
