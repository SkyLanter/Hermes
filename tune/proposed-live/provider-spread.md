# B7b/B7d - provider spread for swarm sub-jobs (wired on tune-B7, live wiring plan + rollback)

Status: B7b module + tests (`tune/test-dispatcher/provider_spread.py`,
`tune/test-dispatcher/tests/test_provider_spread.py`). B7d wired it into the launch path on branch
`tune-B7` (`dispatcher.py` `Router.spread_pick` + `push_pin`, `worker.py` pin block,
`tests/test_b7d_provider_pin.py`), proved each pin through the hermes-tune TEST profile and proved a
3-child stub swarm end to end (section 8). Nothing live was touched; section 3's router change was
applied to the TEST profile `C:\hermes\home\profiles\hermes-tune\plugins\refusal-router\router.yaml`
only (backup `router.yaml.bak-20261217-b7d-hosttrigger`) and must be repeated on the LIVE copy at
merge.

## 1. What B7b provides

`provider_spread.choose(subjobs, health, now)` assigns every concurrently-running swarm sub-job one
of the 3 subscriptions (OpenKodo, OpenCode Go, GOAT) and returns a pin the launch path can apply.

- OpenKodo takes the first slot(s) by its spread capacity (`openkodo_capacity`, default 1).
- The rest split OpenCode Go / GOAT 30/70 until **Sun 2026-12-20 16:00 PT** (PST = UTC-8 =
  2026-12-21 00:00 UTC = epoch 1797811200), then 50/50. Largest-remainder split, tie -> OpenCode Go.
- With 3 or more concurrent sub-jobs (and all three healthy) every subscription is used: OpenKodo's
  slots are clamped to `n - len(healthy fallbacks)` so OpenCode Go and GOAT each get at least one.
- A limited / unhealthy provider (dispatcher `provider_health()` states, flat dicts, or
  `all_limited: true`) is skipped; its slots move to the healthy providers. Unknown / missing health
  never blocks (same rule as dispatcher F3-6). No healthy provider -> `hold: true`, `assignments: []`,
  `held: [ids]` (the dispatcher must not launch those children).
- **Nebius is refused**: `pin_for("nebius")`, `launch_args("Nebius")` and any sub-job dict asking
  for `provider`/`pinned_provider`/`requested_provider`/`preferred_provider` = nebius raise
  `NebiusRefused`; a health map that says Nebius is ok never yields a Nebius assignment (it holds).
- **Model is always DeepSeek V4.1 Flash 1214**: every assignment has
  `"model": "deepseek-v4.1-flash-1214"`. `pin.cli_model` is the provider's own wire slug for that
  same 1214 model (section 2).
- Deterministic: no randomness, allocation depends only on `(subjobs, health, now)`; `now` only
  selects 30/70 vs 50/50. Logged: one `PROVIDER-SPREAD ...` line per `choose()` to logger
  `provider_spread` (INFO), also returned as `result["line"]`.
- Already-running children keep their pin: pass them as dicts
  `{"id": ..., "provider": "<provider it was launched with>"}`; `choose()` keeps that provider and
  fills the remaining slots. `fixed: true` marks those entries.

Return shape (schema `provider-spread/1`): `mode` (`assign|hold|empty`), `hold`, `held`, `reason`,
`model`, `ratio_opencode_go`, `ratio_goat`, `switch_at`, `openkodo_capacity`, `counts`,
`providers_used`, `assignments[{index, subjob, provider, provider_label, model, pin, fixed}]`,
`health` (state per provider), `line`. Provider ids: `openkodo`, `opencode_go`, `goat`.

Expected mixes (all healthy, before the switch): n=1 -> 1/0/0; n=2 -> 1/0/1; n=3 -> 1/1/1;
n=6 -> 1/2/3; n=10 -> 1/3/6. From the switch on (50/50): n=10 -> 1/5/4.

## 2. Real provider-pin mechanism (checked in the hermes-tune profile, not invented)

`hermes --help` / `hermes chat --help` on this host (2026-12-17) expose per-invocation flags:

- `--provider PROVIDER` - "Built-in or a user-defined name from `providers:` in config.yaml"
- `-m/--model MODEL`

`worker.py build_hermes_cmd()` (lines 625-628) already builds
`hermes_cmd + ["-p", prof, "-z", prompt, "--usage-file", usage.json]`; B7d only appends the two
pin flags to that argv. There is no per-job provider env var for a chat run (`HERMES_MODEL` is
read only by the cron/gateway path), so the CLI flags are the real per-launch mechanism. Never
pass `--api-key`: keys stay in the profile's `key_env`/key store.

| provider id   | `--provider`  | `-m` (wire slug for 1214)         | canonical `model`        | key env (name only)          |
|---------------|---------------|-----------------------------------|--------------------------|------------------------------|
| `openkodo`    | `openkodo`    | `deepseek-v4.1-flash-1214`        | `deepseek-v4.1-flash-1214` | `OPENKODO_API_KEY`         |
| `opencode_go` | `opencode-go` | `deepseek-v4.1-flash`             | `deepseek-v4.1-flash-1214` | `OPENCODE_GO_API_KEY`      |
| `goat`        | `commandcode` | `deepseek/deepseek-v4.1-flash`    | `deepseek-v4.1-flash-1214` | `COMMANDCODE_API_KEY`      |

Sources read (read-only): `C:\hermes\home\profiles\hermes-tune\config.yaml` (`model.provider:
custom:openkodo`, `providers.openkodo`, auxiliary vision `fallback_chain` with `opencode-go /
deepseek-v4.1-flash` and `commandcode / deepseek/deepseek-v4.1-flash`), Hermes CLI help, built-in
provider registry in the installed payload (`opencode-go`, `commandcode`), and
`C:\hermes\home\plugins\refusal-router\router.yaml` + `README.md`.

## 3. Refusal-router interaction and the one merge-time router change

The refusal-router plugin wraps main-agent model calls. In `llm_execution_middleware` it only acts
when `_trigger_match(cfg, model, base_url)` matches `trigger_models` in `router.yaml`:
`deepseek-v4.1-flash-1214` with `host: api.openkodo.ai`, and `deepseek-v4.1-flash` with **no host**
(legacy entry). Its chain is `openkodo -> opencode_go -> commandcode`.

| pin                | model/base_url seen by the middleware            | what happens with the host-scoped trigger (verified 2026-12-17 through hermes-tune) |
|--------------------|--------------------------------------------------|---------------------------------------------------------------------------|
| openkodo           | `deepseek-v4.1-flash-1214` @ `api.openkodo.ai`   | matches trigger -> router chain starts at OpenKodo -> stays OpenKodo (fails over only if OpenKodo is limited; router still enforces its per-host `max_concurrent`). OK. |
| goat               | `deepseek/deepseek-v4.1-flash` @ commandcode      | not a trigger model -> router steps aside -> call goes straight to GOAT. `refusal-router.log` shows 0 lines for the GOAT session. OK. |
| opencode_go        | `deepseek-v4.1-flash` @ `opencode.ai`             | with the host-less legacy trigger it matched and the router intercepted it (sent to OpenKodo first). With `host: api.openkodo.ai` added: passthrough, `refusal-router.log` shows 0 lines for the OpenCode Go session. OK. |

Applied on 2026-12-17 to the TEST profile (`C:\hermes\home\profiles\hermes-tune\plugins\refusal-router\router.yaml`,
hot-reloads on save; backup `router.yaml.bak-20261217-b7d-hosttrigger` next to it). The LIVE copy
`C:\hermes\home\plugins\refusal-router\router.yaml` was NOT touched (sha256 unchanged); repeat this
two-line change on it at merge:

```diff
   trigger_models:
     - model: deepseek-v4.1-flash-1214
       host: api.openkodo.ai
-    - model: deepseek-v4.1-flash
+    - model: deepseek-v4.1-flash
+      host: api.openkodo.ai
```

Effect: only OpenKodo-hosted calls with those model names trigger the router; a Hermes launch
pinned to `--provider opencode-go -m deepseek-v4.1-flash` passes straight through to OpenCode Go.
Unpinned Hermes runs use the default profile provider (`custom:openkodo`, host `api.openkodo.ai`)
and still match. Rollback: delete the added `host: api.openkodo.ai` line (hot reload); calls pinned
to OpenCode Go go back to being intercepted by the router (fail-safe: still served, just by OpenKodo
first). Option B if the host constraint is ever unwanted: add a passthrough in the plugin for the
pinned fallback hosts (`opencode.ai`, `api.commandcode.ai`) - that needs a plugin change and gateway
restart, so prefer the yaml diff.

Endpoint mismatch (RESOLVED 2026-12-17): Hermes' built-in `opencode-go` provider calls
`https://opencode.ai/zen/go/v1` and that endpoint answers 200 for `deepseek-v4.1-flash` with the
profile's `OPENCODE_GO_API_KEY` (pinned call through hermes-tune succeeded, billing host
`opencode.ai`). The URL in `router.yaml`'s `opencode_go` entry
(`https://opencode.ai/inference/go/openai/v1`) is the router's own config, not the Hermes CLI
endpoint - leave it alone and do NOT set `OPENCODE_GO_BASE_URL` for pinned children. Open item for
the router owner only: verify the router's own `opencode_go` base_url before relying on an
OpenKodo -> OpenCode Go router failover.

Pin evidence (job `work\evidence\pins\`): `usage_openkodo.json` (session `local-010e0f48...`,
model `deepseek-v4.1-flash-1214`), `usage_opencode_go.json` (`deepseek-v4.1-flash`),
`usage_goat.json` (`deepseek/deepseek-v4.1-flash`), plus `login_evidence.txt` with the client
`base_url` lines from `logs/agent.log` per session (`https://api.openkodo.ai/v1`,
`https://opencode.ai/zen/go/v1`, `https://api.commandcode.ai/provider/v1`) and the refusal-router
line counts per session (OpenKodo 1 `PRIMARY-OK`, Go 0, GOAT 0). Wall-clock evidence copy lives
under `work\evidence\pins\`; scratch usage files under
`C:\hermes\home\profiles\hermes-tune\cache\scratch\usage_*.json`.

## 4. Where this plugs into the launch path (B7d)

Implemented on `tune-B7` (B7d):

1. Dispatcher: `Router.spread_pick(c, j, now=None)` in `dispatcher.py` imports `provider_spread`,
   calls `provider_health(c, now)` when `provider_health_enabled`, collects the currently running
   pinned sub-jobs as fixed providers (`{"id", "provider"}`) plus the new child, and returns
   `(pin, spread_result)`. `Router.start_job` calls it for every sub-job (`j["swarm_parent"]`) when
   `provider_pin_enabled` (default true):
   - `hold` -> `j["hold_reason"] = "provider spread hold: ..."`, `j["hold_class"] = "limit"`, log
     `PROVIDER-SPREAD HOLD <id>: ...`, job stays queued (retried next tick).
   - else `push_pin(name, dev, key, pin)` writes `inbox/<key>.pin.json` on the target device (local
     `os.replace`; remote `scp` + `Move-Item`) BEFORE `push_brief`; a push failure logs
     `PIN-PUSH-FAIL <key> -> <name>` and aborts the launch (brief not pushed).
   - on launch: `j["provider_pin"]`/`j["provider"]` are stored and `PROVIDER-PIN <id> key=<key>:
     <provider> (--provider <cli> -m <model>)` is logged.
2. Worker: `start_job()` moves `inbox/<key>.pin.json` to `<jobdir>/provider_pin.json` and validates
   it (`validate_provider_pin`: Nebius refused, unknown provider refused, CLI flags must match the
   `PROVIDER_PINS` table) BEFORE the brief is moved; a bad pin raises `ValueError` and leaves the
   brief queued. `build_hermes_cmd()` appends `--provider <cli_provider> -m <cli_model>` when the
   pin file is present (`read_provider_pin`); `-p <profile> -z <prompt> --usage-file <path>` and the
   R1-B B4/B4b/B5 args (`-t/-s`, `--reasoning max`, `--max-turns`) stay intact. Never `--api-key`.
   `PROVIDER_PINS` == `provider_spread._PINS` is asserted by `tests/test_b7d_provider_pin.py`.
3. Parent job: the merge/reassemble step and the done.json gate stay as B7a/B7d design; provider
   spread never changes the parent's own provider (it keeps the profile default, OpenKodo first
   through the router).
4. Small jobs that are not split never call `choose()` and run exactly as today. Existing worker
   flags stay untouched (e.g. B5's `--reasoning max` for hard jobs); the pin only INSERTS the two
   flags after `-p <profile>` and must never drop or reorder the others.

Original design sketch (kept for reference; the implemented wiring is listed above - the pin file
is written to the worker inbox next to the brief and moved into the job folder by `start_job`, not
written directly into `SHARED/<child>/`):

```python
# dispatcher: before starting a swarm child
import provider_spread
res = provider_spread.choose(running_children + [{"id": new_child_id}],
                             provider_health(c, now), now)
if res["hold"]:
    # hold/requeue child with class "limit", reason res["reason"]
    ...
pin = next(a["pin"] for a in res["assignments"] if a["subjob"] == new_child_id)
save_json(SHARED / child_id / "provider_pin.json", pin)
log(res["line"])

# worker.build_hermes_cmd: after "-p", prof
pin_file = Path(d) / "provider_pin.json"
pin_args = provider_spread.launch_args(load_json(pin_file)) if pin_file.exists() else []
cmd = list(cfg["hermes_cmd"]) + ["-p", prof] + pin_args + ["-z", prompt, "--usage-file", str(Path(d) / "usage.json")]
```

## 5. Rollback

- Code: revert the B7d commit that adds the `provider_spread` import/calls in `dispatcher.py` and
  `worker.py`. Without `provider_pin.json` every job launches exactly as today (profile default ->
  OpenKodo through the router); `provider_spread.py` and its tests can stay unused.
- Router: delete the `host: api.openkodo.ai` line added to the `deepseek-v4.1-flash` trigger in
  `router.yaml` (hot reload; no restart). This restores the pre-B7b router behaviour.
- Per-job: removing a child's `provider_pin.json` before it is launched makes it run on the
  profile default; already-running children are unaffected (their argv is fixed).
- No live dispatcher restart is needed for any of this; B7d lands it with the normal
  dispatcher-merge plan (`dispatcher-merge-plan.md`).

## 6. How to verify (B7b now, B7d after merge)

Acceptance map (all in `tests/test_provider_spread.py`, 18 tests / 188 checks):

- 1/2/3/6/10 concurrent sub-jobs -> expected mix, all 3 used at >=3: `test_1_concurrent`,
  `test_2_concurrent`, `test_3_concurrent_all_three_used`, `test_6_concurrent`,
  `test_10_concurrent`, `test_three_to_twenty_all_three_used`.
- 30/70 and 50/50 date switch (Sun Dec 20 16:00 PT = epoch 1797811200): `test_ratio_date_switch`.
- Limited / unhealthy provider skipped, unknown never blocks, dispatcher health shape:
  `test_limited_provider_skipped`, `test_health_unknown_never_blocks`, `test_dispatcher_health_shape`.
- All limited -> hold: `test_all_limited_hold`.
- Nebius refused: `test_nebius_refused`.
- Model always deepseek-v4.1-flash-1214: `test_model_always_1214`, `test_pin_args`.
- Deterministic + logged: `test_deterministic_and_logged`.
- OpenKodo capacity clamp at 3+ and running pins kept: `test_openkodo_capacity_clamped`,
  `test_fixed_running_pins`.

```bash
python C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\tests\test_provider_spread.py
# -> checks: 188 passed, 0 failed, 18 tests ... PROVIDER-SPREAD TESTS PASS
python C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\provider_spread.py
# -> demo table: n=1..10 mixes before/after the switch + limited + hold PROVIDER-SPREAD lines
```

At merge, also:
- `python worker.py --print-cmd "<brief text>" --config worker.json` with a `provider_pin.json`
  present, and confirm the argv contains `--provider` / `-m` with the pinned provider and no secrets.
- One tiny pinned call: `hermes -p hermes-tune --provider opencode-go -m deepseek-v4.1-flash -q
  "reply with the single word ok"`; confirm `refusal-router.log` shows no OpenKodo `PRIMARY-OK`
  for it (passthrough) and the reply came back from OpenCode Go.
- `provider_health()` limited -> the limited provider is absent from `providers_used`; all three
  limited -> `choose()` returns `hold: true`.

## 7. Open items / assumptions for B7d

- RESOLVED in B7d: `worker.py` pin hook (see section 4); router host-scope change (section 3, applied
  to the TEST profile hermes-tune only - repeat on the live router.yaml at merge); OpenCode Go
  endpoint (section 3: built-in endpoint works, no env override); OpenKodo spread capacity stays 1.
- Default OpenKodo spread capacity is 1 (Boss: OpenKodo first, the rest to Go/GOAT; 3+ concurrent
  must use all 3). If Boss wants more OpenKodo slots per swarm, pass `openkodo_capacity` (or put
  `openkodo_capacity` in the health/config dict); 3+ concurrent still clamps to `n - healthy
  fallbacks`.
- Still open for the router owner: `router.yaml`'s own `opencode_go` base_url
  (`https://opencode.ai/inference/go/openai/v1`) is not the Hermes CLI endpoint; verify it before
  relying on an OpenKodo -> OpenCode Go router failover.
- The router's own failover still protects a pinned child if its provider gets limited mid-run
  (OpenKodo pin can fail over via the router; GOAT/OpenCode pins bypass the router, so a mid-run
  limit surfaces as a provider error and the dispatcher's existing `limit` requeue class retries
  the child with a fresh `choose()`).
- `tune/test-dispatcher/worker.json` (TEST copy) now carries
  `"tools_dir": "C:\\AI\\shared\\hermes-tuning\\tools-B"` so the reconciled worker (R1-B B4/B5)
  finds `jobtypes.py`; the live `worker.json` omits `tools_dir` and uses the live default
  `C:\\AI\\device-router\\tools`, which must contain `jobtypes.py` + `job-types.json` at merge
  (see `worker-reconciled.md`).

## 8. B7d verification - stub swarm end to end (throwaway dispatcher + worker copy)

Run 2026-12-17 08:52-09:00 PT in `C:\AI\shared\hermes-tuning\e2e-b7d-stub-085259` (own dispatcher
pid 9760 + worker pid 14504 + own queue; TEST profile hermes-tune; NUC-only device; stopped after
the run, stray hermes left = 0). Evidence copied to the B7d job folder
`work\evidence\swarm_stub\{dispatcher.log,dispatcher_key_lines.txt,swarm.json,job_tree.json,run.log,
stop_info.json,worker.log,jobs\*,worker_state\*}`.

- Parent brief (`difficulty: easy`, `kind: coding`, `review: no`) carried `swarm.json`
  (`hermes-swarm/1`, 3 independent children + reassemble): `s1` alpha, `s2` beta, `s3` unreal-part
  (`unreal: true`, easy). The parent planner ran (implicit `-p hermes-tune`, no pin - it is not a
  swarm child), rated itself 3/10 honestly -> gate failed -> fix loop -> next tick
  `SWARM FANOUT <parent> -> 3 child job(s)`.
- Dispatcher picked providers with `provider_spread.choose()` as children launched one after the
  other in the same tick (n=1 -> n=2 -> n=3):
  `s1: openkodo (--provider openkodo -m deepseek-v4.1-flash-1214)`,
  `s2: goat (--provider commandcode -m deepseek/deepseek-v4.1-flash)`,
  `s3: opencode_go (--provider opencode-go -m deepseek-v4.1-flash)` - all 3 used.
- Routing: all `ROUTE ... -> nuc`; the Unreal child log line is
  `ROUTE ...__s3 type=coding prio=normal unreal=yes -> nuc | nuc ram 61.1% ... reason=ok`
  (B7a/U rule: NUC has room -> NUC, never Acer).
- All 3 children ran in parallel (start 08:54:29; done 08:55:04 / 08:55:37 / 08:56:05 = 35s / 68s /
  96s), each `usage.json` shows its own pinned model+provider (`deepseek-v4.1-flash-1214` /
  `deepseek/deepseek-v4.1-flash` / `deepseek-v4.1-flash`), each `done.json` gate PASS 9/10 loops=1.
- `SWARM REASSEMBLE` queued `...__reassemble` (pinned openkodo), it checked the 3 part files, wrote
  `combined.txt` (`alpha=... beta=... unreal=...`), gate PASS 9/10 loops=1 -> `SWARM COMPLETE` ->
  `SWARM PROOF` copied result.md/done.json to the parent -> parent `ready-for-qa` (full swarm
  08:54:27-09:00:23, 6 min).
- Observed: children wrote their `outputs` files in their working dir (`jobs-local\<key>\`) while
  the reassemble brief lists `SHARED\<id>\` as "job folder"; reassemble still found them. Not a code
  blocker - planner briefs / skill should say "outputs go in the job root next to result.md".

## 9. B7d2 verification - same stub swarm with the REAL gate (pass_score 9, min_loops 5)

B7d's stub harness had set review pass_score 7 / min_loops 1, so children passed with loops=1. The
[B7d2] follow-up re-ran the same 3-child stub swarm with the shipped `DEFAULT_CFG["review"]`
(`{"enabled": true, "mode": "hermes-self", "pass_score": 9, "min_loops": 5, "max_loops": 2}`), asserted
equal in the harness (`work\stub_swarm_e2e.py` in job `20261217-093512-rework1-B7d2-real-gate-swarm__a1`,
`config_check.json`). Run 2026-12-17 09:43:23-09:51:42 PT in
`C:\AI\shared\hermes-tuning\e2e-b7d2-real-094323` (own temp dispatcher pid 14364 + worker pid 5780, own
queue, profile hermes-tune, NUC-only; stopped after the run, stray hermes left = 0; TEST dispatcher
9948 / worker 18592 untouched).

- Real-threshold gate failure on the parent planner: `GATE FAIL ...: done.json status 'incomplete' !=
  'complete'; self_score 3 < 9; loops 1 < 5` -> fix loop -> next tick `SWARM FANOUT ... -> 3 child job(s)`.
- 3 children started in the same tick (09:44:50) with all 3 pins used: s1 openkodo
  (`--provider openkodo -m deepseek-v4.1-flash-1214`), s2 goat (`--provider commandcode -m
  deepseek/deepseek-v4.1-flash`), s3 opencode_go (`--provider opencode-go -m deepseek-v4.1-flash`);
  reassemble pinned openkodo. `nebius` occurrences in dispatcher.log = 0.
- Routing: all 3 children `-> nuc`; the Unreal child `unreal=yes -> nuc` (never Acer).
- Each child and the reassemble really did 5 quick self-review loops (`progress.md` has 5 loop lines,
  `result.md` ends `Self-score: 9/10` / `Completed 5 loops`, `done.json` loops 5, loop_scores
  [9,9,9,9,9]) and the real gate passed them: `GATE PASS ...__s1: 9/10 loops=5`, `__s2: 9/10 loops=5`,
  `__s3: 9/10 loops=5` (09:45:50 / 09:46:37 / 09:50:39). s3 (opencode_go) took 349s because its first
  API call took 232.6s; s1 60s, s2 106s.
- `SWARM REASSEMBLE` fired only after all 3 child passes (09:50:41), reassemble `GATE PASS ... 9/10
  loops=5` (09:51:32), `SWARM COMPLETE ... (self-score 9.0/10, 5 loops) -> ready-for-qa` (09:51:34),
  `SWARM PROOF` copied result.md/done.json to the parent; parent `ready-for-qa` (full run 8.4 min).
- Harness verification: `work\evidence\swarm_stub_real\verification.txt` 64/64 checks PASS; evidence
  includes `config_check.json`, `dispatcher_key_lines.txt`, `stop_info.json`, copied jobs + jobs_local
  folders (progress.md, result.md, done.json, status.json, gate.json, usage.json, outputs).
- [B7d2] also replaced the stale `repo\tune\proposed-live\worker-reconciled.py` with a synced copy of
  repo-B7 `tune\test-dispatcher\worker.py` (`d7ecf40`, body sha256 `d08d483f...`), committed on branch
  `tune` (`bfdf3e2`, `c929ceb`).
