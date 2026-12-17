#!/usr/bin/env python3
"""rules_coverage.py - check that GAME-RULES.md covers the recurring issues in the lessons log.

Usage:
    python rules_coverage.py [--rules PATH] [--log PATH] [--json] [--min-count 2]

How it works:
  1. Reads the lessons log (default C:\\hermes\\home\\jobs\\games\\GAME-QUALITY-LESSONS.md) and
     counts, for each issue topic below, how many log lines match its keyword pattern.
     An issue is "recurring" when it appears >= min-count (default 2) times.
  2. Parses the numbered rules in GAME-RULES.md (lines `N. **Title.** body — from: ...`),
     matching on the rule statement (sources stripped).
  3. An issue is covered when at least one rule statement matches the issue's cover pattern.
  4. Prints the table, the coverage % over recurring issues, and any gaps. Exit 0 when every
     recurring issue is covered, 1 otherwise.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

DEFAULT_RULES = Path(r"C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md")
DEFAULT_LOG = Path(r"C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md")

# (id, human label, detect regex over log lines, cover regex over rule statements)
ISSUES = [
    ("text_floor", "text under 12/13 px on wide screens",
     r"(\b1[0-3]\s?px\b|\b[89]-\d\d?\s?px\b|smallFonts|text floor|font floor|minText|Core\.text|small-font|11 ?px)",
     r"(12\s?px|13\s?px|text floor|Core\.text|minText|small-font|smallFonts)"),
    ("overlap_clip", "text overlap / clipped / off-screen UI",
     r"(overlap|overlapp|clipp|cut off|cut-off|off-screen|collid|ellipsiz|under buttons|under the top)",
     r"(overlap|clipp|ellipsis|pixel budget|top ~56 px)"),
    ("debug_overlay", "missing or weak ?debug=1 overlay",
     r"(\?debug=1|debug overlay|overlay had only)",
     r"\?debug=1"),
    ("first_action", "slow first action / tutorial text wall",
     r"(first (fun )?action|text wall|text block|tutorial wall|briefing blocked|first-tap|first cue|onboarding)",
     r"(first fun action|text block|tutorial wall|taught by doing)"),
    ("level1_loss", "level/floor/room 1 can be lost (R8)",
     r"(R8|could be lost|could lose|level 1 could|campaign L1|campaign shift 1|shift 1 could|garden 1 could|lose\(\) refuses|first level)",
     r"(Level 1 is a guaranteed win|guaranteed tutorial win|cannot be lost)"),
    ("onemore_daily", "missing ONE MORE TRY card / daily challenge (R7)",
     r"(ONE MORE TRY|one-more-try|daily challenge|daily gift|R7)",
     r"(ONE MORE TRY|daily challenge|R7)"),
    ("near_copy", "near-copies of hit games (R5)",
     r"(near-cop|look-alike|Knife Hit|clone skins|R5)",
     r"(near-cop|R5)"),
    ("audience", "kids / young-audience framing (R6)",
     r"(kids|6-11|young-audience|13\+|R6)",
     r"(13\+|R6)"),
    ("float_over", "toasts/floats drawn over buttons or cards",
     r"((toast|float|praise|stamp|banner|card)[^\n]{0,70}(over|on top|sat on|drew over|drew on)|drew over|drew on top|sit on buttons)",
     r"((toast|float)[^\n]{0,80}(over|cards|results)|Clear Core\.texts)"),
    ("ease_names", "Phaser 3 ease names (this.ease is not a function)",
     r"(ease is not a function|EaseMap|ease strings|Sine\.Out)",
     r"(EaseMap|easeOut)"),
    ("silent_errors", "variable shadowing / ReferenceError / swallowed errors / NaN",
     r"(ReferenceError|shadow|not a function|NaN|undefined|swallow|NameError)",
     r"(shadow|ReferenceError|swallow|collision)"),
    ("numbers_match", "contradictory or stale numbers / arithmetic holes",
     r"(arithmetic|contradict|recompute|stale|anchor|formula|par error|does not add up|rounded vs|56-screw|3 vs 4|thousands separators|par p)",
     r"(numbers ledger|One number per fact|arithmetic|anchor|contradict)"),
    ("ads_sdk", "portal ad SDK handling, midgame breaks, rewarded, mute",
     r"(ads\.js|PortalAds|midgame|midroll|commercialBreak|rewardedBreak|rewarded|ad break|ad-active|ad timeout|SDK)",
     r"(ads\.js|PortalAds|midgame|natural pause|rewarded|SDK)"),
    ("bot_proof", "QA bot/probe misses real paths and states",
     r"(bot|probe|qa-headless)",
     r"(bot|probe|QA)"),
    ("delivery_copy", "build/upload/qa not copied into the shared job folder",
     r"(job folder|copy build|lived only in jobs-local|upload kit|job-folder|copy build/upload)",
     r"(job folder|upload|Copy build)"),
    ("seed_validation", "seeded content/generator not validated",
     r"(generator|seed|candidate|solver|solution count|dark corridor|Dijkstra|closed-form|min-bounce)",
     r"(seed|generator|solver|validat)"),
    ("meta_live", "meta progress not settled live / auto-credited gift",
     r"(settle|daily gift|auto-credit|credited|live ember|runEnd)",
     r"(settle|daily gift|credit|runEnd)"),
    ("review_notes", "reviewer notes answered with numbers/screenshots",
     r"(reviewer|review loop|opus-box|fix notes|re-scor)",
     r"(reviewer|Re-score)"),
    ("probe_browser", "long headless probes / browser close on a busy box",
     r"(browser\.close|Chromium exit|busy port|fresh browser|headless Edge)",
     r"(browser|probe)"),
    ("audio_juice", "audio / hit-stop / juice missing",
     r"(hit-stop|hitstop|Howler|jsfxr|sound cues|sound|audio)",
     r"(hit-stop|sfxr|Howler|audio|sound)"),
    ("kit_seam", "cloned engine / kit seams and API assumptions",
     r"(kit/meta|kit meta|kit/core|kit qa|another build's engine|another game's engine|hidden seams|stock kit|stock meta|migrate legacy)",
     r"(kit|clone|assume another game)"),
    ("hold_input", "hold timing / one-shot input / bot state polling",
     r"(performance\.now|JustDown|keydown listeners|grey zone|state machine|fixed sleeps|wall clock|pointerup)",
     r"(performance\.now|JustDown|state machine|poll)"),
    ("result_missing", "job died without result report / process churn",
     r"(no result report|exit=130|FAIL|died|stub created by runner|bulk-killed)",
     r"(result\.md before exit|stub report|never kill worker)"),
]


def parse_rules(text: str) -> list[dict]:
    rules = []
    for line in text.splitlines():
        m = re.match(r"^\s*(\d+)\.\s+\*\*(.+?)\*\*\s*(.*)$", line)
        if not m:
            continue
        num, title, rest = int(m.group(1)), m.group(2), m.group(3)
        stmt = rest.split("— from:")[0].strip()
        src = rest.split("— from:", 1)[1].strip() if "— from:" in rest else ""
        rules.append({"num": num, "title": title, "statement": stmt, "statement_full": title + ". " + stmt,
                      "sources": src, "line": line.strip()})
    return rules


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description="GAME-RULES.md coverage of recurring lessons-log issues")
    ap.add_argument("--rules", default=str(DEFAULT_RULES))
    ap.add_argument("--log", default=str(DEFAULT_LOG))
    ap.add_argument("--min-count", type=int, default=2)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    rp, lp = Path(a.rules), Path(a.log)
    if not rp.is_file():
        print(f"rules_coverage: rules card not found: {rp}")
        return 1
    if not lp.is_file():
        print(f"rules_coverage: lessons log not found: {lp}")
        return 1
    rules = parse_rules(rp.read_text(encoding="utf-8"))
    log_lines = lp.read_text(encoding="utf-8", errors="replace").splitlines()
    if not rules:
        print(f"rules_coverage: no numbered rules found in {rp}")
        return 1

    rows = []
    recurring = 0
    covered_n = 0
    for iid, label, det, cov in ISSUES:
        drx, crx = re.compile(det, re.I), re.compile(cov, re.I)
        hits = [i for i, ln in enumerate(log_lines, 1) if drx.search(ln)]
        count = len(hits)
        cover_rules = [r["num"] for r in rules if crx.search(r["statement_full"])]
        is_recurring = count >= a.min_count
        covered = bool(cover_rules) if is_recurring else True
        if is_recurring:
            recurring += 1
            if covered:
                covered_n += 1
        rows.append({"id": iid, "issue": label, "count": count, "recurring": is_recurring,
                     "covered": covered, "rules": cover_rules, "sample_lines": hits[:3]})

    gaps = [r for r in rows if r["recurring"] and not r["covered"]]
    pct = round(100.0 * covered_n / recurring, 1) if recurring else 100.0
    if a.json:
        print(json.dumps({"rules": len(rules), "recurring_issues": recurring,
                          "covered": covered_n, "coverage_pct": pct,
                          "gaps": [g["issue"] for g in gaps], "issues": rows}, indent=2))
    else:
        print(f"rules: {len(rules)} in {rp}")
        print(f"log:   {len(log_lines)} lines in {lp}")
        print(f"{'issue':<52} {'hits':>4} {'rules':<14} covered")
        print("-" * 92)
        for row in rows:
            if not row["recurring"]:
                continue
            rl = ",".join(str(n) for n in row["rules"][:6]) or "-"
            print(f"{row['issue'][:52]:<52} {row['count']:>4} {rl:<14} {'yes' if row['covered'] else 'NO'}")
        print("-" * 92)
        print(f"recurring issues (>= {a.min_count} hits): {recurring}")
        print(f"covered: {covered_n}/{recurring} = {pct}%")
        if gaps:
            print("GAPS:")
            for g in gaps:
                print(f"  - {g['issue']} ({g['count']} hits, log lines {g['sample_lines']})")
        else:
            print("gaps: none")
    return 0 if not gaps else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
