#!/usr/bin/env python3
"""seed_inbox.py - one-time seed of the curator inbox with REAL lessons.

Sources (read-only):
  * C:\\hermes\\home\\jobs\\games\\GAME-QUALITY-LESSONS.md  (lessons log, lines 199-206 etc.)
  * C:\\AI\\shared\\jobs-tune\\<job>\\result.md              (batch / baseline open problems)

Each entry is a short excerpt of the real issue with the rule that prevents it.
Repeats are kept on purpose (the same miss in two reviews) so the curator's
grouping and repeat threshold can be proven on real data.

Usage: python seed_inbox.py [--inbox DIR] [--force]
Writes <inbox>\\seed-lessons.jsonl (skipped if it exists unless --force).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

DEFAULT_INBOX = Path(r"C:\AI\shared\hermes-tuning\b\lessons-inbox")

SEED = [
    # --- repeat 1 (x2): build/upload not copied into the job folder -> job-runbook
    {"ts": "2026-12-16T14:15:00-08:00", "job_id": "packaging-flicker-shift-a2", "kind": "game-packaging",
     "source": "review", "skill_hint": "job-runbook",
     "lesson": "review loop 1 (6/10): reviewer could not open any deliverable because the build lived only in jobs-local; copy build, upload and qa into the shared job folder in the same pass that creates them"},
    {"ts": "2026-12-16T14:24:00-08:00", "job_id": "review-crankworks-a2", "kind": "game-build",
     "source": "review", "skill_hint": "job-runbook",
     "lesson": "the a1 build scored 6/10 mostly because the build and upload kit were never copied into the job folder; copy build, upload kit and progress.md into the job folder before writing result.md"},
    # --- repeat 2 (x2): numbers retyped / report contradicts itself -> self-check-before-submit
    {"ts": "2026-12-16T13:53:00-08:00", "job_id": "design-pick-05-puddle-planet", "kind": "game-design",
     "source": "review", "skill_hint": "self-check-before-submit",
     "lesson": "sim numbers were written into the design doc from pruned console output and had to be recomputed; write every number to a JSON or txt file in work and generate the doc numbers from those files, never retype from stdout"},
    {"ts": "2026-12-16T14:24:30-08:00", "job_id": "review-crankworks-a2", "kind": "game-build",
     "source": "review", "skill_hint": "self-check-before-submit",
     "lesson": "the report contradicted itself (3 vs 4 turns/s, 12 vs 30 blueprints); write every number from files into the numbers ledger and generate the report numbers from those files, never retype from memory"},
    # --- repeat 3 (x3): text under 12 px on wide screens -> phaser-arcade-build
    {"ts": "2026-12-16T14:25:00-08:00", "job_id": "G-FIX19-06-rot-vet", "kind": "game-fix",
     "source": "review", "skill_hint": "phaser-arcade-build",
     "lesson": "missing ?debug=1 overlay; drawBtn sub-label (9px), meta 1/8 (11px) and MUSIC OFF (11px) fell under the 12px floor on wide screens; clamp every computed text size"},
    {"ts": "2026-12-16T14:33:00-08:00", "job_id": "G-FIX19-07-jelly-cut", "kind": "game-fix",
     "source": "review", "skill_hint": "phaser-arcade-build",
     "lesson": "meta panel text was pure fractions of sf (9-11px) on wide screens and the achievement float drew over the results card; clamp text at the 12px floor and check overlap on wide screens"},
    {"ts": "2026-12-16T14:38:00-08:00", "job_id": "G0908-fix19-08-lantern-mahjong", "kind": "game-fix",
     "source": "review", "skill_hint": "phaser-arcade-build",
     "lesson": "meta labels scaled by sf*0.6 = 11px on wide screens, the achievement toast was 9-10px and sat on top of the clear banner; labels must stay >= 12 px with no overlap"},
    # --- repeat 4 (x2): ?debug=1 overlay missing at submit -> self-check-before-submit
    {"ts": "2026-12-16T14:42:00-08:00", "job_id": "G-FIX19-09-spire-drop", "kind": "game-fix",
     "source": "review", "skill_hint": "self-check-before-submit",
     "lesson": "there was no ?debug=1 overlay, 11px captions breached the wide-screen floor and the FEAT achievement floated over the game-over title; ship the ?debug=1 overlay and clamp text on wide screens"},
    {"ts": "2026-12-16T14:52:00-08:00", "job_id": "G-FIX19-10-knife-throw-v2", "kind": "game-fix",
     "source": "review", "skill_hint": "self-check-before-submit",
     "lesson": "the game had no ?debug=1 overlay and canvas text scaled to 9-11px on wide screens; ship the ?debug=1 overlay and clamp text to the 12px floor on wide screens"},
    # --- repeat 5 (x2): portal ad adapter rules -> portal-ads-and-upload-kit
    {"ts": "2026-12-16T14:15:30-08:00", "job_id": "packaging-flicker-shift-a2", "kind": "game-packaging",
     "source": "review", "skill_hint": "portal-ads-and-upload-kit",
     "lesson": "Poki detection missed *.poki-gdn.com and the ad timeout could resume the game under a real ad; ship one zip per portal with that portal's SDK script in index.html and never time out an ad after adStarted"},
    {"ts": "2026-12-16T15:12:00-08:00", "job_id": "packaging-hush-hotel", "kind": "game-packaging",
     "source": "boss", "skill_hint": "portal-ads-and-upload-kit",
     "lesson": "keep portal ads in one plugin adapter (ads.js) that owns every SDK call and Poki detection, exposes Ads.info for tests, never sets an ad timeout after adStarted and gates midgame on results-screen breaks"},
    # --- repeat 6 (x2): hint 'reporting' resolves by best match to job-runbook -> homework/report agreement
    {"ts": "2026-12-16T14:41:00-08:00", "job_id": "batchA-1c-legacy-marker-fix", "kind": "coding",
     "source": "review", "skill_hint": "reporting",
     "lesson": "result.md and done.json disagreed on the self-score; write done.json next to result.md in the job root and make the self-score in done.json equal the Self-score line in result.md"},
    {"ts": "2026-12-16T14:49:00-08:00", "job_id": "batchB-2-system-map", "kind": "coding",
     "source": "review", "skill_hint": "reporting",
     "lesson": "done.json was missing in the job root while result.md existed; write done.json next to result.md and keep the self-score line in result.md equal to the self-score field in done.json"},
    # --- singles (wait for a later repeat)
    {"ts": "2026-12-16T13:48:51-08:00", "job_id": "runner-9-jobs-died", "kind": "runner",
     "source": "job", "skill_hint": "job-runbook",
     "lesson": "9 active games jobs died together with exit=-1 because hermes chat workers were bulk-killed mid-run; never kill hermes chat or runner worker processes mid-run"},
    {"ts": "2026-12-16T15:05:00-08:00", "job_id": "runner-G93-rot-stack", "kind": "runner",
     "source": "job", "skill_hint": "job-runbook",
     "lesson": "G93-rot-stack FAIL exit=1 after 94s (attempt 1) - exited before 2 min; read the .err.log for the startup or router error before retry"},
    {"ts": "2026-12-16T13:40:00-08:00", "job_id": "marketing-H59", "kind": "marketing",
     "source": "review", "skill_hint": "job-runbook",
     "lesson": "a .done marker existed with no result report (marketing H59); every job writes its result file before exiting and a missing report is a failed job until QA is confirmed"},
    {"ts": "2026-12-16T14:58:00-08:00", "job_id": "batchA-2-game-selfreview-harness", "kind": "coding",
     "source": "review", "skill_hint": "game-self-review",
     "lesson": "vision caught phone title and HUD overlaps the eye missed; keep judging one title and one mid screenshot per viewport with the vision tool"},
    {"ts": "2026-12-16T13:55:00-08:00", "job_id": "queue-G104-briefs", "kind": "queue",
     "source": "job", "skill_hint": "",
     "lesson": "G104 backlog briefs reused focus job numbers G105-G108 and port 9045; reserve job numbers and ports before writing a brief and check briefs, running jobs and status.txt first"},
]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Seed the curator inbox with real lessons.")
    ap.add_argument("--inbox", default=str(DEFAULT_INBOX))
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args(argv)
    inbox = Path(a.inbox)
    inbox.mkdir(parents=True, exist_ok=True)
    out = inbox / "seed-lessons.jsonl"
    if out.exists() and not a.force:
        print(f"seed_inbox: {out} exists ({len(out.read_text(encoding='utf-8').splitlines())} lines); use --force to rewrite")
        return 0
    bad = [i for i, e in enumerate(SEED, 1) if len(e["lesson"]) > 300 or e["source"] not in ("job", "review", "boss")]
    if bad:
        print(f"seed_inbox: entries too long or bad source: {bad}")
        return 2
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        for e in SEED:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    print(f"seed_inbox: wrote {len(SEED)} lessons to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
