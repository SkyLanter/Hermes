#!/usr/bin/env python3
"""Read the three shop subscriptions (read-only) and print one Limits: line plus
a limits.md table row. Never touches a key, never writes to a billing page.

Usage:
    python check_limits.py            # limits line + md row
    python check_limits.py --md-row   # md row only
    python check_limits.py --json     # machine readable

Reads:
  * agy  -> `agy usage` (official CLI view; Gemini + Claude/GPT quota inside agy)
  * Claude -> ~/.claude.json -> cachedUsageUtilization (what Claude Code's /usage shows;
              it only refreshes when /usage is opened, see the skill)
  * Nebius -> not machine readable; pass the balance with --nebius-balance
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone

WEEK = timedelta(days=7)


def run_agy_usage():
    exe = shutil.which("agy")
    if exe is None:
        cand = os.path.join(os.environ.get("LOCALAPPDATA", ""), "agy", "bin", "agy.exe")
        if os.path.exists(cand):
            exe = cand
    if exe is None:
        return None, "agy not found on PATH (export PATH=\"$LOCALAPPDATA/agy/bin:$PATH\")"
    out = subprocess.run([exe, "usage"], capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        return None, f"agy usage failed: {out.stderr.strip()[:200]}"
    table = {}
    for line in out.stdout.splitlines():
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) < 3:
            continue
        group, metric, pct = parts[0], parts[1], parts[2].rstrip("%")
        reset = parts[3] if len(parts) > 3 and parts[3] else None
        try:
            table[(group, metric)] = (float(pct), reset)
        except ValueError:
            continue
    return table, None


def claude_cache():
    path = os.path.join(os.path.expanduser("~"), ".claude.json")
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except Exception as exc:  # noqa: BLE001
        return None, f"cannot read {path}: {exc}"
    cache = data.get("cachedUsageUtilization") or {}
    u = cache.get("utilization") or {}
    fetched = cache.get("fetchedAtMs")
    return {
        "five_hour": u.get("five_hour"),
        "seven_day": u.get("seven_day"),
        "fetched_at_ms": fetched,
    }, None


def pace(used_pct, reset_iso):
    """For a 7-day window ending at reset_iso: expected used = share of week elapsed."""
    if not reset_iso:
        return None
    reset = datetime.fromisoformat(reset_iso)
    if reset.tzinfo is None:
        reset = reset.replace(tzinfo=timezone.utc)
    start = reset - WEEK
    now = datetime.now(timezone.utc)
    span = (reset - start).total_seconds()
    if span <= 0:
        return None
    elapsed = max(0.0, min(1.0, (now - start).total_seconds() / span))
    expected = elapsed * 100.0
    delta = used_pct - expected
    if delta <= -5:
        status = f"BEHIND {abs(round(delta))}"
    elif delta >= 10:
        status = f"AHEAD {round(delta)}"
    else:
        status = "ON"
    return {"expected": round(expected, 1), "delta": round(delta, 1), "status": status}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--md-row", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--nebius-balance", type=float, default=None)
    args = ap.parse_args()

    problems = []
    agy, err = run_agy_usage()
    if err:
        problems.append(err)
        agy = {}

    gem_wk = agy.get(("Gemini Models", "Weekly Limit Remaining"))
    gem_5h = agy.get(("Gemini Models", "Five Hour Limit Remaining"))
    cg_wk = agy.get(("Claude and GPT models", "Weekly Limit Remaining"))
    cg_5h = agy.get(("Claude and GPT models", "Five Hour Limit Remaining"))

    cl, err = claude_cache()
    if err:
        problems.append(err)
        cl = {}
    c5 = cl.get("five_hour") or {}
    c7 = cl.get("seven_day") or {}

    now = datetime.now(timezone.utc)
    rows = []

    def add(sub, window, left, reset_iso, paceinfo, note=""):
        rows.append({
            "sub": sub, "window": window,
            "left": None if left is None else round(left, 1),
            "reset": reset_iso, "pace": paceinfo, "note": note,
        })

    def from_used(used):
        return None if used is None else 100.0 - used

    add("Gemini/agy", "week", gem_wk[0] if gem_wk else None,
        gem_wk[1] if gem_wk else None,
        pace(from_used(gem_wk[0]) if gem_wk else None, gem_wk[1] if gem_wk else None)
        if gem_wk else None)
    add("Gemini/agy", "5h", gem_5h[0] if gem_5h else None, gem_5h[1] if gem_5h else None, None)
    add("agy Claude+GPT", "week", cg_wk[0] if cg_wk else None, cg_wk[1] if cg_wk else None, None)
    add("agy Claude+GPT", "5h", cg_5h[0] if cg_5h else None, cg_5h[1] if cg_5h else None, None)

    c7_left = from_used(c7.get("utilization_precise", c7.get("utilization")))
    c5_left = from_used(c5.get("utilization_precise", c5.get("utilization")))
    add("Claude", "week", c7_left, c7.get("resets_at"),
        pace(c7.get("utilization_precise", c7.get("utilization")) or 0, c7.get("resets_at")))
    add("Claude", "5h", c5_left, c5.get("resets_at"), None)

    add("Nebius", "balance", args.nebius_balance, None, None,
        "billing page, Edge; auto top-up must stay OFF")

    if args.json:
        print(json.dumps({"rows": rows, "problems": problems,
                          "claude_cache_fetched_at": cl.get("fetched_at_ms")}, indent=2))
        return 0

    def f(v):
        return "?" if v is None else f"{round(v)}%"

    g = next(r for r in rows if r["sub"] == "Gemini/agy" and r["window"] == "week")
    g5 = next(r for r in rows if r["sub"] == "Gemini/agy" and r["window"] == "5h")
    cw = next(r for r in rows if r["sub"] == "Claude" and r["window"] == "week")
    c5r = next(r for r in rows if r["sub"] == "Claude" and r["window"] == "5h")
    neb = "?" if args.nebius_balance is None else f"${args.nebius_balance:.2f}"

    line = (f"Gemini wk {f(g['left'])} ({g['pace']['status'] if g['pace'] else '?'}) / "
            f"5h {f(g5['left'])} · Claude wk {f(cw['left'])} "
            f"({cw['pace']['status'] if cw['pace'] else '?'}) / 5h {f(c5r['left'])} · Nebius {neb}")

    if args.md_row:
        day = now.astimezone(timezone(timedelta(hours=-8))).strftime("%Y-%m-%d %H:%M")
        for r in rows:
            if r["left"] is None:
                continue
            pc = r["pace"]["status"] if r["pace"] else "-"
            print(f"| {day} | {r['sub']} | {r['window']} | {round(r['left'])}% | "
                  f"{r['reset'] or '-'} | {pc} |")
    else:
        print("Limits: " + line)
        for p in problems:
            print("PROBLEM: " + p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
