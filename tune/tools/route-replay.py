#!/usr/bin/env python
"""route-replay.py - replay a recorded list of jobs + device states through the dispatcher's routing core.

Uses the SAME routing function as the dispatcher (dispatcher.route() imported from ..\\test-dispatcher, or
--dispatcher DIR). Read-only: no dispatcher loop, no live paths, no writes, no network.

usage:
  python route-replay.py <fixture.json> [--scenario NAME] [--dispatcher DIR] [--json] [--limit N]

fixture.json schema:
  {"name": ..., "recorded_at": <epoch s>, "config": {<dispatcher config overrides>},
   "scenarios": [{"name": ..., "now": <epoch s>,
                  "devices": {"nuc": {"online", "worker_alive", "ram", "ram_gb", "running", "pending_pct",
                                      "last_launch"}, ...},
                  "jobs": [{<job dict: id, difficulty, kind, type, priority, urgent, queued_at, ...>,
                            "expected": "nuc|scar|acer|none" (optional)}]}]}

Prints one ROUTE line per job (queue order: priority then FIFO) and, when jobs carry "expected", the match rate
against those expectations. The fixture in fixtures\\route-fixture-20261216.json has 35 jobs copied read-only from
the live dispatcher-state.json plus three device-state scenarios.
"""
import argparse
import json
import sys
from pathlib import Path


def load_dispatcher(dirpath):
    dirpath = Path(dirpath).resolve()
    if str(dirpath) not in sys.path:
        sys.path.insert(0, str(dirpath))
    import dispatcher  # noqa: E402
    return dispatcher


def build_cfg(D, fixture):
    base = json.loads(json.dumps(D.DEFAULT_CFG))
    over = fixture.get("config") or {}
    cfg = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(base.get(k), dict):
            merged = dict(base[k])
            merged.update(v)
            cfg[k] = merged
        else:
            cfg[k] = v
    return cfg


def main(argv=None):
    ap = argparse.ArgumentParser(description="Replay recorded jobs + device states through dispatcher.route()")
    ap.add_argument("fixture")
    ap.add_argument("--scenario", default=None, help="only this scenario name")
    ap.add_argument("--dispatcher", default=str(Path(__file__).resolve().parent.parent / "test-dispatcher"),
                    help="folder containing dispatcher.py (default: ../test-dispatcher)")
    ap.add_argument("--json", action="store_true", help="one JSON decision per line instead of ROUTE text")
    ap.add_argument("--limit", type=int, default=0, help="only the first N jobs per scenario")
    a = ap.parse_args(argv)
    D = load_dispatcher(a.dispatcher)
    fx = json.loads(Path(a.fixture).read_text(encoding="utf-8-sig"))
    cfg = build_cfg(D, fx)
    scenarios = fx.get("scenarios") or [dict(fx, name=fx.get("name") or "default")]
    all_match = all_exp = 0
    for sc in scenarios:
        if a.scenario and sc.get("name") != a.scenario:
            continue
        now = float(sc.get("now") or fx.get("recorded_at") or 0)
        devices = sc.get("devices") or {}
        jobs = sorted(sc.get("jobs") or [], key=D.queue_key)
        if a.limit:
            jobs = jobs[:a.limit]
        print(f"# scenario {sc.get('name')} now={now:g} ({D._fmt_ts(now)}) jobs={len(jobs)}")
        matched = n_exp = 0
        for j in jobs:
            # provider_health_enabled=false in the fixture config -> route() does no file I/O (device routing only)
            res = D.route(cfg, j, devices, now, health=None)
            exp = j.get("expected")
            ok = None
            if exp is not None:
                ok = (res["device"] == exp) if exp != "none" else (res["device"] is None)
                matched += int(ok)
                n_exp += 1
            if a.json:
                print(json.dumps({"id": j.get("id"), "type": res["type"], "prio": res["prio"],
                                  "device": res["device"], "hold_class": res["hold_class"],
                                  "reason": res["reason"], "expected": exp, "match": ok}, ensure_ascii=False))
            else:
                note = "" if exp is None else f"   [expected={exp} {'OK' if ok else 'MISMATCH'}]"
                print(res["line"] + note)
        print(f"# scenario {sc.get('name')}: match {matched}/{n_exp}" +
              (f" ({100.0 * matched / n_exp:.1f}%)" if n_exp else ""))
        all_match += matched
        all_exp += n_exp
    if all_exp:
        print(f"TOTAL match {all_match}/{all_exp} ({100.0 * all_match / all_exp:.1f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
