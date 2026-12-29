#!/usr/bin/env python3
"""Fast PR review chain: drain the PR review queue in one run.

The durable engine (orchestrator/pr_review_loop.py) advances one PR per tick, so a PR
needs three or more scheduled runs (DeepSeek 1214 review, Sonnet 5.6 review on the same
head SHA, merge). This chain runs the engine over every listed PR and repeats passes
until no PR moves, so one run drains the whole queue.

Review calls for different PRs run in parallel inside the RouterPlus limits:
20 requests in flight and 300 requests per minute. Both reviews still run on the same
head SHA (DeepSeek 1214 first, then Sonnet 5.6), and the 3-round fix rule, the conflict
rule and the merge gate stay in the engine.

Invocation:
  python orchestrator/pr_chain.py drain --repo SkyLanter/Hermes --state <state.json>
        [--config <cfg.json>] [--prs 12,13,...] [--max-rounds 12]
        [--max-parallel 20] [--rate 300] [--max-seconds 0]

Exit codes: 0 = every PR is progressing, waiting or done, 2 = at least one PR is blocked,
1 = usage/config/state error. stdout is always one JSON object.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import pr_review_loop as engine  # noqa: E402
import pr_review_loop_cli as cli  # noqa: E402

DEFAULT_MAX_ROUNDS = 12


def step_acted(step):
    """True when a step moved the PR forward (not busy, waiting, done, blocked or closed)."""
    return isinstance(step, dict) and step.get("event") not in engine.NO_PROGRESS_EVENTS


def drain(loop, numbers, max_rounds=DEFAULT_MAX_ROUNDS,
          max_workers=engine.ROUTERPLUS_MAX_IN_FLIGHT,
          max_requests_per_min=engine.ROUTERPLUS_MAX_REQUESTS_PER_MIN,
          max_seconds=0, limiter=None, clock=None):
    """Run parallel passes over every listed PR until no PR moves or max_rounds is hit.

    A pass advances each PR by one step; review steps for all ready PRs run in parallel
    inside the RouterPlus limits, then fix and merge steps run one at a time. The loop
    stops early when a pass has no acted step, the state lock is busy, or max_seconds
    (when > 0) is used up.
    """
    clock = clock or time.monotonic
    limiter = limiter or engine.RateLimiter(max_requests_per_min)
    start = clock()
    rounds = 0
    acted_total = 0
    last = None
    stop_reason = "max_rounds"
    while rounds < int(max_rounds):
        if max_seconds and clock() - start >= float(max_seconds):
            stop_reason = "max_seconds"
            break
        res = loop.tick_parallel(numbers, max_workers=max_workers,
                                 max_requests_per_min=max_requests_per_min, limiter=limiter)
        rounds += 1
        last = res
        if res.get("busy"):
            stop_reason = "busy"
            break
        acted = sum(1 for p in res.get("prs", []) if step_acted(p.get("step")))
        acted_total += acted
        if acted == 0:
            stop_reason = "settled"
            break
    prs = last.get("prs", []) if last else []
    return {"ok": True, "rounds": rounds, "acted": acted_total, "stop_reason": stop_reason,
            "updated_at": last.get("updated_at") if last else None, "prs": prs}


def cmd_drain(args):
    cfg = cli.load_cfg(args)
    if not cfg.get("repo"):
        raise ValueError("--repo is required")
    adapters = cli.LiveAdapters(cfg["repo"], cfg)
    loop = engine.PrReviewLoop(args.state, adapters, cfg)
    res = drain(loop, cli.parse_prs(args.prs, cfg),
                max_rounds=args.max_rounds, max_workers=args.max_parallel,
                max_requests_per_min=args.rate, max_seconds=args.max_seconds)
    blocked = [p["number"] for p in res["prs"] if p.get("status") == "blocked"]
    res["blocked"] = blocked
    print(json.dumps(res, indent=2))
    return 2 if blocked else 0


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fast PR review chain (parallel multi-PR drain)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("drain", help="drain the PR review queue in one run")
    d.add_argument("--repo", default="", help="owner/name, e.g. SkyLanter/Hermes")
    d.add_argument("--state", required=True, help="path to the JSON state file")
    d.add_argument("--config", default="", help="optional JSON config path")
    d.add_argument("--prs", default="", help="comma list; default: config priority_prs")
    d.add_argument("--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS,
                   help="max parallel passes in one run (default %d)" % DEFAULT_MAX_ROUNDS)
    d.add_argument("--max-parallel", type=int, default=engine.ROUTERPLUS_MAX_IN_FLIGHT,
                   help="max review calls in flight (capped at %d)" % engine.ROUTERPLUS_MAX_IN_FLIGHT)
    d.add_argument("--rate", type=int, default=engine.ROUTERPLUS_MAX_REQUESTS_PER_MIN,
                   help="max review requests per minute (default %d)" % engine.ROUTERPLUS_MAX_REQUESTS_PER_MIN)
    d.add_argument("--max-seconds", type=float, default=0,
                   help="stop starting new passes after this many seconds (0 = no limit)")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "drain":
            return cmd_drain(args)
    except (engine.StateError, cli.AdapterError, ValueError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    return 1


if __name__ == "__main__":
    sys.exit(main())
