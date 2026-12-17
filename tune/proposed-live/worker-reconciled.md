# worker-reconciled (R1-B B2) - ONE worker.py for every machine

Status: PROPOSED (test copy only). Nothing merged or deployed to the live router by this job.

## Single source

- Source of truth (since REWORK1 B7 merge + B7d pin block): `C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\worker.py`
  (branch `tune-B7`, integrating `tune` at `d16a236`), sha256 `e9980567cba32b043b25b36bf8262a5faa83dc126c8c1079acead8d8fe0ef219`.
  It carries the B4/B4b/B5 hooks, C3 `resolve_job_profile`, C5 allowlist, B2 tools path and the [B7d]
  `PROVIDER_PINS` / `validate_provider_pin` / `read_provider_pin` block. Scar admission checks cover pickup and reasoning retries. Heartbeats report `busy_app` and `unreal_or_blender_running`.
- The proposed copy is `tune\proposed-live\worker-reconciled.py`. Since [B7d2]
  (commits `bfdf3e2` and `c929ceb` on branch `tune`) that file is a 5-line [B7d2] provenance header
  (source repo-B7 tune-B7 integrating `d16a236`, body sha256) followed by a body byte-identical to the source
  (`tail -n +6` sha256 equals the sha256 above). Do not edit the copy.
- REWORK1 C reported that it made **no** `worker.py` change (`tune\proposed-live\worker-patch-from-R1-C.md`:
  C1/C4 are dispatcher + tools, C2 is the laptop profile script). The C3 `resolve_job_profile` already in
  repo tune's worker is carried in this file, together with the B4/B4b/B5 hooks and the C5 allowlist,
  so the 156-line divergence between the two worker copies disappears.
- At merge the live `C:\AI\device-router\worker.py` is replaced from repo-B7 `tune\test-dispatcher\worker.py`
  per `tune\proposed-live\dispatcher-merge-plan.md` section 12 (same body as `worker-reconciled.py`);
  NUC + laptops use the same worker.

## Contents

| block | what it does |
|---|---|
| B4 tool trim `_b4_tooltrim_args` | `-t`/`-s` args from `jobtypes.build_args(classify(brief))`; any error -> `[]` (old cmd) |
| B4b call budget `_b4b_budget_line` | appends `[Call budget: N calls for this <type> job. At <80%> calls, checkpoint and wrap up: progress.md, result.md, done.json.]`; error -> no line |
| B5 reasoning `_b5_reasoning_args` / `_b5_assert_hard_max` | `--reasoning max` for hard types/briefs; fail-closed: classification error or provider reject of `reasoning_effort` raises `HoldJob` BEFORE the brief moves (brief stays queued, never marked failed); hard jobs are retried with max up to `B5_MAX_REASONING_RETRIES=2`, then held `B5_HOLD_BACKOFF_S=300` s; there is NO retry without `--reasoning max` |
| C3 `resolve_job_profile` | `-p <job_profile>` for every job; missing/empty/`default` refused |
| C5 `ALLOWED_JOB_PROFILES` | `("hermes-slave", "hermes-tune")` only. Live NUC queue jobs = `hermes-slave`; REWORK1 C C2 gave Scar/Acer the same cloned `hermes-slave` profile; TEST copy = `hermes-tune`. Anything else (unknown, `hard`, path-like/traversal names, wrong case) raises `ValueError` -> CONFIG-FAIL log, brief stays queued, never marked failed |
| B2 hook/tool path | `_b4_tools_dir(cfg)`: env `HERMES_JOBTYPES_DIR` > `worker.json` `"tools_dir"` > `LIVE_TOOLS_DIR = C:\AI\device-router\tools`. No hardcoded `tools-B` in code |
| B7d provider pins `PROVIDER_PINS` / `validate_provider_pin` / `read_provider_pin` | dispatcher-chosen pin (openkodo / opencode_go / goat) arrives as `provider_pin.json` in the job folder; worker refuses nebius, unknown providers and CLI flags that do not match the table, then appends `--provider <cli_provider> -m <cli_model>` (never `--api-key`; keys stay in the profile key_env) |

## Live tool location (default at merge)

- Default tools dir: `C:\AI\device-router\tools` holding `jobtypes.py` + `job-types.json` (the live copy of
  `tune\tools-b\jobtypes.py` and `tune\config-b\job-types.json`). `jobtypes._candidate_paths()` checks
  `HERMES_JOB_TYPES`, then `job-types.json` next to `jobtypes.py`, then the old deploy path and the repo copy.
- Override precedence: env `HERMES_JOBTYPES_DIR` (tests/rehearsals) > `worker.json` `"tools_dir"` > live default.
- TEST copy override: `worker.json` `{"tools_dir": "C:\\AI\\shared\\hermes-tuning\\tools-B"}` or the env var.
- Live `worker.json` at merge: `hermes_cmd`, `hermes_home` (`C:\hermes\home`), `job_profile`
  (`hermes-slave`), optional `tools_dir` (omit to use the live default).
- `worker.py --print-cmd <brief> --config <worker.json>` prints `job_profile`, `tools_dir`, the exact argv.

## Proof (real queue job, own temp dispatcher + worker)

Run 2026-12-17 08:14-08:15 PT on the NUC, test copy only, temp instance under this job's
`work\proof-instance` (temp `base/`, `shared/queue`, `shared/jobs-local`, copies of `dispatcher.py` +
the reconciled worker with only the path constants repointed, temp `worker.json` with
`job_profile: hermes-tune` and `tools_dir: C:\AI\shared\hermes-tuning\tools-B`, review off).
A real queue brief (`b2-proof-ping`, `difficulty: hard`, `kind: coding`) was dropped in the temp queue
at 08:14:24 and executed by the real `hermes` CLI in profile `hermes-tune`:

- dispatcher: `QUEUED 20261217-081424-b2-proof-ping difficulty=hard review=False ... contract=hermes-done/1`
  -> `ROUTE ... -> nuc` -> `START ... on nuc (key 20261217-081424-b2-proof-ping__a1, difficulty hard ...)`
  -> `DONE 20261217-081424-b2-proof-ping on nuc in 73s`
- worker.log hook lines:
  - `BUDGET 20261217-081424-b2-proof-ping__a1 type=coding calls=400 wrap=320` (B4b)
  - `TOOLTRIM 20261217-081424-b2-proof-ping__a1 type=coding args=-t file,terminal,code_execution,skills,todo,no_mcp -s job-runbook,self-check-before-submit` (B4)
  - `REASONING 20261217-081424-b2-proof-ping__a1 type=coding effort=max` (R1-B B4 fail-closed)
  - `START 20261217-081424-b2-proof-ping__a1 pid=12496 ram=66.0% difficulty=hard profile=hermes-tune` (C3/C5)
  - `END 20261217-081424-b2-proof-ping__a1 exit=0`
- the job really ran: `done.json` (schema hermes-done/1, job_id 20261217-081424-b2-proof-ping__a1, status
  complete), `result.md` ending `Self-score: 9/10` / `Completed 5 loops`, `work/proof.txt` = `ok`,
  `usage.json`, exit 0.
- temp processes stopped after the run (`taskkill /PID 16584` worker, `/PID 9868` dispatcher; verified
  gone with tasklist; the running TEST worker pid 18592 and dispatcher pid 9948 were never touched).

[B7d2] sync: `git -C C:/AI/shared/hermes-tuning/repo show c929ceb:tune/proposed-live/worker-reconciled.py`
holds a 5-line [B7d2] header (source repo-B7 tune-B7 `d7ecf40`, body sha256
`d08d483ffe99adbcd3f74b5b0389580a3b2130d57f801827085afc6b4cd8cbbe`) + the exact repo-B7
`tune\test-dispatcher\worker.py` body; `tail -n +6` of that file has that same sha256.

[R2-B7y] sync: repo-B7 tune-B7 `ae99cf5` adds the [B7y] swarm planner handoff + shared child output
collection to `worker.py`; `worker-reconciled.py` was rebuilt as the 5-line [B7d2] header (source
repo-B7 tune-B7 `ae99cf5`, body sha256
`7e812ad22e9a196a6077ed0822fa871801b182d121ee725e88e0f5c0a18d4456`) + that exact `worker.py` body
(`tail -n +6` sha256 equals it); commit `da6d88b`.

[R2-B7y final] sync: `worker.py` after commit `2eed1af` (planning-phase prompt line, plan brief files inlined,
later attempts replace older outputs, `branch:` outputs as git bundles). `worker-reconciled.py` = 5-line header +
that exact body, sha256 `7fbe811fc913f4c53e03d83366a56244d072243a37d0dc5bb686479959ca0603`.
The dispatcher also needs `swarm_io.py` next to `dispatcher.py` and `swarm.py` on the NUC.
