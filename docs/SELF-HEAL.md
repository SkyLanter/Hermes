# Self-healing orchestrator tick

`orchestrator/self_heal.py` runs from `orchestrator.advance()` at the end of every tick, so
every tick path (one-shot, `--watch`, `--live-queue`, the proactive brain and `orch_loop.py`)
inspects the live state and repairs reversible failures before going back to sleep. `advance()`
passes a real `resume` callback (`orchestrator.resume_route`): it re-runs the live dispatch pass
(`hyper_proactive.dispatch_ready`) for running plans and re-touches queued briefs so the
device-router picks them up again. The resume pass uses the same guards as `advance()`: a fresh
worker preflight on every call (never the health snapshot from earlier in the tick), the
remaining shared slot allowance from `ctx["budget"]`, and it decrements that budget per
dispatched brief so the shared dispatch cap and budget guard hold across resumes too. Without
a callback the resume repair is reported `ok=False`, never a no-op success.

Lock pid parsing accepts only JSON `{"pid": N}`, a bare integer pid file, or the inbox claim form
`<pid> <timestamp>`; dependency lockfiles and timestamps are never read as pids (a bare integer
above the 4194304 pid ceiling, such as an epoch timestamp, is rejected). Config
`age_locks` entries are resolved to paths before matching, and malformed config values fall back
to defaults instead of raising. Each lock is re-checked right before unlink so a lock reacquired
between scan and repair is kept, and a blocked plan is re-read and re-guarded before resume.
A failed review (review dir with `done.json` but no passing signature for the head sha) is
relaunched after the review cooldown. `dispatcher_log.ok` is false only
while a finding is open, so a cooldown after a repair reads green.

## What every tick inspects

| Surface | Source (default) | Failure detected | Repair |
|---|---|---|---|
| Locks | `orchestrator/*.lock`, queue `*.lock`, inbox `*.claim`, config `locks` | lock or claim whose holder pid is dead; aged claim files | delete the stale lock file (a live holder pid is never cleared) |
| Worker gateways | `orchestrator/self-heal-config.json` `gateways` or `gateways/<name>/` | missing or stale heartbeat, dead pid, stale gateway lock | clear the stale lock, write an intake request marker (`orchestrator/intake-requests/<name>.json`) |
| Queue | `queue/*.md`, `orchestrator/inbox/*.retry` | brief older than `queue_stall_s` with no pickup; retry marker parked more than `retry_marker_max_wait_s` | re-touch the brief (router picks it again), reset the retry marker to now, call the resume hook |
| Blocked pieces | `orchestrator/plans/*.json` | plan blocked by a transient failure (same guard and shared cap as `workflow_auto.relaunch_block_reason`) | flip the plan back to `running`, count the attempt in `hyper-state.json` |
| Open PRs | `orchestrator/prs.json`, `review-signatures.json` | open non-draft PR whose head sha has no passing review and no active review | write the `pr-review-<num>-<sha8>.md` brief into the queue (shared text from `hyper_wire.review_brief_text`: DeepSeek 1214 first, then Sonnet 5.6 via `claude -p --model claude-sonnet-5-6`), with a cooldown after failed attempts |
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

`python -m unittest tests.test_self_heal -v` (29 tests). Simulated failures prove
detection and repair with logs for: queue stall, stuck retry marker, stale lock with live
holder kept and lock reacquired between scan and repair, configured `age_locks` string
matching, pid parsing (dependency lockfiles and timestamps never cleared), stale gateway
heartbeat/pid/lock, transient blocked piece vs sticky and capped piece (plus the guard
re-checked right before resume), missing review trigger, failed review dir with no passing
signature relaunched after cooldown, review brief text (Sonnet 5.6 shared template), review
launch cooldown, dispatcher log error and cooldown, no-callback resume reported failed,
goals checks including default missing GOALS.md, malformed config never raising, bad input,
resume route shared slot cap and budget guard (`ResumeRouteGuardTest.test_resume_respects_shared_slot_cap_and_budget`), resume route fresh health vs stale snapshot (`ResumeRouteGuardTest.test_resume_uses_fresh_health_not_stale_snapshot`), resume route persists queued flags (`ResumeRouteGuardTest.test_resume_persists_queued_flag_so_next_advance_does_not_redispatch`),
and real `orchestrator.advance()` runs that repair a queue stall and a stale lock and prove
the resume callback fires.

## Language rule

Python, on purpose: the orchestrator is Python and `advance()` calls `self_heal.tick()` in
process on every tick; a Rust helper would add a build step and a subprocess per tick for no
gain. No new dependencies (stdlib only).
