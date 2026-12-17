#!/usr/bin/env python
"""F3-5: cheap dispatcher heartbeat check.

Reads the TEST dispatcher heartbeat (dispatcher-heartbeat.json, written every tick by dispatcher.py)
and exits 1 if it is older than --max-age seconds (default 60) or missing/unreadable; 0 when fresh.
Also prints the last tick duration and p95 over the recent tick sample recorded in the heartbeat.

Usage:
  python dispatcher-health.py [--heartbeat PATH] [--max-age 60] [--json]
Exit codes: 0 fresh, 1 stale/missing/bad, 2 usage error.
"""
import argparse
import json
import sys
import time
from pathlib import Path

DEFAULT_HEARTBEAT = Path(r"C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher-heartbeat.json")


def p95(values):
    vals = sorted(float(v) for v in values if v is not None)
    if not vals:
        return 0.0
    import math
    return vals[max(0, min(len(vals) - 1, math.ceil(0.95 * len(vals)) - 1))]


def main(argv=None):
    ap = argparse.ArgumentParser(description="check test dispatcher heartbeat freshness")
    ap.add_argument("--heartbeat", default=str(DEFAULT_HEARTBEAT))
    ap.add_argument("--max-age", type=float, default=60.0)
    ap.add_argument("--json", action="store_true")
    try:
        a = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code else 0
    p = Path(a.heartbeat)
    try:
        hb = json.loads(p.read_text(encoding="utf-8"))
        if not isinstance(hb, dict):
            raise ValueError("heartbeat is not a JSON object")
        if hb.get("at") is None:
            raise ValueError("heartbeat has no at field")
        age = time.time() - float(hb["at"])
    except Exception as e:
        out = {"ok": False, "reason": "missing_or_bad_heartbeat", "heartbeat": str(p), "error": repr(e)[:200]}
        print(json.dumps(out) if a.json else f"STALE {p} ({out['reason']}: {out['error']})")
        return 1
    recent = hb.get("recent_tick_s")
    if not isinstance(recent, list):
        recent = [hb.get("tick_s")] if hb.get("tick_s") is not None else []
    ok = age <= a.max_age
    out = {"ok": ok, "heartbeat": str(p), "age_s": round(age, 2), "max_age_s": a.max_age,
           "last_tick": hb.get("last_tick"), "tick_s": hb.get("tick_s"), "ticks": hb.get("ticks"),
           "p95_tick_s": round(p95(recent), 4), "sample": len(recent),
           "pid": hb.get("pid"), "dispatcher_sha": hb.get("dispatcher_sha"), "config_sha": hb.get("config_sha")}
    if a.json:
        print(json.dumps(out))
    else:
        state = "OK" if ok else "STALE"
        print(f"{state} age={age:.1f}s max={a.max_age:g}s pid={hb.get('pid')} tick={hb.get('tick_s')}s "
              f"p95={out['p95_tick_s']}s n={out['sample']} sha={hb.get('dispatcher_sha')} cfg={hb.get('config_sha')}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
