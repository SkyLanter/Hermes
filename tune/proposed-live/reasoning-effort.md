# B5 / R1-B B4 proposed-live: per-job-type reasoning effort (fail-closed)

Boss approved 2026-12-17 00:16 PT: MAX reasoning for hard jobs (game builds, Unreal C++ work, Blender
modeling/scripts, debugging/fix jobs, Hermes self-review/self-check step); NORMAL (today's default)
for easy jobs (writing, file/admin, research) and chat with Boss. Model stays DeepSeek V4.1 Flash 1214,
provider order unchanged (OpenKodo -> OpenCode Go / GOAT), never Nebius.

R1-B B4 (rework after Opus+Astra review): the old "fallback to old cmd" and "retry once WITHOUT
`--reasoning`" paths are GONE. A hard job is never launched without `--reasoning max`: a classification
error or a provider that rejects `reasoning_effort` HOLDS the job (brief stays queued / requeued) and
retries it WITH max effort. Easy coding (`kind: coding` + `difficulty: easy`, no hard criteria) keeps
normal effort; self-review passes inside any job run at max via verify-guard.

## What changed

| File | Change |
|---|---|
| `tune/config-b/job-types.json` | `"reasoning"` per type: `max` for game-build, game-polish, coding, review; `normal` for game-design, game-packaging, writing, research, default. |
| `tune/tools-b/jobtypes.py` | `reasoning_for(type)`, `reasoning_for_brief(brief)`, `reasoning_args(brief)` -> `["--reasoning","max"]` or `[]`. `reasoning_for_brief` keeps an explicitly easy coding brief (`kind: coding` + `difficulty: easy` header) at normal effort unless hard criteria apply (`_hard_dev_hit`: Unreal/UE, C++/Blender/bpy, debug/traceback/crash/bug/broken/fix); coding without a `difficulty:` header, and every other max type, stays max. Hard-dev keyword rules promote a no-kind brief to coding/max, but writing/marketing briefs are never promoted by a stray "fix". |
| `tune/test-dispatcher/worker.py` | `build_hermes_cmd` appends `_b5_reasoning_args` (`--reasoning max` for max briefs, nothing for normal), then `_b5_assert_hard_max` (last line of defence: hard brief + no max in argv -> `HoldJob`). `_b5_effort_for` raises `HoldJob` on any classification/config error (no silent fallback); `start_job` builds the command BEFORE moving the brief, so a held job's brief stays in the inbox and no job dir/state is created. `_b5_hold_after_reject`: when a run exits non-zero, argv carried `--reasoning max`, and the output/err text names `reasoning_effort`, the worker retries the SAME argv (still max) up to `B5_MAX_REASONING_RETRIES=2` times, then marks state `held` (`hold_reason`, `retry_after` = now + `B5_HOLD_BACKOFF_S=300`, overridable with `HERMES_B5_HOLD_BACKOFF_S` for tests), copies the brief back to the inbox, and the inbox loop skips it until `retry_after`. `_b5_strip_reasoning` / `_b5_reasoning_fallback` deleted. Logs: `REASONING <key> type=<t> effort=<max|normal>`, `REASONING <key> provider rejected reasoning_effort -> retry N/2 WITH --reasoning max (flag kept)`, `REASONING-HOLD <key>: ...` |
| verify-guard (`tune/profile-plugins/verify-guard/`) | `llm_request_middleware` never lowers an effort Hermes already set higher and uses `thinking_effort: max` for hard chat turns; job briefs obey the brief's effort (normal -> medium, max -> max) even when the shared gateway hides `HERMES_DEVICE_ROUTER_JOB`. **Self-review passes inside ANY job run at max**: the plugin recognises its own pre-verify/tripwire nudges (`[verify-guard] Before you tell Boss...` / `[verify-guard] Your draft reply...`) in the request messages or in `pre_llm_call`, keeps the job context, and forces `reasoning_effort=max` + `thinking=enabled` even when the job is an easy type. Log line adds `self_review=0|1`. |

Unchanged: model/provider routing, refusal-router, chat with Boss in the live default profile gateway,
and the live `C:\hermes\home\plugins\verify-guard`.

## Merge-time steps (not done in this test job)

1. Worker hook (live device-router worker): back up the live `worker.py` + tools/config first; install
   the single reconciled `tune\proposed-live\worker-reconciled.py` (see `worker-merge.md`), plus
   `jobtypes.py` / `job-types.json`; restart the worker process. Rollback: restore the backups.
2. verify-guard on job profiles: back up `plugins\verify-guard\{__init__.py,settings.yaml}` into
   `b\backups\verify-guard-<time>\`, copy the `tune\profile-plugins\verify-guard` files, restart the
   profile's gateway in a maintenance window (`settings.yaml` hot-reloads; code needs restart).
   TEST profile rollback (current):
   `cp "C:\AI\shared\hermes-tuning\b\backups\verify-guard-20261217-004659\__init__.py" "C:\hermes\home\profiles\hermes-tune\plugins\verify-guard\__init__.py"` and the same for `settings.yaml`.
3. If a provider ever rejects `--reasoning max`: the job is HELD and retried with max only; fix or switch
   the approved provider order (OpenKodo -> OpenCode Go / GOAT; never Nebius) and the held brief resumes
   after the backoff. Known provider levels: OpenCode Go none/minimal/low/medium/high/xhigh/max; GOAT
   off/low/medium/high/xhigh/max; OpenKodo accepts max. Never send an unknown level and never strip max.

## Verify commands (repo-B)

```bash
python "C:/AI/shared/hermes-tuning/repo-B/tune/tools-b/tests/test_jobtypes.py"
# Ran 37 tests ... OK  (includes: broken job-types.json -> HoldJob; hard cmd always has --reasoning max;
#  retry keeps max then holds + requeues; easy coding normal; self-review nudge in an easy job -> max)
```

## Review notes / open items

- Tests in this repo copy load `jobtypes.py` from `tune\tools-b`; the deployed `tools-B` copy is updated
  by `tools\deploy-test-B.ps1 -Part tools` (run after the code changes).
- Chat hard turns in the TEST profile get `thinking_effort=max`; live default profile chat unchanged.
- Keyword rules only promote when the weighted classifier would otherwise pick coding/default; a
  review/research/writing/game header or strong signal is preserved.

### R1-B B4 tests (machine-checked, Dec 17 2026)

- `python C:\AI\shared\hermes-tuning\tools-B\tests\test_jobtypes.py` -> 43 tests OK; includes
  classification-error hold, broken job-types JSON hold (hard job never launched without max),
  retry/provider-reject hold with max retries + requeue backoff, easy-coding normal, self-review.
- `python C:\AI\shared\hermes-tuning\repo-B\tune\profile-plugins\verify-guard\tests\test_selfreview_max.py`
  -> 5 tests OK: easy job brief keeps `medium`; `[verify-guard] Before you tell Boss...` and
  `[verify-guard] Your draft reply...` nudges inside that easy job raise the request to
  `thinking=enabled`, `reasoning_effort=max`; hard job brief is max; plain easy chat unchanged.
