# Batch A dispatcher live merge plan (REWORK1 A, tag [R1-A])

Status: PROPOSAL ONLY - nothing in this plan was executed against live by R1-A. Live paths below were verified
READ-ONLY on 2026-12-17 from the process command lines, `C:\AI\device-router\dispatcher.py` (old copy, no
`hermes-done` code), `config.json` (keys/values inspected, no secrets copied), `dispatcher-state.json` (35 jobs,
no `gate_since`), `worker.py` (698 lines) and `worker.json` (no `job_profile` key).

Scope: replace the live **dispatcher.py** with the path-rewritten `tune/test-dispatcher/dispatcher.py` and start
it once with `gate_since` unset so the first start writes the real cutover time. **Do not copy `worker.py`** (owned
by REWORK1 B/C; the live `worker.json` has no `job_profile`, so the tuned worker would refuse to start jobs) and
**do not copy `tune/test-dispatcher/config.json`** (it is the nuc-only test config with slack disabled). This plan
is Batch A's step inside the single integrated A/B/C/D run order Opus/Astra required - not a standalone merge.

## 0. Verified live layout (read-only, 2026-12-17)

Commands the operator can re-run to re-verify before merging (read-only):

```powershell
Get-CimInstance Win32_Process -Filter "ProcessId=812 or ProcessId=8768 or ProcessId=9948 or ProcessId=18592" |
  Select-Object ProcessId,Name,CommandLine | Format-List
Get-ChildItem C:\AI\device-router | Select-Object Name,Length,LastWriteTime
python -c "import json; c=json.load(open(r'C:\AI\device-router\config.json',encoding='utf-8-sig')); print({k:c.get(k) for k in ('review','gate_since')}); s=json.load(open(r'C:\AI\device-router\dispatcher-state.json',encoding='utf-8')); print(len(s['jobs']), s.get('gate_since'), max(float(j.get('queued_at') or 0) for j in s['jobs'].values()))"
```

Observed:
- pid 812: `pythonw.exe C:\AI\device-router\dispatcher.py` (live dispatcher; old code, has no gate).
- pid 8768: `pythonw.exe C:\AI\device-router\worker.py` (live worker; keep it).
- Live dispatcher constants: `BASE = C:\AI\device-router`, `SHARED = C:\AI\shared\jobs`, `JOBS_LOCAL = C:\AI\jobs-local`,
  `WORKER = C:\AI\device-router\worker.py`; worker reads `C:\AI\jobs-local`, inbox `C:\AI\device-router\inbox`.
- Live `config.json` already has `review = {enabled true, pass_score 9, min_loops 5, max_loops 2, mode hermes-self}`
  and **no** `gate_since` key; `dispatcher-state.json` has 35 jobs, no `gate_since`; newest `queued_at` is
  1797460537.66 (2026-12-16 ~19:15 PT).
- Live `dispatcher.py`, live `worker.py`, live `config.json` and live `dispatcher-state.json` must each be backed up
  in section 2 before any write.

## 1. Files to generate / copy into C:\AI\device-router

Only one code file changes: `C:\AI\device-router\dispatcher.py`. It is generated (never hand-edited) from the
tune source by the R1-A script, which rewrites only the test path constants, refuses to emit if a test path
survives, and syntax-checks the result:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File `
  C:\AI\shared\hermes-tuning\repo\tune\proposed-live\build-live-dispatcher.ps1 `
  -Out C:\AI\device-router\dispatcher.py.new
```

Expected output (verified in the R1-A tests): `SYNTAX OK`, `WROTE C:\AI\device-router\dispatcher.py.new`,
`REPLACEMENTS 10`, `LIVE-MARKERS OK`. The rewrite pairs are:
`C:\AI\shared\hermes-tuning\test-dispatcher` -> `C:\AI\device-router`;
`C:\AI\shared\jobs-tune\jobs-local` -> `C:\AI\jobs-local`;
`C:\AI\shared\jobs-tune` -> `C:\AI\shared\jobs`;
`C:/AI/shared/jobs-tune/jobs-local/` -> `C:/AI/jobs-local/`; plus the line-1 TEST COPY header -> LIVE COPY header.

Confirm the generated file before swapping (read-only):

```powershell
python -W ignore -c "t=open(r'C:\AI\device-router\dispatcher.py.new',encoding='utf-8').read(); print(all(s in t for s in ['BASE = Path(r\"C:\AI\device-router\")','SHARED = Path(r\"C:\AI\shared\jobs\")','JOBS_LOCAL = Path(r\"C:\AI\jobs-local\")','WORKER = r\"C:\AI\device-router\worker.py\"','def inject_completion_contract','CONTRACT_HEADING'])); print('jobs-tune' in t, 'hermes-tuning\\test-dispatcher' in t)"
```

must print `True` then `False False`.

Files copied/kept:

| File | Action | Source |
|---|---|---|
| `C:\AI\device-router\dispatcher.py` | replace with generated LIVE file (section 4) | `tune/test-dispatcher/dispatcher.py` via `build-live-dispatcher.ps1` |
| `C:\AI\device-router\swarm.py` | NEW: plain copy (imported lazily by dispatcher.py `swarm_tick`; no paths inside) | `tune/test-dispatcher/swarm.py` |
| `C:\AI\device-router\provider_spread.py` | NEW: plain copy (imported lazily by dispatcher.py `spread_pick`; no paths inside) | `tune/test-dispatcher/provider_spread.py` |
| `C:\AI\device-router\config.json` | keep live config; only ensure `gate_since` absent or `null` (it already is absent); optional `provider_pin_enabled` (default true) / `swarm_enabled` (default true) | live file (backup in section 2) |
| `C:\AI\device-router\dispatcher-state.json` | keep live state untouched; new dispatcher adds `gate_since` on first start | live file (backup in section 2) |
| `C:\AI\device-router\worker.py` | replace with generated LIVE worker (section 12: path rewrite of the REWORK1-B reconciled worker + B7d pin block) | `tune/test-dispatcher/worker.py` |
| `C:\AI\device-router\worker.json` | add `"job_profile": "hermes-slave"` (C2/C5; keep `hermes_cmd`, `hermes_home`; omit `tools_dir` to use the live default) | live file (backup in section 2) + section 12 |
| `C:\AI\device-router\tools\jobtypes.py`, `job-types.json` | NEW: reconciled worker's job-type classifier + trim table (live default tools dir) | `tune/tools-b/jobtypes.py`, `tune/config-b/job-types.json` |
| `tune/test-dispatcher/config.json` | **do not copy** (test nuc-only config) | not copied |
| tools/templates/skills | deployed separately to test locations only by deploy-test.ps1; not part of this live dispatcher merge | n/a |

Source hashes of the merged tune package (R1-A + R1-C + R1-U + R1-B + B7a/B7b/B7c/B7d; SHA-256, verify with
`Get-FileHash <path> -Algorithm SHA256` before the merge; `tests/test_batch_r1u.py` checks the first two):
- `C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\dispatcher.py` = `c7306368f6d6df1cc5737b12d13f11dede564ad2acac457c7944bc4424c30c88`
- `tune\test-dispatcher\config.json` = `534cfce211ae6c5f77cd26c320be7df574fe65761edbe7524129d087a3d40b31` (test config, NOT copied live)
- `tune\test-dispatcher\worker.py` = `d08d483ffe99adbcd3f74b5b0389580a3b2130d57f801827085afc6b4cd8cbbe`
- `tune\test-dispatcher\swarm.py` = `6ea5a5a300d08dfd078243253deb45330e00665cc96fb9485e1433c93ee22279`
- `tune\test-dispatcher\provider_spread.py` = `1b9d2894fb762a1397fb0cfceed991db8b7358738b651555184905086827172d`
- `tune\test-dispatcher\worker.json` = `1a4bf73b2bceffd1951f818aa98444857c41b1692bb9ad04a67310ae0d000306` (test copy with `tools_dir`; live adds `job_profile`)
- `tune\proposed-live\build-live-dispatcher.ps1` = `ea068e693bb17a7e66eaa8e5d1e7a1f54d5d192067f99feb2630c4db4ef9d90c`
- `tune\templates\examples\game-build-example.md` = `73979893e2a1a9261eb0d2ecf0583ed0633e911c123dabba563fdef8f4f39a4e`

Templates warning: including a `kind: game-build`/`writing` example that says `review: no` is harmless after A2
(every deliverable job runs the gate), but the live merge must also carry the A3 example fix
(`tune/templates/examples/game-build-example.md` -> `difficulty: hard`, `review: yes`) through the templates deploy.

## 2. Pre-merge backup (timestamped copy of live files + config + state)

```powershell
$ts = Get-Date -Format 'yyyyMMdd-HHmmss'
$bk = "C:\AI\device-router\backups\batchA-$ts"
New-Item -ItemType Directory -Force -Path $bk | Out-Null
Copy-Item C:\AI\device-router\dispatcher.py, C:\AI\device-router\config.json, `
          C:\AI\device-router\dispatcher-state.json, C:\AI\device-router\worker.py, `
          C:\AI\device-router\worker.json -Destination $bk
Copy-Item C:\AI\shared\jobs\device-router-status.json $bk -ErrorAction SilentlyContinue
Get-CimInstance Win32_Process -Filter "ProcessId=812 or ProcessId=8768" |
  Select-Object ProcessId,Name,CommandLine | Out-File "$bk\processes.txt"
Get-FileHash "$bk\dispatcher.py","$bk\config.json","$bk\dispatcher-state.json" -Algorithm SHA256 |
  Format-Table Path,Hash -AutoSize | Out-File "$bk\hashes.txt"
# record the tune source hash too
Get-FileHash C:\AI\shared\hermes-tuning\repo\tune\test-dispatcher\dispatcher.py -Algorithm SHA256 |
  Format-Table Path,Hash -AutoSize | Out-File "$bk\tune-source-hashes.txt"
Write-Output "BACKUP=$bk"
```

Stop if the backup directory is missing any of the five live files or `dispatcher-state.json` fails `json.load`.
Keep the backup until the post-merge checks pass and Boss/Retard accept; backups stay under `C:\AI\device-router`.

## 3. Stop order of the live router processes

Order matters: stop the dispatcher first (otherwise, while the worker is down, its tick can see the running job as
offline and requeue it after `offline_requeue_s`); stop the worker only when no job is running.

1. Pause intake (operator action, outside this merge's write set until merge is approved):
   `New-Item C:\AI\shared\jobs\PAUSED`
2. Wait until no live job is `running` (and the queue is quiet):
   ```powershell
   $s = Get-Content C:\AI\device-router\dispatcher-state.json -Raw | ConvertFrom-Json
   @($s.jobs.PSObject.Properties.Value | Where-Object { $_.state -eq 'running' }).Count
   ```
   must print `0` (wait for the running jobs to finish; do not kill a running Hermes job).
3. Stop the dispatcher (verify pid first from `C:\AI\device-router\dispatcher.pid`):
   ```powershell
   $dp = [int](Get-Content C:\AI\device-router\dispatcher.pid -Raw).Trim()
   Get-CimInstance Win32_Process -Filter "ProcessId=$dp" | Select-Object ProcessId,CommandLine
   Stop-Process -Id $dp -Force
   Start-Sleep -Seconds 2
   Get-Process -Id $dp -ErrorAction SilentlyContinue   # must print nothing
   ```
4. Stop the worker (only after step 2 printed 0):
   ```powershell
   $wp = [int](Get-Content C:\AI\device-router\worker.pid -Raw).Trim()
   Get-CimInstance Win32_Process -Filter "ProcessId=$wp" | Select-Object ProcessId,CommandLine
   Stop-Process -Id $wp -Force
   Start-Sleep -Seconds 2
   Get-Process -Id $wp -ErrorAction SilentlyContinue   # must print nothing
   ```
Never stop the Hermes gateway/slave or any other process; never reboot; no Windows Update.

## 4. Install step (between stop and start)

```powershell
# backup exists and both router processes are stopped; live files must still match the backup taken in section 2
if ((Get-FileHash C:\AI\device-router\dispatcher.py).Hash -ne (Get-FileHash "$bk\dispatcher.py").Hash) { throw "live dispatcher changed since backup: $bk" }
if ((Get-FileHash C:\AI\device-router\config.json).Hash -ne (Get-FileHash "$bk\config.json").Hash) { throw "live config changed since backup: $bk" }
Move-Item -Force C:\AI\device-router\dispatcher.py.new C:\AI\device-router\dispatcher.py
Remove-Item C:\AI\device-router\__pycache__\dispatcher.*.pyc -ErrorAction SilentlyContinue
# make sure gate_since is NOT frozen (must be absent or null); do not write a number
python -c "import json; p=r'C:\AI\device-router\config.json'; c=json.load(open(p,encoding='utf-8-sig')); assert c.get('review',{}).get('enabled') is True and c['review'].get('pass_score')==9 and c['review'].get('min_loops')==5; assert c.get('gate_since') is None, c.get('gate_since'); print('config ok: review enabled 9/5, gate_since unset')"
# worker untouched and config/state not overwritten
Get-FileHash C:\AI\device-router\worker.py -Algorithm SHA256
Get-FileHash "$bk\worker.py" -Algorithm SHA256          # hashes must match
```

Also confirm the state file is the live one (not a test state): `dispatcher-state.json` still holds the 35 jobs.

## 5. Start order and gate_since cutover

Start the worker first, then the dispatcher (worker ready before the dispatcher's first tick routes jobs):

```powershell
Start-Process -FilePath "C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe" `
  -ArgumentList '"C:\AI\device-router\worker.py"'
Start-Sleep -Seconds 5
Start-Process -FilePath "C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe" `
  -ArgumentList '"C:\AI\device-router\dispatcher.py"'
Start-Sleep -Seconds 5
Get-Content C:\AI\device-router\dispatcher.pid
Get-Content C:\AI\device-router\worker.pid
```

The new dispatcher's first start: state has no `gate_since`, config `gate_since` is null/absent -> it sets
`gate_since = time.time()` (the actual cutover), saves it in `dispatcher-state.json`, and every later start reuses
the persisted value (config is ignored once state has it). Keep `C:\AI\shared\jobs\PAUSED` in place until the
smoke test passes.

## 6. Smoke test after start (exact commands and expected results)

Run all of these with `PAUSED` still in place, then remove `PAUSED` and re-check status.

```powershell
# 1) processes alive + heartbeat fresh + hashes match the generated live file
Get-Content C:\AI\device-router\dispatcher.pid, C:\AI\device-router\worker.pid
$h = Get-Content C:\AI\device-router\dispatcher-heartbeat.json -Raw | ConvertFrom-Json
$h
((Get-FileHash C:\AI\device-router\dispatcher.py -Algorithm SHA256).Hash.Substring(0,12).ToLower())
# expect: $h.pid = dispatcher.pid, $h.at within 60s of now, $h.dispatcher_sha = hash above, $h.config_sha = config.json sha12
# 2) dispatcher log has the startup line with pid + hashes, ticks, and no traceback
Get-Content C:\AI\device-router\dispatcher.log -Tail 30
# expect "dispatcher started pid=<pid> dispatcher_sha=<sha12> config_sha=<sha12>" and per-tick lines
# 3) gate_since written at first start, persisted in state; jobs count preserved
python -c "import json,time; s=json.load(open(r'C:\AI\device-router\dispatcher-state.json',encoding='utf-8')); gs=s.get('gate_since'); print('gate_since',gs, 'age_s', None if gs is None else round(time.time()-gs,1), 'jobs',len(s['jobs'])); print('legacy',sum(1 for j in s['jobs'].values() if float(j.get('queued_at') or 0)<gs))"
# expect: gate_since is a float (not 1797485499), age_s small (<= 60), jobs 35, legacy 35
# 4) old briefs untouched (legacy marker): list an existing live job dir and confirm its brief/status mtime is
#    older than the merge start (new dispatcher never rewrites legacy briefs)
Get-ChildItem C:\AI\shared\jobs -Directory | Where-Object { $_.Name -notmatch '^(queue|archive)$' } |
  Sort-Object LastWriteTime | Select-Object -First 5 Name,LastWriteTime
# 5) device status fresh after unpausing
Remove-Item C:\AI\shared\jobs\PAUSED
Start-Sleep -Seconds 35
Get-Item C:\AI\shared\jobs\device-router-status.json | Select-Object LastWriteTime,Length
python -c "import json; d=json.load(open(r'C:\AI\shared\jobs\device-router-status.json',encoding='utf-8')); print(d.get('enabled'), d.get('devices',{}).keys())"
# 6) contract injection smoke with a real new brief: drop a small writing brief with NO done.json text in
#    C:\AI\shared\jobs\queue\smoke-contract.md (title/difficulty easy/review no/notify no/kind writing), wait for intake, then:
Select-String -Path C:\AI\shared\jobs\<new-id>\brief.md -SimpleMatch 'Completion contract - done.json (hermes-done/1) is REQUIRED for every job'
# expect one match; the job then runs and MUST pass through the done.json gate even though its brief says review: no
# 7) second-start persistence is proven by unit tests (never restart live just to test):
#    tune/test-dispatcher/tests/test_batch_r1.py::test_gate_since_null_config_first_start_writes_wall_clock_and_persists
#    plus test_batch_a.py::test_round3_pre_gate_fail_needs_retard_and_config_persisted
```

If any expected value differs: stop and roll back (section 7). Do not "fix forward" on live.

## 7. Exact rollback commands

```powershell
$bk = "C:\AI\device-router\backups\batchA-<timestamp>"   # the BACKUP= path printed in section 2
# 1) stop ONLY the new router processes (verify cmdline first; never stop gateway/slave)
$dp = [int](Get-Content C:\AI\device-router\dispatcher.pid -Raw).Trim()
Stop-Process -Id $dp -Force
$wp = [int](Get-Content C:\AI\device-router\worker.pid -Raw).Trim()
Stop-Process -Id $wp -Force
Start-Sleep -Seconds 2
# 2) restore the five backed-up live files byte-for-byte (config + state included)
Copy-Item "$bk\dispatcher.py"          C:\AI\device-router\dispatcher.py -Force
Copy-Item "$bk\config.json"            C:\AI\device-router\config.json -Force
Copy-Item "$bk\dispatcher-state.json"  C:\AI\device-router\dispatcher-state.json -Force
Copy-Item "$bk\worker.py"              C:\AI\device-router\worker.py -Force
Copy-Item "$bk\worker.json"            C:\AI\device-router\worker.json -Force
if (Test-Path "$bk\device-router-status.json") { Copy-Item "$bk\device-router-status.json" C:\AI\shared\jobs\device-router-status.json -Force }
Remove-Item C:\AI\device-router\dispatcher.py.new, C:\AI\device-router\dispatcher-heartbeat.json -ErrorAction SilentlyContinue
Remove-Item C:\AI\device-router\__pycache__\dispatcher.*.pyc -ErrorAction SilentlyContinue
# verify restore
Get-FileHash C:\AI\device-router\dispatcher.py, "$bk\dispatcher.py" -Algorithm SHA256   # equal
# 3) start the old pair in the same order (worker, then dispatcher)
Start-Process -FilePath "C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe" `
  -ArgumentList '"C:\AI\device-router\worker.py"'
Start-Sleep -Seconds 5
Start-Process -FilePath "C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe" `
  -ArgumentList '"C:\AI\device-router\dispatcher.py"'
Start-Sleep -Seconds 5
Get-Content C:\AI\device-router\dispatcher.log -Tail 10      # old dispatcher startup line, no traceback
python -c "import json; s=json.load(open(r'C:\AI\device-router\dispatcher-state.json',encoding='utf-8')); print(len(s['jobs']), s.get('gate_since'))"
# expect 35 jobs and gate_since None; keep PAUSED until the queue owner resumes it.
```

Rollback notes: the restored `dispatcher-state.json` is the pre-merge snapshot, so any briefs dropped and consumed
between start and rollback exist as folders in `C:\AI\shared\jobs` but not in state - list `C:\AI\shared\jobs`
dirs newer than `$bk` and re-drop their queue/brief files if the operator wants them retried. Jobs intaken by the
new dispatcher carry extra fields (`contract`, `gate_*`) that the old dispatcher ignores if you choose a
state-preserving restore instead of restoring the backup state.

## 8. Live state migration and legacy marker

- Paths are unchanged at live: briefs/results stay in `C:\AI\shared\jobs\<id>\`, worker attempts in
  `C:\AI\jobs-local\<id>__aN\`, queue in `C:\AI\shared\jobs\queue\`. Existing live job folders are never rewritten.
- State file stays `C:\AI\device-router\dispatcher-state.json`; the new dispatcher reads the 35 existing jobs and
  only adds top-level `gate_since` on first start. `/status` fields are a superset of the old ones.
- Legacy marker: `is_legacy_job(j, gate_since)` is **time-only** (`queued_at < gate_since`). The
  `hermes-done/1` contract marker (`j["contract"]`) is informational. At merge, `gate_since` = first-start time,
  all 35 existing jobs have `queued_at` older than it, so all 35 are legacy and keep working exactly as before:
  a legacy job that reaches `needs-review` still gets `gate.json`/`status.json` gate fields, but a gate failure
  parks it as `needs-retard` with no brief rewrite and no automatic fix loop/relaunch; a legacy pass goes
  `ready-for-qa`. Jobs dropped after the cutover (`queued_at >= gate_since`) get the injected `hermes-done/1`
  contract in `brief.md` and the mandatory gate + fix loop regardless of `review: no`.
- The Lantern Drift attempt-a2 job (test queue `C:\AI\shared\jobs-tune`) is not part of live state and is untouched.

## 9. Open items for the combined merge

- Execute inside the single integrated A/B/C/D run order with one full backup and per-step rollback (Opus/Astra
  condition); keep `PAUSED` until the post-merge checks (one game job, one writing job, one real overflow job per
  laptop through the full gate) pass.
- Do not merge `worker.py` from tune until REWORK1 B's reconciled worker is merged with a `worker.json` that
  includes `job_profile`; Batch C patches live worker.py separately per its plan.
- Keep the NUC administrator deferral, no Acer reboots, no Windows Update, live queue paused until accepted.
- This plan does not touch the running test dispatcher (pid 9948) or test worker (pid 18592); the A1 end-to-end
  proof uses the test queue/temp instance, not live.

## 10. R1-C rework additions (Batch C defects C1-C4; merge-time actions)

- C1 result copies: the dispatcher's result pull is exempt from the 15 s call cap (`transfer_timeout`: base 120 s +
  bytes / 1 MiB/s, max 7200 s), copies to `<name>.part` staging and verifies file count + exact per-file sizes before
  replacing the delivered folder; an interrupted copy is retried (`transfer_retries`, default 2 extra attempts) and
  then flagged (collect requeues as infra, job is NOT marked done). Merge smoke: run one real laptop job with
  results, check the dispatcher log for `DELIVERY <key>: build\ <- remote ... VERIFIED (count+bytes)`.
  No config change needed (`transfer_*` keys optional; defaults match).
- C2 laptop profile: before unpausing, run `tune\proposed-live\laptop-profile\setup-laptop-slave-profile.ps1
  -Apply` on Scar and on Acer (creates `hermes-slave` cloned from `HARD`, backs up and updates `worker.json` with
  `"job_profile": "hermes-slave"`); evidence and rollback in that folder's README. Needs the REWORK1 B reconciled
  `worker.py` (same file as `slave-jobs/worker.py.patch`); the laptops' `worker.py` is byte-identical to the NUC
  live file (sha256 021c3a474675) and has no `job_profile` support yet.
- C3 single task name: `HermesMerge-DeviceRouterWorker` (registered by repo-D E-9-laptop-autostart together with
  `HermesMerge-HermesGateway`). The tune package `proposed-live/laptop-runners` no longer ships an installer; its
  restart patch defaults to that task name. E-9 backs up and replaces a legacy-name task (`DeviceRouterWorker`) if
  one exists, no duplicates.
- C4 hard never on the Acer: config `overflow_order` hard is `["scar"]` (see `03-c1-routing-config.md`), and the
  code enforces `HARD_NEVER_DEVICES = ("acer",)` in `route_order`, `device_check` and `launch`. Hard jobs stay
  queued when NUC and Scar are unavailable, including retries, infra re-queues and laptop-to-laptop overflow.
  Merge smoke: `overflow-sim.py --dispatcher <live dispatcher.py>` shows hard scenarios never mentioning acer.
- Laptop `worker.json`: keep each laptop's existing `hermes_cmd`/`env` keys (Acer uses the payload venv
  `python.exe -m hermes_cli.main`); only `job_profile` is added by the setup script.

## 11. R1-U rework addition (Unreal routing rule; merge-time actions)

- Unreal rule: any Unreal job/sub-job routes NUC -> Scar; Acer only as the last resort for an EASY Unreal job when
  NUC and Scar are both unavailable (offline/worker down/over RAM gate/max_jobs/avoid); hard Unreal never on the
  Acer. No config change needed (code constants `UNREAL_ORDER`/`UNREAL_LAST_RESORT`); detection and exact rule are
  in `03-c1-routing-config.md` (R1-U section) and the `dispatcher.py` docstring. Label Unreal swarm children with
  `"unreal": true`, `kind: unreal*`, or a title/brief containing a clear marker; the existing router applies it.
- Merge smoke after deploy: log lines for an Unreal brief show `ROUTE <id> type=... prio=... unreal=yes -> nuc|scar`;
  a hard Unreal job when NUC+Scar are full shows `-> none | ... reason=no device room (unreal hard: ... Acer never
  for hard)`. `tests/test_batch_r1u.py` covers detection, the routing matrix, retries/infra/offline reroute,
  launch guards and B7 child jobs.
- Source hash below is refreshed by R1-U; `tests/test_batch_r1u.py` fails if the dispatcher/config hash in this
  file drifts from the files (update both together on any later change).

## 12. B7d rework addition (swarm integration + provider pinning; merge-time actions)

B7d integrated B7a (swarm fan-out/fan-in, `swarm.py`), B7b (provider spread, `provider_spread.py`),
B7c (swarm-planner skill/templates) and REWORK1 B (reconciled worker) on branch `tune-B7`, wired the
provider pin from the dispatcher launch path to the worker, and proved it end to end with a tiny
stub swarm in a throwaway dispatcher+worker copy (evidence in the B7d job folder
`work\evidence\swarm_stub\` and `work\evidence\pins\`). Merge additions on top of sections 1-11:

- Extra live files next to `dispatcher.py` (both are imported lazily from `Path(__file__).parent` and
  contain no path constants; plain copy, hashes in section 1):
  ```powershell
  Copy-Item C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\swarm.py           C:\AI\device-router\swarm.py
  Copy-Item C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\provider_spread.py C:\AI\device-router\provider_spread.py
  ```
- `worker.py` is now replaced too (it was "KEEP as-is" in section 1 before REWORK1 B): generate the
  LIVE copy from the merged test worker with the same path pairs and schema checks:
  ```powershell
  $src='C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\worker.py'; $dst='C:\AI\device-router\worker.py.new'
  $t=[IO.File]::ReadAllText($src,[Text.Encoding]::UTF8)
  $t=$t.Replace('C:\AI\shared\jobs-tune\jobs-local','C:\AI\jobs-local').Replace('C:\AI\shared\jobs-tune','C:\AI\shared\jobs').Replace('C:\AI\shared\hermes-tuning\test-dispatcher','C:\AI\device-router')
  if ($t -match 'jobs-tune|hermes-tuning') { Write-Output 'FAIL test path'; exit 1 }
  [IO.File]::WriteAllText($dst,$t,(New-Object Text.UTF8Encoding($false)))
  python -c "import ast,sys; ast.parse(open(sys.argv[1],encoding='utf-8').read()); print('SYNTAX OK')" $dst
  python -c "t=open(r'C:\AI\device-router\worker.py.new',encoding='utf-8').read(); print(all(s in t for s in ['PROVIDER_PINS','def validate_provider_pin','def read_provider_pin','def resolve_job_profile','ALLOWED_JOB_PROFILES','_b5_assert_hard_max','_b4_tooltrim_args']), 'jobs-tune' in t)"
  ```
  Expect `SYNTAX OK` then `True False`. The live worker therefore needs, in the same backup dir:
  `worker.py`, `worker.json`, the existing `tools\jobtypes.py`/`tools\job-types.json` if present, and
  the live `router.yaml`.
- Worker prerequisites (otherwise every job is refused before the brief is moved):
  1. `worker.json` gains `"job_profile": "hermes-slave"` (C2/C5 allowlist = `hermes-slave`,
     `hermes-tune`; missing/empty/`default` is refused). Keep the existing `hermes_cmd`/`hermes_home`.
     Do NOT add `tools_dir` on the NUC (live default is `C:\AI\device-router\tools`).
  2. `C:\AI\device-router\tools\jobtypes.py` and `job-types.json` (reconciled worker's classifier):
     ```powershell
     New-Item -ItemType Directory -Force -Path C:\AI\device-router\tools | Out-Null
     Copy-Item C:\AI\shared\hermes-tuning\repo-B7\tune\tools-b\jobtypes.py      C:\AI\device-router\tools\jobtypes.py
     Copy-Item C:\AI\shared\hermes-tuning\repo-B7\tune\config-b\job-types.json C:\AI\device-router\tools\job-types.json
     ```
  3. The laptops get `job_profile` via `laptop-profile\setup-laptop-slave-profile.ps1 -Apply` (C2)
     and the same three files + worker.py.
- Provider pinning: no config key is required (`provider_pin_enabled`, `swarm_enabled` default true;
  `max_subjobs` 8, `swarm_min_split` 2). A swarm child is pinned by the dispatcher:
  `PROVIDER-PIN <id> key=<key>: <provider> (--provider <cli> -m <model>)`, pin file pushed to the
  worker inbox as `inbox/<key>.pin.json` before the brief, worker validates it (Nebius / unknown /
  wrong flags refused -> brief stays queued) and stores `<job>/provider_pin.json`, then runs
  `hermes -p hermes-slave --provider <cli> -m <model> -z <prompt> --usage-file usage.json ...`.
  Rollback: set `"provider_pin_enabled": false` in live config (hot-reload) -> children launch as
  plain profile-default jobs (OpenKodo via the router), no pin files written.
- Refusal router (LIVE, `C:\hermes\home\plugins\refusal-router\router.yaml`; hot reload, back up
  first): add `host: api.openkodo.ai` under the second trigger model so a Hermes launch pinned to
  OpenCode Go (`deepseek-v4.1-flash` @ `opencode.ai`) is not intercepted (section 3 of
  `provider-spread.md`). Verified in the TEST profile hermes-tune only; the live file was not
  touched by B7d. Rollback: remove the added host line. Do NOT change the router's own
  `opencode_go` base_url as part of this merge (separate open item, `provider-spread.md` section 7).
- Backup additions (same timestamped backup dir as section 2):
  ```powershell
  Copy-Item C:\AI\device-router\worker.py,C:\AI\device-router\worker.json -Destination $bk
  Copy-Item C:\AI\device-router\tools\jobtypes.py,C:\AI\device-router\tools\job-types.json $bk -ErrorAction SilentlyContinue
  Copy-Item C:\AI\device-router\swarm.py,C:\AI\device-router\provider_spread.py $bk -ErrorAction SilentlyContinue
  Copy-Item C:\hermes\home\plugins\refusal-router\router.yaml "$bk\refusal-router.yaml"
  ```
- Rollback additions: restore `worker.py`, `worker.json`, and the backed-up `router.yaml`; delete
  `swarm.py`, `provider_spread.py` and `tools\jobtypes.py`/`tools\job-types.json` if they did not
  exist before (they are new files, listed in `$bk` above when they did exist); keep the
  `provider_pin_enabled: false` route as the soft rollback for pinning only.
- Smoke / verification after deploy:
  - `python -m unittest` on the merged test suite (all files in `tune\test-dispatcher\tests`, verified
    on tune-B7 at loop 5: `test_b7d_provider_pin.py` 12, `test_batch_a.py` 26, `test_batch_c1.py` 36,
    `test_batch_c2.py` 5, `test_batch_c3.py` 20, `test_batch_r1.py` 9, `test_batch_r1c.py` 13,
    `test_batch_r1u.py` 19, `test_provider_spread.py` 188 checks / 18 tests, `test_swarm.py` 16,
    `test_swarm_plan_lint.py` 21 - all rc=0; `tune\tools-b\tests\test_*.py` rc=0) with
    `HERMES_JOBTYPES_DIR` unset and `worker.json` `tools_dir` unset -> uses the default tools dir;
    run once with `HERMES_JOBTYPES_DIR=C:\AI\shared\hermes-tuning\tools-B` on the test copy as before.
  - after start: `PROVIDER-HEALTH ... not blocking launches` in the log; a queued job log shows
    `ROUTE <id> ... unreal=yes -> nuc|scar` for an `unreal: true` sub-job (B7a/U); when the first
    real swarm parent fails its gate with a `swarm.json`, the log shows
    `SWARM FANOUT <parent> -> 3 child job(s) (...); parent=swarming`, one `PROVIDER-SPREAD n=3 ...`
    + three `PROVIDER-PIN <id> key=<key>: <provider> (--provider <cli> -m <model>)` lines with the
    three different providers, `SWARM REASSEMBLE <parent>: all 3 sub-jobs passed their gate -> queued
    <parent>__reassemble`, `SWARM COMPLETE <parent>: reassemble ... gate PASS (...)` and
    `SWARM PROOF <parent>: copied result.md/done.json ...` (exact strings from swarm.py).
  - B7d stub proof reference (throwaway copy, 2026-12-17 08:52-09:00 PT, `work\evidence\swarm_stub\`):
    parent planner job gate-failed 3/10 -> `SWARM FANOUT` 3 children -> pins `s1=openkodo`,
    `s2=goat`, `s3=opencode_go`, `ROUTE ...__s3 ... unreal=yes -> nuc`, all 3 children `GATE PASS
    9/10 loops=1` -> `SWARM REASSEMBLE` (pinned openkodo) `GATE PASS 9/10 loops=1` -> `SWARM
    COMPLETE` -> `SWARM PROOF` -> parent `ready-for-qa`; each child's `usage.json` shows its own
    model/provider (`deepseek-v4.1-flash-1214`/custom, `deepseek/deepseek-v4.1-flash`/commandcode,
    `deepseek-v4.1-flash`/opencode-go). Observed convention: children wrote their `outputs` files in
    their working dir (`jobs-local\<key>\`), not in `SHARED\<id>\` as the reassemble brief lists as
    "job folder" - the reassemble step still found them, but planner briefs should say
    "write outputs into the job root (next to result.md)" or the reassemble brief should list the
    working dir; open item, not a blocker.
  - B7d2 real-gate stub proof (same 3-child stub with the shipped review gate, 2026-12-17
    09:43:23-09:51:42 PT, evidence `work\evidence\swarm_stub_real\` in job
    `20261217-093512-rework1-B7d2-real-gate-swarm__a1`): temp `review` asserted equal to
    `DEFAULT_CFG["review"]` (`pass_score` 9, `min_loops` 5, `max_loops` 2; `config_check.json`); parent
    planner gate failed `self_score 3 < 9; loops 1 < 5` -> `SWARM FANOUT` 3 children in the same tick
    (09:44:50) -> pins `s1=openkodo`, `s2=goat`, `s3=opencode_go` (reassemble `openkodo`), `ROUTE
    ...__s3 ... unreal=yes -> nuc`, `nebius` count 0 -> each child really did 5 self-review loops and
    `GATE PASS ...: 9/10 loops=5 (done.json)` (09:45:50 / 09:46:37 / 09:50:39) -> `SWARM REASSEMBLE`
    only after all 3 passes (09:50:41) -> reassemble `GATE PASS ... 9/10 loops=5` (09:51:32) ->
    `SWARM COMPLETE ... (self-score 9.0/10, 5 loops) -> ready-for-qa` (09:51:34) -> `SWARM PROOF`;
    parent `ready-for-qa` (8.4 min). Harness verification 64/64 checks PASS; details in
    `provider-spread.md` section 9.
  - B7d2 repo cleanup: `repo\tune\proposed-live\worker-reconciled.py` resynced from repo-B7
    `tune\test-dispatcher\worker.py` (`d7ecf40`; 5-line [B7d2] header + byte-identical body, sha256
    `d08d483f...`) on branch `tune` commits `bfdf3e2`, `c929ceb`; repo-B7 docs updated in `2631069`,
    `5dfbe20`, `8d6ba21` and this doc commit.
  - unit-only checks for pinning: `python -m unittest discover -s tune\test-dispatcher\tests -p "test_b7d_provider_pin.py"`
    and `python tune\test-dispatcher\worker.py --print-cmd <brief with a provider_pin.json next to it> --config worker.json`.
- B7d proof artifacts committed on `tune-B7`: `tune/test-dispatcher/tests/test_b7d_provider_pin.py`,
  `tune/test-dispatcher/worker.json` (`tools_dir` for the TEST copy only), docs updated in
  `tune/proposed-live/{dispatcher-merge-plan.md,provider-spread.md}`.
