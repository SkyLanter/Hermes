# B7b - provider spread for swarm sub-jobs (proposed live wiring + rollback)

Status: B7b module + tests only (`tune/test-dispatcher/provider_spread.py`,
`tune/test-dispatcher/tests/test_provider_spread.py`). Nothing live was touched. B7d does the
integration below at merge.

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

| pin                | model/base_url seen by the middleware            | what happens today                                                        |
|--------------------|--------------------------------------------------|---------------------------------------------------------------------------|
| openkodo           | `deepseek-v4.1-flash-1214` @ `api.openkodo.ai`   | matches trigger -> router chain starts at OpenKodo -> stays OpenKodo (fails over only if OpenKodo is limited; router still enforces its per-host `max_concurrent`). OK. |
| goat               | `deepseek/deepseek-v4.1-flash` @ commandcode      | not a trigger model -> router steps aside -> call goes straight to GOAT. OK, no change needed. |
| opencode_go        | `deepseek-v4.1-flash` @ `opencode.ai`             | **matches the host-less legacy trigger** -> router intercepts and sends it to OpenKodo first. Pin would NOT take effect. |

Required at merge (B7d), in `C:\hermes\home\plugins\refusal-router\router.yaml` (hot-reloads on
save; no gateway restart, no plugin code change):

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
pinned fallback hosts (`opencode.ai`, commandcode) - that needs a plugin change and gateway restart,
so prefer the yaml diff.

Endpoint note: Hermes' built-in `opencode-go` provider uses `https://opencode.ai/zen/go/v1`
(overridable with `OPENCODE_GO_BASE_URL`); `router.yaml` calls OpenCode Go at
`https://opencode.ai/inference/go/openai/v1`. At merge, verify which endpoint works with
`OPENCODE_GO_API_KEY`; if the router one is the working one, set
`OPENCODE_GO_BASE_URL=https://opencode.ai/inference/go/openai/v1` in the launch env for pinned
OpenCode Go children (name only in docs; value is a URL, not a secret).

## 4. Where this plugs into the launch path (B7d)

1. Dispatcher (`dispatcher.py`, swarm fan-out from B7a): when launching a swarm child, collect the
   children currently running (as `{"id", "provider"}` with their stored pin) plus the new child id,
   call
   `res = provider_spread.choose(running_plus_new, provider_health(c, now), now)`.
   - `res["hold"]` -> do not launch; hold the child with `hold_class="limit"`,
     `reason="all providers limited"` and retry later (same class the router uses today).
   - Else take the assignment for the new child, store `assignment["pin"]` on the job record (and
     write it next to the brief as `provider_pin.json`), and log `res["line"]`.
2. Worker (`worker.py`): `start_job()` reads `<jobdir>/provider_pin.json` if present and
   `build_hermes_cmd()` inserts the pin flags right after `-p <profile>`:
   `... -p <profile> --provider <cli_provider> -m <cli_model> -z <prompt> --usage-file usage.json`.
   (`python worker.py --print-cmd "<brief>" --config worker.json` today prints exactly
   `hermes.exe -p hermes-tune -z "<prompt>" --usage-file usage.json`; the pin only inserts the two
   flags after `-p hermes-tune`.)
   Log `PROVIDER-PIN <key> provider=<provider> model=deepseek-v4.1-flash-1214` at START. If a child
   dies and is re-queued, recompute with `choose()` passing surviving children's fixed pins; the
   new attempt gets its own pin. Cache the `result` in the job record (`j["provider_spread"]`) and
   avoid re-logging identical lines when nothing changed (dispatcher logs are cheap but noisy).
3. Parent job: the merge/reassemble step and the done.json gate stay as B7a/B7d design; provider
   spread never changes the parent's own provider (it keeps the profile default, OpenKodo first
   through the router).
4. Small jobs that are not split never call `choose()` and run exactly as today. Existing worker
   flags stay untouched (e.g. B5's `--reasoning max` for hard jobs); the pin only INSERTS the two
   flags after `-p <profile>` and must never drop or reorder the others.

Suggested code sketch (merge time, not applied in B7b):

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

- Default OpenKodo spread capacity is 1 (Boss: OpenKodo first, the rest to Go/GOAT; 3+ concurrent
  must use all 3). If Boss wants more OpenKodo slots per swarm, pass `openkodo_capacity` (or put
  `openkodo_capacity` in the health/config dict); 3+ concurrent still clamps to `n - healthy
  fallbacks`.
- OpenCode Go endpoint differs between Hermes built-in registry and `router.yaml` (section 3);
  confirm at merge before enabling OpenCode-pinned children.
- `worker.py` has no pin hook yet (B7b must not edit it); B7d adds the two-line hook above.
- The router's own failover still protects a pinned child if its provider gets limited mid-run
  (OpenKodo pin can fail over via the router; GOAT/OpenCode pins bypass the router, so a mid-run
  limit surfaces as a provider error and the dispatcher's existing `limit` requeue class retries
  the child with a fresh `choose()`).
