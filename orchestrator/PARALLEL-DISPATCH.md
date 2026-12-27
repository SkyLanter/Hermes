# Orchestrator parallel dispatch

Boss's goal: pick everything and start everything in parallel instead of queued.

## What changed in orchestrator/orchestrator.py

- `MAX_SUBAGENTS` is 28 (14 jobs per worker on NUC 2 and NUC 3), so one instruction can fan out to both workers. Briefs over the current worker capacity stay in the shared queue file and the router launches them as soon as a worker has room, so nothing is dropped when only one worker is free.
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
eligible worker, with a 92% RAM ceiling and a hard cap of 14 jobs per worker.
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

## Review fixes kept from PR #6 branch

- `sanitize_cfg()` clamps config values (RAM gate <= 92, max_jobs <= 14, review
  max_loops >= min_loops) and bad numbers fall back to the safe default.
- Forbidden/head/local devices are never probed by `refresh_reports`, including
  names passed explicitly; `launch` refuses a `local: true` device.
- Remote worker report and inbox rename through ssh wrap PowerShell in an explicit
  `powershell -NoProfile -Command "..."` so it works when the remote ssh shell is cmd.exe.

## Tests

    python -B -m unittest discover -s orchestrator/tests -p "test_*.py" -v
    python device-router/tests/test_parallel_dispatch.py

The orchestrator suite has 22 tests; the dispatcher suite has 57 tests (parallel dispatch,
head-guard, forbidden-alias, local-device, config-sanitize, remote-command and self-review),
stdlib only.

## Review hardening (DeepSeek 1214 review)

- Head guard aliases: `user@host`, `host:port`, `head.host` and `head-1` style
  names/ssh values, numeric and `on`/`yes` truthy `head` flags, and any `role`
  that starts with the `head` token (`head`, `head-1`, `head coordinator`).
  `head: false` and `head: 0` stay eligible.
- Forbidden guard: Scar and Acer matched by name, ssh or hostname after
  stripping `user@` and `:port`, including `scar.lan` and `scar-ws` variants.
  The tick probe (`refresh_reports`) uses the same normalized alias check, so
  it never ssh-probes a forbidden or head alias.
- `pull_results()` now copies `status.json` too, so the self-review gate can
  read a worker-written `self_score` / `self_loops`. `jstatus()` keeps those
  three worker fields (`self_score`, `self_loops`, `loops`) when it rewrites
  the same `status.json` with job state.
- Self-review gate: a missing loop count no longer passes; the pass rule
  (score >= 9 and at least 5 loops) is now enforced as written, and
  `sanitize_cfg()` cannot lower `pass_score` below 9 or `min_loops` below 5.
- Forbidden guard also matches a device token that names Scar or Acer as a
  word or with a digit suffix (`scar2`, `acer1`, `my-scar`) while leaving names
  such as `scarlet` eligible; head guard also refuses `head1` / `head-1` role
  values, and `has_live_worker()` uses the same forbidden, head and local
  checks as `can_take()`.

`DEFAULT_CFG` marks `nuc` as `head` and routes `balance_devices` and
`difficulty_map` to workers `nuc2` and `nuc3`, so a missing or partial
config.json still has eligible workers instead of only the refused head and
forbidden Scar/Acer.

## Swarm splitting (Boss 12/26: max useful parallel pieces, independent check piece, disjoint ownership)

- Manager prompt (`PROMPT`): old wording "No minimum, no quota. One small task = 1." is gone.
  It now orders a swarm split: as many useful, independent, non-overlapping pieces as the workers
  can hold (up to `MAX_SUBAGENTS` = 28), all independent work in phase 1 so both workers fill at
  once, never one giant piece when two or more useful pieces exist. A single work piece is only
  allowed for a truly atomic one-file change and needs `"atomic": true` plus the reason in `reason`.
- Every job that changes or produces anything must include an independent check piece
  (`"check": true`, or `kind: "review"` in phase 2 or later, with `"needs"` naming the work pieces
  and its own `owns` output folder such as `qa/check/`). A phase-1 `kind: "review"` piece is an
  ordinary work piece unless it sets `"check": true`; `"check": false` always marks work. The
  checker never writes work files and reports Verdict: PASS/FAIL.
- File ownership: every piece lists its files or folders in `"owns"`; empty owns is rejected by
  `split_check`. `validate()` rejects root, absolute and `..` paths and canonicalizes variants
  (backslashes, `./`, `//`, case) before comparing. `owns_overlap(a, b)` is the shared check: same
  file, parent/child folder, glob-vs-file match, and conservative glob-vs-folder or glob-vs-glob
  overlap based on the folder prefix before the first wildcard segment (`*`, `?` or `[...]`).
- `split_check(plan)` (the splitter gate, run in `ask_manager` after `validate`) rejects a plan with
  no independent check piece, a check piece in phase 1 or with `needs: []` or with no work piece in `needs`,
  or one work piece without `"atomic": true` and a reason.
  A rejection is fed back to the manager as "Your previous answer was rejected: ..." so it retries.
- `brief_text()` writes a `FILES YOU OWN: ...` line into every worker brief so the worker sees
  exactly which paths it owns (and that a check piece owns only its report path).
- Tests: `orchestrator/tests/test_swarm_split.py` (33 tests: overlap variants, root/absolute/empty
  owns rejection, glob/folder/bracket overlaps, missing check, phase-1 check, phase-1 review work
  pieces, collapsed plan, atomic single + check, prompt wording, brief ownership line, manager
  retry and 3-try failure). Full orchestrator suite: 61 tests pass.
