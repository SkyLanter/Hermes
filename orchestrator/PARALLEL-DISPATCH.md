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
- there is no pre-estimate and no config RAM reserve; the hard reserve is 1.2 GB of real free memory when the report carries it: a worker is eligible on its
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

## Review fixes (DeepSeek review round 1)

- Forbidden/head detection now normalizes aliases (case, spaces, underscores, FQDN and prefix
  suffixes like `scar.lan`, `acer-pc`, `Scar.LAN` in name, ssh or hostname) in `can_take`,
  `launch` and `pick`.
- A selectable `local: true` device is refused by `can_take` and `launch` (a local device would
  run the job on the head NUC 1 machine), and `tick()` never probes Scar, Acer, the head or
  local devices before dispatch.
- `cfg()` runs `sanitize_cfg()`: `ram_gate_pct` is clamped to `RAM_GATE_MAX` (92) and `max_jobs`
  to `MAX_JOBS_PER_DEVICE` (14); an explicit `max_jobs: null` or any invalid `max_jobs` fails closed
  to 0 (no jobs on that device), while an absent `max_jobs` stays unlimited and is capped at 14 by
  `_job_cap()`. `DEFAULT_CFG` therefore omits `max_jobs` on its devices. `can_take()` always gates
  launches on the single fixed 92% `RAM_GATE_MAX` live reading and never on the per-device
  `ram_gate_pct` value, so a sanitized 0 there does not block launches. `DEFAULT_CFG` now ships
  `min_loops: 5, max_loops: 5`; `max_loops` is capped at 10 and a window with
  max_loops below min_loops makes `review()` refuse to pass (fail closed).
- Remote worker report and inbox rename through ssh send PowerShell as
  `powershell -NoProfile -EncodedCommand <base64 UTF-16LE>`, which is safe whether the remote ssh
  shell is cmd.exe or PowerShell (no outer shell quote or $variable expansion), and exit with the
  real command status.
- Round 2: `ssh_host()` strips user@, :port, [brackets], trailing dot and case before the
  forbidden/head checks, so `user@scar:22`, `[scar]` and `user@acer.example.com:22` are refused.
  An ssh target itself is only `[user@]host` or `[user@][IPv6]`: `has_remote_ssh()` refuses
  whitespace, control characters, a leading dash, `/`, any `:port` and multiple `@` (set ports
  in `~/.ssh/config`). `report()`, `push_brief()`, `pull_results()` and `kill_pid()` refuse
  forbidden, head, local and malformed (non-dict or no-ssh) devices, and `push_brief()` /
  `pull_results()` also refuse unsafe job keys (`[A-Za-z0-9._-]+`, no `..`). `launch()` refuses
  an unknown or malformed device entry instead of crashing, and `can_take()` refuses a non-dict
  device entry as "malformed device". `sanitize_cfg()` maps out-of-range review numbers to
  safe values: finite pass_score/min_loops above 10 are kept (rounded up); +Inf or float
  overflow such as 1e400 becomes 11, max_loops +Inf becomes 10, negative or negative-overflow max_loops becomes 0, negative
  pass_score/min_loops clamp to 9/5, and non-numeric values reset to 9/5/5; max_loops below
  min_loops is kept and `review()` then refuses to pass. An existing `config.json` with the
  old `max_loops: 2` must be raised to at least 5 before deploy, or every self-review fails to
  needs-fix. `review()` treats a pass_score that cannot be converted to float (huge int) as
  +Inf, so it fails closed without crashing, and only accepts a self-score in 0..10 that is at
  least pass_score (a reported 11/10 never passes).
- Round 3: the review gate config can only be tightened (enabled always true, mode hermes-self,
  pass_score >= 9, min_loops >= 5; non-numeric pass_score/min_loops reset to 9/5 and non-numeric
  max_loops resets to 5; max_loops is capped at 10). Review mode is always forced to hermes-self
  (the only reviewer implemented), so another configured mode is intentionally normalized to
  hermes-self and that is covered by tests.
  `ssh_host()` and `is_head_device()` treat localhost, 127.0.0.1 and IPv6 loopback (::1,
  [::1]:22) as the head NUC 1, so loopback devices are refused in can_take, launch, pick,
  report and push_brief.
- Round 4: non-dict review config (false, null, list) is replaced with the shipped on/5/5/9
  review settings; non-dict devices becomes empty (no eligible workers). Numeric limits round to
  the stricter side and never raise an operator ceiling (max_jobs 0 or invalid stays 0; max_loops
  below min_loops is kept so the gate fails closed). Loopback detection uses ipaddress for any
  loopback/unspecified IPv4/IPv6 form and IPv4-mapped IPv6 (127.0.0.2, 0::1, ::0001, ::ffff:127.0.0.1).

## Language (Rust rule)

The dispatcher (`device-router/dispatcher.py`) is an existing live Python program copied into
the repo as a snapshot; this PR rebases the parallel-dispatch and head-guard hunks onto that
snapshot and adds Python tests. The orchestrator and its tests are also existing Python. A Rust
rewrite of the live dispatcher would change the worker protocol and deployment on every NUC and
is a separate project, so the changes stay in the repo's existing Python with the same stdlib
only convention.

Deploy note: the router now refuses local devices, including `nuc` (the head), so drain or
finish any job still recorded on `nuc` before deploying this dispatcher snapshot; it will be
requeued after `offline_requeue_s` and its old process will not be killed. Check the live
`config.json` before deploying: any existing `max_loops: 2` must be raised to at least 5 or every
self-review ends in `needs-fix`, and any explicit `max_jobs: null` now fails closed to 0 (remove
the key to use the 14 cap, or set a positive number), so a device with `max_jobs: null` would take
no jobs at all. This migration is enforced at startup: `sanitize_cfg()` logs a loud
`CFG-REVIEW-WINDOW max_loops X < min_loops Y` line on every config load while the window is
inconsistent, and `review()` fails closed to `needs-fix` for every job until it is fixed.
Also note: `has_remote_ssh()` now refuses any ssh target containing `:port` (for example
`user@nuc2:22`); set ports in `~/.ssh/config` instead, and update any device entry that used
`host:port`.

Round 5 (DeepSeek 1214 FAIL fixes at head 7d9f3e3):
- Local-device policy is settled: local devices are refused everywhere (report, push_brief,
  pull_results, kill_pid, remote_report_args, can_take, launch, refresh_reports). Dead local copy
  branches in report/push_brief/pull_results and the dead timeout ternary in report are removed.
- `kill_pid(name, dev, pid)` callers (cancel_job, supersede in launch, collect stall/timeout) all
  pass the device name.
- `pull_results()` returns True only when every scp copy succeeds; failures are logged and False
  is returned (the collect caller logs an incomplete pull and keeps its state logic).
- `refresh_reports()` probes a disabled remote worker only while it still owns a running job;
  idle disabled devices are not probed (a test covers the no-probe case).
- `launch()` / `_prepare_launch()` checks dropped state first, then validates the job id before
  any `SHARED / id` path use. A contained folder id (no separators, drive, dot or parent
  segments) fails through `fail_job()` so status.json and the FAILED notice are written; an id
  that could escape SHARED writes no job-dir files but still saves state and sends the notice.
- New tests cover malformed device entries, local refusal, missing ssh target, forbidden aliases,
  refresh_reports skipping refused devices and down_since initialization, the `max_loops <
  min_loops` fail-closed review window (needs-fix reason and review.md pass rule), explicit
  `max_jobs: null` fail-closed behavior, and the forced review mode note.

Round 6 (DeepSeek 1214 FAIL fixes at head 8111c27):
- Containment is enforced for syntactically valid job ids too: `_prepare_launch()` fails closed
  whenever `_safe_contained_id()` is false, before any launch or job-dir write, so a
  `SHARED/<id>` symlink or junction pointing outside SHARED can never receive status.json.
- `_safe_contained_id()` refuses every Windows-invalid path character (`? * < > | "`), control
  characters and folder names longer than 255 characters, alongside separators, drive colon,
  trailing dot and reserved device names. Unsafe ids take the no-job-dir failure path (state and
  notice only).
- `remote_report_args()` applies the same forbidden/head/local/malformed device guards as
  `report()`, so a direct caller cannot build an ssh command for Scar, Acer, NUC 1, a local device
  or a loopback host.
- The review-window migration is an enforced deploy step: the window is never raised silently,
  `sanitize_cfg()` logs `CFG-REVIEW-WINDOW max_loops X < min_loops Y` on every load, `review()`
  fails closed, and the deploy note above requires raising any existing `max_loops: 2`.
  Breaking config change: an explicit `max_loops: 0` (or a negative number) clamps to 0 and
  every self-review ends in needs-fix until the deployed config raises it to at least
  `min_loops`. An explicit `max_loops: null` or non-numeric value resets to the shipped default
  5 (and a huge positive overflow clamps to the 10 ceiling), so it only passes when
  `min_loops <= 5`; an absent `max_loops` also defaults to 5 through `sanitize_cfg()`. The
  shipped `DEFAULT_CFG` and example config use `min_loops: 5, max_loops: 5`. `review()` uses
  the same normalization for a direct caller (pass_score >= 9, min_loops >= 5, ceil) and never
  crashes on malformed values.
- New tests 91-94 cover the junction/symlink escape, Windows-invalid and over-long ids with no job
  folder written, `remote_report_args()` refusals, and the migration log line.

## Tests

    python -B -m unittest discover -s orchestrator/tests -p "test_*.py" -v
    python device-router/tests/test_parallel_dispatch.py

Observed on the branch after merging latest main: the orchestrator suite runs 374 tests with one
error in test_pr_review_loop (`test_review_cleans_prompt_dir_when_command_fails`, review_runner.command
AttributeError under full discovery); the same command on latest main (5ad1c78) gives the identical
374 tests, 1 error, so it is pre-existing and unrelated to this PR. The dispatcher suite
(`device-router/tests/test_parallel_dispatch.py`) runs 132 tests, OK on the branch after the last
code change, covering parallel dispatch,
head-guard, forbidden-alias, local-device refusal, loopback, config-sanitize, remote-command,
review-window and pull-failure paths, stdlib only. The CI workflow commands (dispatcher never-idle,
same-pass parallel launch, RAM gate and gateway spawn, orchestrator self-loop, review signature,
lint, secret scan) all exit 0 on this head.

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
  retry and 3-try failure). Run the full orchestrator suite with the command above.
