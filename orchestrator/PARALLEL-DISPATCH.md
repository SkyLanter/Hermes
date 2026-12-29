# Orchestrator parallel dispatch

Boss's goal: pick everything and start everything in parallel instead of queued.

## What changed in orchestrator/orchestrator.py

- `MAX_SUBAGENTS` is 64, a plan-size sanity bound only; there is no per-worker job cap. The device router fills
  both workers in parallel waves until a real live RAM reading reaches 92%, so a plan is never shrunk to fit an
  imaginary slot count. Briefs over current worker room stay in the shared queue file until the router launches
  them.
- The manager prompt tells the planner to use as many non-overlapping phase 1 pieces as are useful, that phase 1 pieces all go out at once, and that a piece may carry `needs: [1-based piece numbers]` to wait only for the pieces it truly needs.
- `validate()` keeps the optional `needs` list per piece, sorted and de-duplicated. Entries must be integers (1-based piece numbers) that name a piece in an earlier phase, whatever its position in the list; booleans, strings, floats, out-of-range numbers, same-phase or later-phase targets, `null` and non-list values raise a clear error. An omitted `needs` stays `None` so the old phase gate still applies; an explicit `needs: []` means no wait. Every dependency moves to a strictly earlier phase, so dependency cycles are impossible.
- `dep_stems(plan, brief)` returns the stems a piece depends on: the named pieces when `needs` is present, otherwise every piece in an earlier phase (the old phase rule, kept for plans that do not use `needs`).
- `piece_ready(plan, brief, passed)` is true as soon as every dependency has passed. Phase 1 pieces and pieces with `needs: []` are ready immediately.
- `advance()` queues every brief whose own inputs have passed in the same tick. A ready phase 2 checker now starts the moment its named input passes instead of waiting for the whole phase 1 to drain. A brief whose earlier run folder exists is marked queued and never queued twice.
- The inline results in a brief carry only the results of that piece's own dependencies.
- `process_inbox(..., on_plan)` calls a hook right after a new plan is saved. `main()` advances once before any slow manager call and again after each plan is made, so ready pieces never wait behind inbox planning.
- The proactive-v2 budget and retry backoff in `advance()` are preserved.

## Safety invariants kept

- No two pieces are asked to write the same file (prompt rule: no overlap, no same file).
- A piece without `needs` keeps the old phase gate, so work that genuinely needs earlier output still waits.
- The crash-safe guard stays: an existing brief file or job folder means the piece is never queued a second time.
- Proactive budget and `not_before` backoff still apply before anything is queued.

## Companion router change

The same finished job result (W-20261226-013209-2bad3b, shared job
20261226-013444-o-2f2f7538fa2d-p1s1) also changed device-router/dispatcher.py
so every ready queued job launches in the same tick, choosing the least-loaded
eligible worker, with a 92% RAM ceiling. (The old 14-job cap was later removed:
Boss's rule is that the real 92% RAM reading is the only limit; see the
parallel wave section below.)
That change is now in this PR as `device-router/dispatcher.py`, rebased onto
the current live dispatcher snapshot (52582 bytes, sha256 85a9e676...) instead
of the stale Dec 16 14:12 snapshot (48759 bytes) the staged patch used.

The rebase also adds the head guard: the head NUC 1 device (device key `nuc` or
`nuc1`, any ssh/hostname alias of those, or any device marked `head` or
`role: head`) is refused in `can_take()` and never returned by `pick()`; the
direct `launch()` path refuses it too. Scar and Acer stay refused in
`can_take()`, `pick()` and direct `launch()`. The shipped `DEFAULT_CFG` now
lists workers `nuc2` and `nuc3` only (primary `nuc2`, difficulty map on both),
so a fresh config has eligible workers instead of only the head and forbidden
machines. Workers (`nuc2`, `nuc3`) keep the parallel pick behaviour:
least-loaded eligible worker, fresh RAM reading after every launch, 92%
ceiling, 14 jobs per worker cap.

## RAM gate rework (W-20261226-154312-2a1573): 92% live reading only

The device-router RAM gate is now driven only by a fresh live RAM reading taken
after each individual launch, checked against the single `RAM_GATE_MAX = 92.0`
threshold. Removed from `device-router/dispatcher.py`:

- the soft avoid marks and the avoid lock (`avoided` state, `mark_avoid`,
  `is_avoided`, `prune_avoided`, `avoided_map`, `note_device_failure`,
  `note_device_ok`, `avoid_mark_s`, `avoid_after_failures`); a past failure or an
  `avoid_device` header never marks or reorders a worker;
- the age-based pending hold and the `pending_ttl_s` config key; a pending name
  never projects RAM and never affects routing (can_take/pick), while a pending
  name for a still-running attempt still blocks requeue so a live piece is not
  dispatched twice;
- there is no pre-estimate and no RAM reserve: a worker is eligible on its
  fresh live reading under 92% and nothing softer.

- There is no avoid cooldown after a dead dispatch. Residual risk, accepted for
  this live-reading-only gate: a worker whose gateway is down but whose worker
  report still shows a healthy worker and low RAM stays eligible, and because
  each dead dispatch fails fast to needs-fix with no retry, repeated jobs can be
  used up on that worker until an operator fixes the gateway or the report goes
  offline. Avoid marks are not used to hide this; the mitigation is the live
  worker report (`worker_alive`, fresh RAM reading) and operator action.

`orchestrator/orchestrator.py` no longer writes an `avoid_device` header into
retry briefs. Tests in `device-router/tests/test_parallel_dispatch.py` assert
the removed paths are gone, failures never lock a worker out, an `avoid_device`
header never diverts a job, and a post-launch 93% reading stops further launches
in the same tick.

## Tests

    python -B -m unittest discover -s orchestrator/tests -p "test_*.py" -v
    python device-router/tests/test_parallel_dispatch.py

The orchestrator suite has 20 tests; the dispatcher suite has 24 parallel
tests plus 11 head-guard and forbidden-device tests for NUC 1 rejection,
Scar/Acer refusal (can_take, pick and direct launch), default config worker
targets and worker acceptance (35 total), stdlib only.

`DEFAULT_CFG` marks `nuc` as `head` and routes `balance_devices` and
`difficulty_map` to workers `nuc2` and `nuc3`, so a missing or partial
config.json still has eligible workers instead of only the refused head and
forbidden Scar/Acer.

## Swarm splitting (Boss 12/26: max useful parallel pieces, independent check piece, disjoint ownership)

- Manager prompt (`PROMPT`): old wording "No minimum, no quota. One small task = 1." is gone.
  It now orders a swarm split: as many useful, independent, non-overlapping pieces as the workers
  can hold (plan sanity bound `MAX_SUBAGENTS` = 64; the router fills both workers until the real 92% RAM
  gate), all independent work in phase 1 so both workers fill at once, never one giant piece when two or more
  useful pieces exist. A single work piece is only
  allowed for a truly atomic one-file change and needs `"atomic": true` plus the reason in `reason`.
- Every job that changes or produces anything must include an independent check piece
  (`"check": true`, or `kind: "review"` in phase 2 or later, with `"needs"` naming the work pieces
  and its own `owns` output folder such as `qa/check/`). A phase-1 `kind: "review"` piece is an
  ordinary work piece unless it sets `"check": true`; `"check": false` always marks work. The
  checker never writes work files and reports Verdict: PASS/FAIL.
- File ownership: every piece lists its files or folders in `"owns"`; empty owns is rejected by
  `split_check`. `validate()` rejects root, absolute and `..` paths and canonicalizes variants
  (backslashes, `./`, `//`, case) before comparing. `owns_overlap(a, b)` is the shared check: same
  file, parent/child folder, brace alternatives (`src/{a,b}.py`), glob-vs-file match and glob-vs-folder
  containment for `*`, `?` and `**`. Square brackets are literal path characters (`app/[id]/page.tsx`
  never collides with `app/about/page.tsx`). Shared ownership is allowed only when one piece depends on
  the other (for example a phase-2 merge editing a phase-1 file); check pieces never share a work file.
- `split_check(plan)` (the splitter gate, run in `ask_manager` after `validate`) rejects a plan with
  no independent check piece, a check piece in phase 1 or with `needs: []` or with no work piece in `needs`,
  a check piece that does not cover every work piece (every work piece must be in some check's `needs` or in
  an earlier phase the check waits for), one work piece without `"atomic": true` and a reason, and
  `"atomic": true` on anything larger than one concrete file with an extension (no folder, glob or brace).
  A rejection is fed back to the manager as "Your previous answer was rejected: ..." so it retries.
- `brief_text()` writes a `FILES YOU OWN: ...` line into every worker brief so the worker sees
  exactly which paths it owns (and that a check piece owns only its report path).
- Tests: `orchestrator/tests/test_swarm_split.py` (overlap variants, literal brackets, braces, dependent
  ownership, root/absolute/empty owns rejection, missing check, phase-1 check, check coverage of every work
  piece, collapsed plan, atomic one-file rule, prompt wording, brief ownership line, manager retry and
  3-try failure). CI now runs test_swarm_split, test_parallel_dispatch and test_two_worker_memory_model.


## Review fixes D1-D10 (piece o-20a2fc4a6c9f-p3s6)

- D1: `hyper_proactive.dispatch_ready` queues every ready piece when no budget is set (room_limit =
  len(briefs) + 1) and lets the router apply 92%. An explicit budget still caps.
- D2/D3: parallel wave dispatch is the default in device-router/dispatcher.py: both workers launch together,
  one piece per worker per wave, and each worker's real RAM is read again after every single launch before its
  next launch. `real_ram_only.dispatch_one_at_a_time` is false in orchestrator-rules.json and the prompt says
  parallel with a 92% real-RAM gate.
- D4: the 14-job cap is removed (config `max_jobs` optional, default none); only the 92% live RAM gate limits.
- D5: STOP, PAUSED, enabled:false and live config are checked before every wave.
- D6: checks must cover every work piece; atomic is limited to one concrete file with an extension.
- D7: braces are globs, square brackets are literal, filenames are matched by glob, dependent phase-2 edits are
  allowed, check pieces never share a work file.
- D8: START Slack notices are flushed after all launches, never between launches or before a RAM read.
- D9: test_27 now isolates the 93% reading (no job cap), test_55 asserts overlap (no wall-clock bound).
- D10: CI runs test_parallel_dispatch.py, test_two_worker_memory_model.py and test_swarm_split.py; the memory
  model tests patch PAUSED to a temp path.
