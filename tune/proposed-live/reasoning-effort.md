# B5 proposed-live: per-job-type reasoning effort

Boss approved 2026-12-17 00:16 PT: MAX reasoning for hard jobs (game builds, Unreal C++ work, Blender
modeling/scripts, debugging/fix jobs, Hermes self-review/self-check step); NORMAL (today's default)
for easy jobs (writing, file/admin, research) and chat with Boss. Model stays DeepSeek V4.1 Flash 1214,
provider order unchanged, never Nebius.

## What changed (repo-B, branch tune-B, tag [B5])

| File | Change |
|---|---|
| `tune/config-b/job-types.json` | `"reasoning"` per type: `max` for game-build, game-polish, coding, review; `normal` for game-design, game-packaging, writing, research, default. |
| `tune/tools-b/jobtypes.py` | `reasoning_for(type)`, `reasoning_args(brief)` -> `["--reasoning","max"]` or `[]`; validation of `reasoning`; header lines (`review: no`, `kind:`) excluded from keyword scoring; hard-dev keyword rules (unreal, unreal engine, ue5/ue4, c++, cpp, blender, bpy; debug/traceback/stack trace/crash/bug/fix) promote a no-kind brief to coding/max, but writing/marketing briefs (article, blog, newsletter, marketing, campaign, seo, press release, copywriting, ad copy, brochure, flyer, tagline, slogan, landing page, funnel, draft, essay, outline) are never promoted by a stray "fix". Review/research/game briefs keep their own (already max or normal) type. |
| `tune/test-dispatcher/worker.py` (repo copy only) | Extends the B4/B4b hook: `build_hermes_cmd` appends `reasoning_args(brief_text)` after the trim args; logs `REASONING <key> type=<t> effort=<max|default>`; any error logs `fallback to old cmd` and adds nothing. Safe fallback: if a run exits non-zero and its output/err text names `reasoning_effort` AND argv carried `--reasoning`, the worker retries the job ONCE without `--reasoning` (state gets `reasoning_retry: true`), so a provider 400 cannot kill a job. |
| verify-guard (test profile `hermes-tune` only) | `llm_request_middleware` never lowers an effort Hermes already set higher (max/xhigh/ultra kept) and uses `thinking_effort: max` for hard chat turns. For device-router job briefs the plugin reads the brief's job type and keeps NORMAL jobs at Hermes' default `medium` while forcing MAX jobs to `max`; this works even when a shared gateway hides the worker's `HERMES_DEVICE_ROUTER_JOB` env var (the test profile's running gateway does exactly that). Env-only job runs keep the worker-hook effort. Patched files saved in `tune/profile-plugins/verify-guard/{__init__.py,settings.yaml}`. |

Unchanged: model/provider routing, refusal-router, chat with Boss in the live default profile gateway,
the deployed test worker (`C:\AI\shared\hermes-tuning\test-dispatcher\worker.py` still has no B4/B4b/B5
hook), and `C:\hermes\home\plugins\verify-guard` (live) and other profiles.

## Evidence (see `evidence\reasoning\` in the job folder)

- `run2-hard/`: argv built by the repo hook ends `... -s job-runbook,self-check-before-submit --reasoning max`.
  Fresh cloned hermes-tune home loaded patched verify-guard; log: `THINK HARD ... why=long(5689)
  hermes_sent={'reasoning_effort': 'max'} -> thinking=enabled reasoning_effort=max kept=1 configured=max
  job=1 job_effort=max`; usage.json api_calls=5, reasoning_tokens=2322.
- `run2-easy/`: argv ends `-s job-runbook` (no `--reasoning`). Log: `THINK HARD ... why=long(5691)
  hermes_sent={'reasoning_effort': 'medium'} -> thinking=enabled reasoning_effort=medium kept=1
  configured=max job=1 job_effort=normal`; usage.json api_calls=6, reasoning_tokens=2329.
- `hard/` + `easy/` (run 1): same argv against the CURRENTLY RUNNING hermes-tune gateway. It still has
  the pre-B5 plugin code in memory (it is this job's own gateway and was not restarted); it showed the
  exact conflict: hard `max -> max`, easy `medium -> max` (length-classified hard). This is why the
  patched plugin also detects job briefs instead of relying only on `HERMES_DEVICE_ROUTER_JOB`.
- `tests/*.out`: test_jobtypes 32 tests OK, test_skill_lint OK, test_memory_lint OK, test_curator OK.
- `worker-diff-vs-deployed.txt`: diff of repo worker vs deployed worker; only B4/B4b/B5 hook lines.

Note: `hermes -z` does NOT start a fresh process when the profile gateway is running; it attaches to
the gateway. On the test profile the gateway (pid from `gateway.pid`) was started by `hermes serve`, so
edits to plugin CODE need a gateway restart to take effect; `settings.yaml` hot-reloads. The evidence
above uses a scratch clone of the test profile (same argv, same config, patched plugin) so this job's
own gateway was not restarted.

## Self-review step

The dispatcher's `review()` / `self_review()` is a FILE gate (`gate_check` / `gate_job` parses
`done.json`, `result.md`, ledger, QA files); it makes no LLM call, so there is no reasoning effort to
set for the gate itself. Hermes's own self-review/self-check loop runs inside the job's own run, so it
inherits the job's `--reasoning max` (hard types) automatically. If the gate ever sends a fix loop by
requeueing the job, the job keeps its kind (coding/review -> max; writing -> normal). If a separate
LLM reviewer (`hermes-self`) is added later, run it with kind `review` or append `--reasoning max`.

Chat with Boss runs in the live default profile gateway; B5 does not touch it (stays normal/today's
behaviour).

## Merge-time steps (not done in this test job)

1. Worker hook (live device-router worker, not the test dispatcher):
   - Back up the live `worker.py` and `job-types.json`/`jobtypes.py` copies first.
   - Copy `repo-B\tune\test-dispatcher\worker.py` over the live worker, and copy
     `repo-B\tune\tools-b\jobtypes.py` + `repo-B\tune\config-b\job-types.json` to the deployed
     `tools-B\` / `b\config\` locations the live worker imports (`C:\AI\shared\hermes-tuning\tools-B`,
     `C:\AI\shared\hermes-tuning\b\config` in the test copy; adjust to the live path if different).
   - Restart the worker process (worker is a long-lived loop; the hook is loaded per process).
   - Rollback: restore the backed-up worker/tools/config files and restart the worker.
2. verify-guard on the job profiles: `hermes-slave` and the laptop helpers (`hermes-slave`-style job
   profiles), NOT the Retarded Hermes chat profile (default) unless Boss decides otherwise.
   - For each target profile: back up `plugins\verify-guard\__init__.py` and `settings.yaml` into
     `b\backups\verify-guard-<time>\<profile>\`; copy
     `repo-B\tune\profile-plugins\verify-guard\__init__.py` and `settings.yaml` (thinking_effort: max)
     into the profile's `plugins\verify-guard\`.
   - The plugin CODE change needs the profile's gateway/server to be restarted in a maintenance window;
     settings.yaml hot-reloads. Check the new log lines after restart: `THINK HARD ... kept=...
     configured=max job=... job_effort=...`.
   - Rollback for the TEST profile done now:
     `cp "C:\AI\shared\hermes-tuning\b\backups\verify-guard-20261217-004659\__init__.py" "C:\hermes\home\profiles\hermes-tune\plugins\verify-guard\__init__.py"`
     `cp "C:\AI\shared\hermes-tuning\b\backups\verify-guard-20261217-004659\settings.yaml" "C:\hermes\home\profiles\hermes-tune\plugins\verify-guard\settings.yaml"`
     (then restart the hermes-tune gateway if the code was loaded).
3. Fallback: implemented in the worker (`_b5_reasoning_rejected` / `_b5_strip_reasoning` /
   `_b5_reasoning_fallback`): only on non-zero exit + error text naming `reasoning_effort` + argv had
   `--reasoning`, retry once without the flag. Known provider levels: OpenCode Go none/minimal/low/
   medium/high/xhigh/max; GOAT off/low/medium/high/xhigh/max; OpenKodo accepts max. Never send an
   unknown level.

## Review notes / open items

- `hermes-tune`'s running gateway still has the pre-B5 plugin code until its next restart (not done
  here: it hosts this job). `settings.yaml` is already hot-reloaded to `thinking_effort: max`.
- The plugin's job-effort detection imports the deployed `tools-B` jobtypes and falls back to the
  brief's `kind:` header if that import fails.
- Chat hard turns in the TEST profile now get `thinking_effort=max`; chat in the live default profile
  is unchanged.
- Keyword rules only promote when the weighted classifier would otherwise pick coding/default; a
  review/research/writing/game header or strong signal is preserved.
