# Self-healing orchestrator tick

`orchestrator/self_heal.py` runs from `orchestrator.advance()` at the end of every tick, so
every tick path (one-shot, `--watch`, `--live-queue`, the proactive brain and `orch_loop.py`)
inspects the live state and repairs reversible failures before going back to sleep.

## What every tick inspects

| Surface | Source (default) | Failure detected | Repair |
|---|---|---|---|
| Locks | `orchestrator/*.lock`, queue `*.lock`, inbox `*.claim`, config `locks` | lock or claim whose holder pid is dead; aged claim files | delete the stale lock file (a live holder pid is never cleared) |
| Worker gateways | `orchestrator/self-heal-config.json` `gateways` or `gateways/<name>/` | missing or stale heartbeat, dead pid, stale gateway lock | clear the stale lock, write an intake request marker (`orchestrator/intake-requests/<name>.json`) |
| Queue | `queue/*.md`, `orchestrator/inbox/*.retry` | brief older than `queue_stall_s` with no pickup; retry marker parked more than `retry_marker_max_wait_s` | re-touch the brief (router picks it again), reset the retry marker to now, call the resume hook |
| Blocked pieces | `orchestrator/plans/*.json` | plan blocked by a transient failure (same guard and shared cap as `workflow_auto.relaunch_block_reason`) | flip the plan back to `running`, count the attempt in `hyper-state.json` |
| Open PRs | `orchestrator/prs.json`, `review-signatures.json` | open non-draft PR whose head sha has no passing review and no active review | write the `pr-review-<num>-<sha8>.md` brief into the queue (same text as `hyper_wire.HostOps.review`), with a cooldown after failed attempts |
| Dispatcher log | `dispatcher.log` next to the queue, or config `dispatcher_log` | recent error line while briefs are queued | resume routing (`resume` hook), with a cooldown keyed to the error line |
| Goals | `GOALS.md` at the root or orchestrator dir, or config `goals` | missing or empty goals file | reported as an unfixable finding (no automatic file creation) |

Two gateways are covered by default when their dirs exist: `nuc2` and `nuc3`. The self-heal
never starts, stops, restarts or kills a process or machine. It only edits or removes local
files. `orchestrator.lock` and `orch-loop.lock` are OS byte locks with no pid, so they are
never age-cleared.

## Output

- `orchestrator/self-heal.json`: `runs`, `last_at`, and `last` (findings, repairs, checks,
  healthy, smooth, repaired).
- One log line per repair: `SELF-HEAL <surface> <action> ok=True: ...`.
- Standalone: `python orchestrator/self_heal.py --root <root> [--queue <dir>] [--json]`
  exits 0 when smooth, 1 otherwise.

## Config

`orchestrator/self-heal-config.json` (optional, all keys optional):

```json
{
  "gateways": {
    "nuc2": {"heartbeat": "C:/path/heartbeat.json", "pid": "C:/path/gateway.pid", "lock": "C:/path/gateway.lock"},
    "nuc3": {"heartbeat": "C:/path/heartbeat.json", "pid": "C:/path/gateway.pid", "lock": "C:/path/gateway.lock"}
  },
  "dispatcher_log": "C:/AI/device-router/dispatcher.log",
  "goals": "C:/path/GOALS.md",
  "locks": ["C:/extra/lock"],
  "lock_stale_s": 900,
  "queue_stall_s": 300,
  "gateway_stale_s": 180,
  "review_cooldown_s": 300,
  "retry_marker_max_wait_s": 300
}
```

## Tests

`python -m unittest tests.test_self_heal -v` (14 tests). Simulated failures prove
detection and repair with logs for: queue stall, stuck retry marker, stale lock with live
holder kept, stale gateway heartbeat/pid/lock, transient blocked piece vs sticky and capped
piece, missing review trigger, review launch cooldown, dispatcher log error, goals checks,
bad input, and real `orchestrator.advance()` runs that repair a queue stall and a stale lock.

## Language rule

Python, on purpose: the orchestrator is Python and `advance()` calls `self_heal.tick()` in
process on every tick; a Rust helper would add a build step and a subprocess per tick for no
gain. No new dependencies (stdlib only).
