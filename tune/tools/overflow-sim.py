#!/usr/bin/env python3
"""overflow-sim.py - simulate laptop overflow routing against the TEST dispatcher (read-only).

Imports the routing function from the deployed TEST dispatcher
(C:\\AI\\shared\\hermes-tuning\\test-dispatcher\\dispatcher.py by default; override with --dispatcher)
and runs four scenarios:

  1. nuc 83% + hard job        -> scar
  2. nuc 83% + easy job        -> acer
  3. scar offline + hard job   -> no device (queued / held; hard NEVER goes to the Acer, R1-C C4)
  4. scar offline + easy job   -> acer
  5. scar full (90%) + hard    -> no device (queued / held)
  6. both laptops offline      -> no device (queued / held)

If the dispatcher has the Batch C1 pure routing core (route()), the script calls route() with fabricated
device states and a fixed "all providers ok" health dict (no usage files read). If the C1 routing core is
not there yet, it falls back to the legacy D.pick() method with fabricated reports and records what that
returns. Nothing is launched, started or written: the dispatcher import only defines functions (its
module-level mkdir targets already exist) and no config/state file is modified.

Usage:
  python tune\\tools\\overflow-sim.py [--dispatcher PATH] [--config PATH] [--json]

Exit code 0 when every scenario matches its expected device, 1 otherwise.
"""
import argparse
import importlib.util
import json
import sys
import time
from pathlib import Path

DEFAULT_TEST_DISPATCHER = Path(r"C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher.py")

# Fabricated device states (percent RAM as the worker report reports it).
ONLINE: dict[str, object] = {"online": True, "worker_alive": True, "ram_gb": 16.0, "disabled": False, "running": 0,
                             "settling": False, "pending_pct": 0.0, "last_launch": 0.0}


def dev_state(online=True, ram=40.0, **kw):
    st = dict(ONLINE)
    st.update(kw)
    st["online"] = bool(online)
    st["worker_alive"] = bool(online)
    st["ram"] = float(ram) if online else None
    return st


def job(difficulty, jid=None):
    return {"id": jid or f"sim-{difficulty}", "title": f"overflow sim {difficulty}", "difficulty": difficulty,
            "type": "coding", "priority": "normal", "queued_at": 0.0, "urgent": False, "kind": "coding"}


def sim_config(cfg_mod, cfg_path):
    """Simulation config: deployed config.json when present, else the dispatcher DEFAULT_CFG, overlaid with the
    three-machine layout (NUC gate 80, laptops gate 85, easy -> acer,scar) and no holds. hard is deliberately given
    the pre-R1-C list [scar, acer] as a tripwire: the dispatcher's HARD_NEVER_DEVICES guard (C4) must never send a
    hard job to the Acer even when the config still lists it."""
    c = {}
    default_cfg = getattr(cfg_mod, "DEFAULT_CFG", None)
    if isinstance(default_cfg, dict):
        c = json.loads(json.dumps(default_cfg))
    if cfg_path and Path(cfg_path).is_file():
        try:
            user = json.loads(Path(cfg_path).read_text(encoding="utf-8-sig"))
            for k, v in user.items():
                if isinstance(v, dict) and isinstance(c.get(k), dict):
                    c[k].update(v)
                else:
                    c[k] = v
        except Exception as e:  # pragma: no cover - defensive
            print(f"warn: could not read {cfg_path}: {e}", file=sys.stderr)
    c["enabled"] = True
    c["primary"] = "nuc"
    c["nuc_first"] = True
    c["devices"] = {
        "nuc": {"local": True, "ram_gate_pct": 80, "max_jobs": 2},
        "scar": {"ssh": "scar", "ram_gate_pct": 85, "max_jobs": None},
        "acer": {"ssh": "acer", "ram_gate_pct": 85, "max_jobs": None},
    }
    c["difficulty_map"] = {"hard": ["scar", "acer"], "easy": ["acer", "scar"]}
    c["overflow_order"] = {"hard": ["scar", "acer"], "easy": ["acer", "scar"]}
    c["settle_s"] = 20
    c["reserve_gb"] = 2.0
    c["provider_health_enabled"] = False
    c["peak_hold_enabled"] = False
    c["max_jobs"] = 2
    return c


SCENARIOS = [
    ("nuc83-hard", {"difficulty": "hard"},
     {"nuc": dev_state(True, 83.0), "scar": dev_state(True, 40.0), "acer": dev_state(True, 40.0)}, "scar"),
    ("nuc83-easy", {"difficulty": "easy"},
     {"nuc": dev_state(True, 83.0), "scar": dev_state(True, 40.0), "acer": dev_state(True, 40.0)}, "acer"),
    ("scar-offline-hard", {"difficulty": "hard"},
     {"nuc": dev_state(True, 83.0), "scar": dev_state(False), "acer": dev_state(True, 40.0)}, None),
    ("scar-offline-easy", {"difficulty": "easy"},
     {"nuc": dev_state(True, 83.0), "scar": dev_state(False), "acer": dev_state(True, 40.0)}, "acer"),
    ("scar-full-hard", {"difficulty": "hard"},
     {"nuc": dev_state(True, 83.0), "scar": dev_state(True, 90.0), "acer": dev_state(True, 40.0)}, None),
    ("both-offline", {"difficulty": "hard"},
     {"nuc": dev_state(True, 83.0), "scar": dev_state(False), "acer": dev_state(False)}, None),
]


def call_route(mod, c, j, states, now):
    """C1 routing core: route(c, j, states, now, health). Returns a normalized result dict."""
    health = {"all_limited": False, "unknown": False, "providers": {}, "detail": "sim: providers ok"}
    res = mod.route(c, j, states, now=now, health=health)
    return {"device": res.get("device"), "held": bool(res.get("held")), "reason": res.get("reason", ""),
            "parts": list(res.get("parts") or []), "line": res.get("line", ""), "via": "route()"}


def call_pick(mod, c, j, states, now):
    """Legacy fallback: D.pick(c, j) with fabricated reports (no D.__init__, so no state write)."""
    d = object.__new__(mod.D)
    d.jobs = {}
    d.last_launch = {}
    d.reports = {}
    for name, st in states.items():
        if st.get("online"):
            d.reports[name] = {"ram": st.get("ram"), "worker_alive": st.get("worker_alive", True), "at": now,
                               "jobs": {}, "pending": [], "running": 0}
    # pick() reads wall clock in the legacy path; a last_launch far in the past avoids the settle guard.
    old = time.time
    try:
        setattr(time, "time", lambda: now)
        name = d.pick(c, j)
    finally:
        setattr(time, "time", old)
    return {"device": name, "held": name is None, "reason": "ok" if name else "no device room",
            "parts": [], "line": f"pick() -> {name or 'none'}", "via": "D.pick()"}


def run_sim(dispatcher_path, config_path):
    dispatcher_path = Path(dispatcher_path)
    if not dispatcher_path.is_file():
        raise SystemExit(f"dispatcher not found: {dispatcher_path}")
    spec = importlib.util.spec_from_file_location("test_dispatcher_overflow_sim", str(dispatcher_path))
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot import dispatcher from {dispatcher_path}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    has_route = callable(getattr(mod, "route", None))
    cfg_path = Path(config_path) if config_path else dispatcher_path.parent / "config.json"
    c = sim_config(mod, cfg_path)
    now = time.time()
    rows = []
    for name, jdiff, states, expected in SCENARIOS:
        j = job(jdiff["difficulty"], f"sim-{name}")
        try:
            if has_route:
                res = call_route(mod, c, j, states, now)
            else:
                res = call_pick(mod, c, j, states, now)
        except Exception as e:  # keep going for the other scenarios
            res = {"device": None, "held": True, "reason": f"ERROR {e!r}", "parts": [], "line": f"ERROR {e!r}",
                   "via": "route()" if has_route else "D.pick()"}
        ok = res["device"] == expected
        rows.append({"scenario": name, "difficulty": jdiff["difficulty"], "expected": expected or "queue (none)",
                     "got": res["device"] or "queue (none)", "pass": ok, "held": res["held"],
                     "reason": res["reason"], "parts": res["parts"], "via": res["via"], "line": res["line"]})
    return {"dispatcher": str(dispatcher_path), "routing_function": "route()" if has_route else "D.pick() (C1 route() not present)",
            "config_source": str(cfg_path), "scenarios": rows, "all_pass": all(r["pass"] for r in rows)}


def main(argv=None):
    ap = argparse.ArgumentParser(description="Simulate laptop overflow routing against the TEST dispatcher (read-only).")
    ap.add_argument("--dispatcher", default=str(DEFAULT_TEST_DISPATCHER),
                    help="path to the TEST dispatcher.py (default: deployed test dispatcher)")
    ap.add_argument("--config", default=None, help="config.json to start from (default: next to dispatcher.py)")
    ap.add_argument("--json", action="store_true", help="print the result as JSON")
    args = ap.parse_args(argv)
    out = run_sim(args.dispatcher, args.config)
    if args.json:
        print(json.dumps(out, indent=1))
    else:
        print(f"dispatcher : {out['dispatcher']}")
        print(f"routing fn : {out['routing_function']}")
        print(f"config     : {out['config_source']}")
        print("")
        for r in out["scenarios"]:
            status = "PASS" if r["pass"] else "FAIL"
            print(f"[{status}] {r['scenario']}: difficulty={r['difficulty']} expected={r['expected']} got={r['got']} "
                  f"held={r['held']} reason={r['reason']}")
            if r["parts"]:
                print("       parts: " + " | ".join(r["parts"]))
            print("       " + str(r["line"]))
        print("")
        print("ALL PASS" if out["all_pass"] else "SOME SCENARIOS FAILED")
    return 0 if out["all_pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
