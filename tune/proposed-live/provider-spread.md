# B7b/B7d - provider spread for swarm sub-jobs (wired on tune-B7, live wiring plan + rollback)

Status: B7b module + tests (`tune/test-dispatcher/provider_spread.py`,
`tune/test-dispatcher/tests/test_provider_spread.py`). B7d wired it into the launch path on branch
`tune-B7` (`dispatcher.py` `Router.spread_pick` + `push_pin`, `worker.py` pin block,
`tests/test_b7d_provider_pin.py`), proved each pin through the hermes-tune TEST profile and proved a
3-child stub swarm end to end (section 8 - SUPERSEDED by the real-gate B7d2 run in section 9; cite
only section 9 as gate proof). B7z (this job) adds mid-run provider failover in
`provider_spread.py`, tiny-call provider identity evidence, the live-router merge prerequisite +
smoke test, and the full rollback procedure (section 5). Nothing live was touched; section 3's router change was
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

B7z additions to the same module (mid-run failover):

- `choose(..., avoid=[...])`: provider ids in `avoid` are treated as unavailable for that call only
  (existing calls unchanged; `avoid` defaults to empty and is echoed in `result["avoid"]`).
- `classify_provider_error(text)` -> `"limit"` (429 / rate limit / usage limit / quota / credits /
  allowance) | `"error"` (5xx, timeout, connection reset, upstream/provider unavailable, auth,
  payment) | `None` (normal job-quality failure -> do NOT failover).
- `failover(failed_provider, error="", subjob=..., running=[{"id","provider"}...], health=...,
  now=...)`: re-runs `choose()` with `avoid=[failed_provider]` and the failed child as the only
  free slot; other running children keep their pins. `action` = `"switch"` (provider/pin/
  launch_args for another allowed provider, always != failed) or `"hold"` (queue: `hold=True`,
  `queue=True`, `held=[subjob]`) or `"none"` (quality failure, unchanged path). For switch/hold
  it always returns `requeue={"cls": "limit", "counts_attempt": False}`, `counted_attempt=False`,
  `retries_used=0`, `parent_failed=False`, and logs one `PROVIDER-FAILOVER ...` INFO line.
  `pin` (schema `provider-spread/pin/1`) carries `failover_from=<failed>`; Nebius is refused.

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

### 2.1 Provider identity - exact model behind each slug (B7z tiny calls, 2026-12-17)

Probe (2026-12-17 10:43-10:55 PT): one `GET /models` and one tiny `POST /chat/completions`
(prompt "Reply with the single word ok", `max_tokens: 64`, `temperature: 0`) per endpoint, keys
read from `C:\hermes\home\profiles\hermes-tune\.env` in-process (names `OPENKODO_API_KEY`,
`OPENCODE_GO_API_KEY`, `COMMANDCODE_API_KEY`; values never printed or written). Full JSON:
`work\evidence\identity_probe.json` + `work\evidence\identity_models_detail.json` in the B7z job
folder. All four endpoints answered `/models` 200 and the tiny chat 200 with content `"ok"`.

| provider | slug | catalog evidence | tiny completion | exact revision proven? |
|---|---|---|---|---|
| `openkodo` | `deepseek-v4.1-flash-1214` | id `deepseek-v4.1-flash-1214`, name "DeepSeek V4.1 Flash 1214" (also has `deepseek-v4.1-flash-1017`, `-economy`) | 200, `model` field `deepseek-v4.1-flash-1214`, content `ok`, usage 36+10 | YES - the provider's own model id/name is 1214 |
| `opencode_go` | `deepseek-v4.1-flash` | id `deepseek-v4.1-flash`, name "DeepSeek V4.1 Flash 1214", `canonical_id: deepseek/deepseek-v4.1-flash-1214`, description "December 14 update of DeepSeek V4.1 Flash..." (same on `https://opencode.ai/zen/go/v1` and the router's `https://opencode.ai/inference/go/openai/v1`); `-fast` is a separate id that shares the canonical_id (never selected) | 200 on both endpoints, `model` field `deepseek-v4.1-flash`, content `ok`, `usage.opencode.billing_source="go"`, `list_cost=1.32e-05` | YES - provider catalog `canonical_id` is `deepseek/deepseek-v4.1-flash-1214`; the served slug is the non-fast 1214 entry |
| `goat` | `deepseek/deepseek-v4.1-flash` | id `deepseek/deepseek-v4.1-flash`, name "DeepSeek V4.1 Flash (latest)", context 1,000,000, NO `canonical_id` / revision / release field (also `-fast`, `-ultrafast` ids; never selected) | 200, `model` field `deepseek/deepseek-v4.1-flash`, content `ok`, usage 36+13 | **NO - not provable.** GOAT labels the slug "(latest)" and exposes no revision id; it cannot be proven to be pinned to 1214. Treat GOAT as "DeepSeek V4.1 Flash (latest)"; re-probe if GOAT rotates. Do not claim 1214 for GOAT. |

Note: `GET https://api.commandcode.ai/provider/v1/models` returns 403 without a browser-like
User-Agent (Cloudflare-style filter); with `User-Agent: hermes-agent/b7z-tiny-probe` it returns
200. Chat completions worked with the Hermes-style UA. `x-opencode-session` is required by
OpenCode Go (`MissingSessionID` 400 without it); Hermes built-in `opencode-go` and the router's
own `session_header: x-opencode-session` both send it.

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

Endpoint check (RESOLVED 2026-12-17 by B7z): Hermes' built-in `opencode-go` provider calls
`https://opencode.ai/zen/go/v1` and that endpoint answers 200 for `deepseek-v4.1-flash` with the
profile's `OPENCODE_GO_API_KEY` (pinned call through hermes-tune succeeded, billing host
`opencode.ai`). The URL in `router.yaml`'s `opencode_go` entry
(`https://opencode.ai/inference/go/openai/v1`) is the router's own config, not the Hermes CLI
endpoint - leave it alone and do NOT set `OPENCODE_GO_BASE_URL` for pinned children.
**B7z verified the router's own OpenCode Go failover endpoint** with a controlled tiny call
(2026-12-17 10:55 PT, `work\evidence\identity_models_detail.json`): `GET .../inference/go/openai/v1/models`
200, `POST .../inference/go/openai/v1/chat/completions` 200 with the router's header
`x-opencode-session`, body `model: deepseek-v4.1-flash`, content `"ok"`, HTTP 597 ms,
`usage.opencode.billing_source="go"`. The same probe against `https://opencode.ai/zen/go/v1`
also returned 200 with `billing_source="go"`. No proxy/env override needed.

### 3.1 Live-router merge prerequisite + smoke test (B7z)

**MERGE PREREQUISITE (blocking)** - before any `provider_pin_enabled` deploy on live, every live
`router.yaml` copy must carry the B7d host guard on the legacy `deepseek-v4.1-flash` trigger:

```yaml
trigger_models:
  - model: deepseek-v4.1-flash
    host: api.openkodo.ai
```

As of 2026-12-17 the live copies are still pre-B7d and FAIL the gate: repo mirrors
`live/hermes-home/plugins/refusal-router/router.yaml`,
`live/profiles/{hermes-slave,hermes-tune}/...` (sha256 `12b9a1f6...`) and
`live/profiles/HARD/...` (sha256 `fa66881b...`), matching
`C:\hermes\home\plugins\refusal-router\router.yaml` (sha256 `12b9a1f6...`) and the HARD/slave
profile copies. Without the guard, a pinned `--provider opencode-go -m deepseek-v4.1-flash` call
has model `deepseek-v4.1-flash` at host `opencode.ai`; `_trigger_match` returns True (no host
constraint) and the router silently serves it through the chain starting at OpenKodo - the exact
"OpenCode Go pins silently sent to OpenKodo" failure. The gate checks, per copy: chain ==
`[openkodo, opencode_go, commandcode]` with no Nebius provider block; `_trigger_match` False for
`deepseek-v4.1-flash` at `opencode.ai` (both OpenCode hosts) and for
`deepseek/deepseek-v4.1-flash`; True for `deepseek-v4.1-flash-1214` at `api.openkodo.ai`. It is
implemented as `live_router_gate()` in `tests/test_r2_b7z.py` (TEST copy passes; live mirrors fail
until the diff above is applied at merge).

**SMOKE TEST (run right after applying the guard on live, before enabling pins):**

1. Note the current line count of `refusal-router.log` (live dir; TEST:
   `C:\hermes\home\profiles\hermes-tune\plugins\refusal-router\refusal-router.log`).
2. Run one tiny pinned OpenCode Go call:
   `hermes -p hermes-slave --provider opencode-go -m deepseek-v4.1-flash -q "reply with the single word ok"`
   (TEST profile equivalent: `-p hermes-tune`; or the gateway caller that uses the pinned launch).
3. PASS only if: the reply is `ok`; `refusal-router.log` gained **0 lines** for that call (no
   `PRIMARY-OK`, no router chain line); and the Hermes agent log/usage line shows the real
   provider (`https://opencode.ai/...`, `opencode-go`) - logs must match the real provider, never
   OpenKodo. Any new refusal-router line on an OpenCode Go pin = FAIL: stop, restore the router
   backup by sha256, do not enable pins.
4. Control: one unpinned `hermes -p hermes-tune -q "reply with the single word ok"` must add a
   router `PRIMARY-OK ... openkodo` line (the trigger still fires for OpenKodo-hosted calls).
5. Repeat step 2 with a GOAT pin (`--provider commandcode -m deepseek/deepseek-v4.1-flash`):
   expect `ok` and 0 new router lines.
6. Record in section 10: date/time, log line counts before/after, and the provider line from the
   agent log. (TEST-side passthrough was already proven in the B7d pin runs: OpenCode Go session
   showed 0 refusal-router lines vs OpenKodo 1 `PRIMARY-OK`.)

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
5. B7z mid-run failover (module + tests in this job; the dispatcher.py hook is a merge-time
   integration line because dispatcher.py collect/requeue is shared with other jobs): when a
   running pinned GOAT or OpenCode Go child ends with a provider limit/error, the dispatcher must
   call, before the normal failure path:

   ```python
   err = <child failure/limit text>
   if provider_spread.classify_provider_error(err):
       fo = provider_spread.failover(j["provider_pin"]["provider"], err, subjob=j["id"],
                                     running=[{"id": o["id"], "provider": o["provider_pin"]["provider"]}
                                              for o in running_pinned_children if o["id"] != j["id"]],
                                     health=provider_health(c, now), now=now)
       log(fo["line"])
       # requeue with fo["requeue"]["cls"] == "limit": refunds _counted_this_attempt, retry_not_before
       # = now + limit_retry_s, retries NOT incremented, job stays queued, parent stays swarming.
       self.requeue(c, j, err, cls=fo["requeue"]["cls"])
       if fo["action"] == "switch":
           # next launch uses the new pin (inbox <key>.pin.json before brief, provider_pin job field)
           j["provider_pin"] = fo["pin"]; j["provider"] = fo["provider"]
       # action "hold": stays queued (hold_reason "provider spread hold: ..."), retried later.
   ```

   Never pass `cls="infra"` or `"quality"` for a provider limit/error: those increment `retries`,
   hit `max_attempts`, move the child to `failed`, and (`swarm.py` line 68) a failed child fails
   its parent. Dispatcher's current `classify_failure` maps `429` -> `limit` but `HTTP 502 Bad
   Gateway` / `ReadTimeout` -> `infra`; `tests/test_r2_b7z.py` simulates both a GOAT 429 and an
   OpenCode Go 502 through `failover()` + the real `Router.requeue()` and asserts
   `counted_attempts` is refunded, `retries` stays 0, state is `queued`, and the parent stays
   `swarming`.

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

## 5. Rollback (B7z rewrite - full procedure, test copy or live merge)

Scope: remove the whole provider-pin layer (B7d + B7d2 pin commits, plus B7z failover) and return
dispatcher/worker/router to pre-pin behaviour. **Never delete a pin to force default routing**:
deleting one child's `*.pin.json` is not a rollback - a running child's argv is already fixed, a
queued child is still running pin code, and the sibling allocations were computed with that child
in the pool. Do the steps below in order.

**Pin-work commits (repo-B7 `tune-B7`, oldest first; every commit that added or carried pin
logic - later `[R2-*]` commits on top also touch dispatcher.py/worker.py, and the B7z commits add
`failover` in provider_spread.py):**

| commit | pin-work change |
|---|---|
| `5d0ffb8` | B7d loop1: pin swarm sub-jobs (provider_spread.choose in launch -> inbox pin -> worker --provider/-m) |
| `b316978` | B7d merge tune -> tune-B7: REWORK1 A/C/U + pinning |
| `c54f666` | B7d merge tune-B -> tune-B7: worker conflict resolved to reconciled worker; pin block re-applied in 6102838 |
| `6102838` | B7d loop2: re-apply pin block on reconciled worker, tools_dir wiring, tests green |
| `605a9f3` | B7d loop3: merge plan + provider-spread docs (router trigger, backup/rollback) |
| `b9cd389` | B7d loop4: doc accuracy after opening files/logs |
| `d7ecf40` | B7d loop5: merge-safety test for DEFAULT_CFG swarm+pinning defaults |
| `2631069` | B7d2 loop1: worker-reconciled.md source/sha -> d7ecf40 |
| `c929ceb` | B7d2 loop2: worker-reconciled.py header sha |
| `5dfbe20` | B7d2 loop3: provider-spread.md section 9 real-gate proof |
| `8d6ba21` | B7d2 loop4: merge-plan section 12 B7d2 proof |
| `5a20ec5` | B7d2 loop5: final doc consistency |
| `bfdf3e2` | B7d2 sync worker-reconciled.py from d7ecf40 (carries the pin block) |
| `7b28e86` | merge tune (B7d2 etc.) into tune-B7 - carried pin work into the branch |
| `[R2-B7z]` commits | B7z failover/identity/rollback (list in `result.md` / `git log --grep R2-B7z`) |

Do **not** `git revert` these blindly on the shared branch (merges and other jobs' commits are
interleaved, and reverting a merge needs `-m`); restore the backed-up files and verify by sha256.

1. **Freeze intake.** Create `C:\AI\shared\jobs-tune\PAUSED` (the dispatcher's PAUSED marker:
   `PAUSED = SHARED / "PAUSED"`). New launches stop; running jobs finish. Remove it only after
   step 6 is green.
2. **Drain or cancel active swarms** (states `swarming` = parent, `waiting-deps` = child waiting
   for deps). In the dispatcher state file (TEST:
   `C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher-state.json`) list them:
   `python -c "import json;s=json.load(open(r'C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher-state.json',encoding='utf-8'));print([k for k,j in s['jobs'].items() if j.get('state') in ('swarming','waiting-deps')])"`
   - DRAIN (preferred): wait until that list is empty - watch `dispatcher.log` for
     `SWARM COMPLETE` / `GATE PASS` / parent `ready-for-qa`, or `PAUSED ...` lines. Never kill
     worker processes while jobs are active (GAME-RULES #34).
   - CANCEL (if draining is too slow): for each active swarm's game slug run
     `python C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher.py --drop <game-slug> --reason "B7 rollback"`
     then wait one dispatcher tick; the dropped marker cancels the parent and its siblings
     (`cancel_game`), state becomes `cancelled`/`dropped`. Re-check the list is empty.
3. **Restore backed-up files by sha256 hash.** Back up before you touch anything (and at merge,
   before deploying): `mkdir C:\AI\shared\hermes-tuning\backups\b7-pin-rollback-<YYYYmmdd-HHMMSS>`,
   copy `dispatcher.py worker.py worker.json config.json router.yaml` from the target into it and
   run `sha256sum dispatcher.py worker.py worker.json config.json router.yaml > manifest.sha256`.
   Pre-pin baseline (TEST copy read-only, 2026-12-17; copies + manifest also in the B7z job
   folder `work\evidence\rollback-baseline\`):
   - `dispatcher.py` `4b49cde55df62e71430a4c9b67a40e1bf576f939b3fd584ed62084bc6566019c`
   - `worker.py` `191740273dad0e78e67525515154c38acbcc2af3992e0137820a3a1a04f991ad`
   - `worker.json` `de876622ae2ebcdc36f0c6ca7a0f3c14a6f0aa766fb409dba21c2903f2506e67`
   - `config.json` `5b639b80ac685d630ed37ef3af8df96db8da6836b95f3414c050c061e4c8d1d8`
   - `router.yaml` (pre-B7d) `12b9a1f6a8e1d1fb64a399da4496bde355097a23b06fae37b2fa5d4a8be5b85c`
     (== `router.yaml.bak-20261217-b7d-hosttrigger`; post-B7d TEST copy is
     `953ee54c5fe5d98fb38d82a5292816b39eb8750eb7bfe9b7ca9f9c507953a5d0`; live main
     `C:\hermes\home\plugins\refusal-router\router.yaml` is `12b9a1f6...` and was never touched)
   - repo-B7 baseline blobs at the parent of the pin work (`5d0ffb8^`): `dispatcher.py`
     `2743475921e2bc94f92ff99a20e4c20e97de5a24a680eae76b46d8ba3c714fbd`, `worker.py`
     `191740273dad0e78e67525515154c38acbcc2af3992e0137820a3a1a04f991ad`, `worker.json`
     `de876622ae2ebcdc36f0c6ca7a0f3c14a6f0aa766fb409dba21c2903f2506e67`, `provider_spread.py`
     `1b9d2894fb762a1397fb0cfceed991db8b7358738b651555184905086827172d`, `provider-spread.md`
     `a1d2847cd07487b74d568ced862f1a2f7eb3a76270d4663c8ef941d8bfea6818`. CAUTION: `5d0ffb8^`
     predates B7a/B7b/R1-B and later merges - do not overwrite the current tree with those blobs;
     use the pre-deploy backup directory as the restore source (the `5d0ffb8^` hashes are only a
     check that the pin hunks were removed).
   - Restore: copy the backup files over the target (`C:\AI\shared\hermes-tuning\test-dispatcher\`
     for TEST; the live deploy paths at merge), then verify
     `(cd <target> && sha256sum -c manifest.sha256)` -> every line `OK`. Router: copy the
     pre-B7d `router.yaml` backup back and verify sha256 == `12b9a1f6...` (this removes the added
     `host: api.openkodo.ai` on the legacy trigger; router.yaml hot-reloads, but verify the log).
4. **Clean leftover `*.pin.json` and pin state** - only after step 2 shows no active swarms and
   step 3 restored pin-free code:
   - Files: `find <inbox> <jobs-local/SHARED> -name '*.pin.json'` and every child job folder's
     `provider_pin.json`; delete them. TEST inbox:
     `C:\AI\shared\hermes-tuning\test-dispatcher\inbox`; TEST jobs:
     `C:\AI\shared\jobs-tune\jobs-local`; live: live inbox + SHARED.
   - State: back up `dispatcher-state.json` first; for each job remove `provider_pin`, `provider`,
     `pin`, `assigned_at`; for jobs whose `hold_reason` starts `provider spread hold`, clear
     `hold_reason`, `hold_class` and `retry_not_before` so they relaunch unpinned. Remove no other
     fields. In worker state remove any `provider_pin` key.
   - Again: never delete a pin to force default routing; this cleanup only removes the inert
     remnants after the layer is rolled back.
5. **Restart the test dispatcher/worker (python code is not hot-reloaded).** Stop the two TEST
   processes with `C:\AI\shared\hermes-tuning\test-dispatcher\stop-test-dispatcher.ps1`, start
   them with `start-test-dispatcher.ps1`, and confirm the new pids in `dispatcher.log`/worker log.
   (Live: restart live dispatcher/workers per the merge plan after state is clean; do NOT touch
   live Hermes gateway 18312 / slave 12856 / router 812 / 8768 for a TEST rollback.)
6. **Post-rollback verification** (all must pass before removing PAUSED):
   - `(cd <target> && sha256sum -c manifest.sha256)` -> all `OK`;
     `python -m py_compile dispatcher.py worker.py` (plus `provider_spread.py` in repo-B7) -> exit 0.
   - `grep -c 'provider_spread\|PROVIDER-PIN\|PROVIDER-SPREAD\|PROVIDER-FAILOVER' <target>/dispatcher.py <target>/worker.py`
     -> 0 hits each.
   - `find <inbox> <jobs-local/SHARED> -name '*.pin.json'` -> 0; `provider_pin.json` -> 0;
     dispatcher state has no `swarming`/`waiting-deps` and no `provider_pin` keys.
   - Start the TEST dispatcher/worker and let one tiny stub run: `dispatcher.log` shows `ROUTE` +
     `START` and **no** `PROVIDER-PIN`/`PROVIDER-SPREAD`/`PROVIDER-FAILOVER` lines; the command /
     agent log shows no `--provider`/`-m` pin flags and usage hits the profile default
     (`api.openkodo.ai`); worker log has no pin errors.
   - Router: on the restored pre-B7d router.yaml the OpenCode Go passthrough gate in
     `tests/test_r2_b7z.py` fails BY DESIGN (the router intercepts again = pre-pin behaviour);
     `refusal-router.log` shows `PRIMARY-OK ... openkodo` for the stub. If instead you are
     rolling back only the pin layer but keeping the B7d router host guard (allowed: the guard is
     harmless without pins), state that explicitly and expect the gate to pass.
   - Remove `C:\AI\shared\jobs-tune\PAUSED` last.

## 6. How to verify (B7b now, B7d/B7z after merge)

Acceptance map (all in `tests/test_provider_spread.py`, 19 tests / 195 checks; the 19th,
`test_b7z_failover_api`, covers B7z avoid/classify/failover):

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
# -> checks: 195 passed, 0 failed, 19 tests ... PROVIDER-SPREAD TESTS PASS
python C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\provider_spread.py
# -> demo table: n=1..10 mixes before/after the switch + limited + hold PROVIDER-SPREAD lines
```

B7z (all in `tests/test_r2_b7z.py`):

```bash
python C:\AI\shared\hermes-tuning\repo-B7\tune\test-dispatcher\tests\test_r2_b7z.py
# -> B7Z TESTS PASS ... (failover switch/hold/none, simulated GOAT 429 + OpenCode Go 502
#    through Router.requeue: queued, counted_attempts refunded, retries 0, parent swarming;
#    doc checks: rollback terms/hashes/commits, B7d superseded, OpenKodo 1-of-10 question;
#    live_router_gate: TEST router passes, live mirrors fail until the host guard is applied)
```

At merge, also:
- Apply the live-router prerequisite + smoke test in section 3.1 (blocking).
- Apply the dispatcher failover hook in section 4 item 5 (without it a GOAT/OpenCode Go
  mid-run 502/timeout still takes the `infra` retry path that can fail the child and parent).
- `python worker.py --print-cmd "<brief text>" --config worker.json` with a `provider_pin.json`
  present, and confirm the argv contains `--provider` / `-m` with the pinned provider and no secrets.
- One tiny pinned call: `hermes -p hermes-tune --provider opencode-go -m deepseek-v4.1-flash -q
  "reply with the single word ok"`; confirm `refusal-router.log` shows no OpenKodo `PRIMARY-OK`
  for it (passthrough) and the reply came back from OpenCode Go.
- `provider_health()` limited -> the limited provider is absent from `providers_used`; all three
  limited -> `choose()` returns `hold: true`.

## 7. Open items / assumptions (B7d, B7z)

- RESOLVED in B7d: `worker.py` pin hook (see section 4); router host-scope change (section 3, applied
  to the TEST profile hermes-tune only - repeat on the live router.yaml at merge); OpenCode Go
  endpoint (section 3: built-in endpoint works, no env override); OpenKodo spread capacity stays 1.
- Default OpenKodo spread capacity is 1 (Boss: OpenKodo first, the rest to Go/GOAT; 3+ concurrent
  must use all 3). If Boss wants more OpenKodo slots per swarm, pass `openkodo_capacity` (or put
  `openkodo_capacity` in the health/config dict); 3+ concurrent still clamps to `n - healthy
  fallbacks`.
- Still open for the router owner: NONE for the OpenCode Go endpoint - RESOLVED by B7z tiny call
  (section 3): `https://opencode.ai/inference/go/openai/v1` (the router's `opencode_go.base_url`)
  answered `/models` 200 and a tiny chat 200 with `x-opencode-session`, content `ok`,
  `usage.opencode.billing_source="go"`. The merge-time router prerequisite is now the host guard
  + smoke test in section 3.1, not the endpoint.
- B7z mid-run failover: `provider_spread.classify_provider_error()` + `failover()` + tests are in
  `provider_spread.py` / `tests/test_r2_b7z.py`; the **dispatcher.py hook is still to be applied
  at merge integration** (section 4 item 5; dispatcher.py is shared with other jobs). Until that
  hook lands, a GOAT/OpenCode Go pin that hits a 5xx/timeout still goes through
  `classify_failure` -> `infra` (counts a retry; after `max_attempts` the child fails and
  `swarm.py` fails the parent). A 429/limit already maps to `limit` and requeues without counting.
  The hook changes the cls to `fo["requeue"]["cls"]` ("limit") and stores the new `fo["pin"]`.
- OWNER QUESTION (B7z - decision for Boss, split NOT changed): OpenKodo gets **1 of 10**
  concurrent sub-jobs with the default `openkodo_capacity = 1` (n=10 -> OpenKodo 1, OpenCode Go 3,
  GOAT 6 pre-switch; 1 / 5 / 4 after Sun Dec 20 16:00 PT). Does that fit "OpenKodo first"? "First"
  is implemented as: OpenKodo takes the first slot(s) and the parent/default path, not the
  majority. If Boss means "OpenKodo takes as many of the 10 as its own capacity allows", raise
  `openkodo_capacity` in health/config (3+ concurrent still clamps to `n - healthy fallbacks`); if
  1-of-10 is intended, no change. Left as-is pending Boss's answer.
- Provider identity decision (B7z, section 2.1): OpenCode Go's slug `deepseek-v4.1-flash` proves to
  `deepseek/deepseek-v4.1-flash-1214` via its catalog `canonical_id`; OpenKodo's id is
  `deepseek-v4.1-flash-1214`; GOAT's `deepseek/deepseek-v4.1-flash` is labelled "DeepSeek V4.1
  Flash (latest)" and CANNOT be proven to be 1214. If a hard 1214-only guarantee on GOAT is
  required, GOAT must be dropped from the pinned roster or replaced once it exposes a revision
  slug; leaving it in means accepting "latest" on GOAT (router's auxiliary/fallback path already
  used the same slug).
- `tune/test-dispatcher/worker.json` (TEST copy) now carries
  `"tools_dir": "C:\\AI\\shared\\hermes-tuning\\tools-B"` so the reconciled worker (R1-B B4/B5)
  finds `jobtypes.py`; the live `worker.json` omits `tools_dir` and uses the live default
  `C:\\AI\\device-router\\tools`, which must contain `jobtypes.py` + `job-types.json` at merge
  (see `worker-reconciled.md`).

## 8. B7d verification - stub swarm end to end (SUPERSEDED by B7d2, section 9)

**SUPERSEDED by B7d2 (section 9).** This run used the relaxed stub gate (`pass_score 7`,
`min_loops 1`), so children passed with loops=1; do not cite section 8 as gate proof. The
real-gate run (pass_score 9, min_loops 5, shipped DEFAULT_CFG) is section 9. Kept for history:
the pin/dispatcher/routing log evidence below is still real for its run.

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

## 10. B7z evidence index and merge record

Job folder `C:\AI\shared\jobs-tune\jobs-local\20261217-101749-r2-B7z-provider-rollback__a1\work\`:

- `probe_identity.py`, `probe_identity_detail.py` - tiny-call probes (keys read in-process from the
  hermes-tune `.env`; never printed or written to disk).
- `evidence\identity_probe.json`, `evidence\identity_models_detail.json` - `/models` + tiny chat
  results for openkodo, opencode_go (zen and router endpoints) and goat (section 2.1 / 3).
- `evidence\rollback-baseline\` + `manifest.sha256` - pre-pin TEST copies of dispatcher.py,
  worker.py, worker.json, config.json and pre-B7d router.yaml with their sha256 (section 5).
- `tests/test_r2_b7z.py` - failover unit tests, simulated GOAT-429 / OpenCode-Go-502 requeue through
  `Router.requeue`, doc/rollback/owner-question checks, `live_router_gate()`.
- TEST router probe used `C:\hermes\home\profiles\hermes-tune\plugins\refusal-router\router.yaml`
  (sha256 `953ee54c...`); its pre-B7d backup is `router.yaml.bak-20261217-b7d-hosttrigger`
  (`12b9a1f6...`, equals live).

Verification run (B7z, 2026-12-17, Python 3.14.11, repo-B7 tune-B7):

- `tests/test_r2_b7z.py`: 15/15 tests, 192 checks, `B7Z TESTS PASS`.
- `tests/test_provider_spread.py`: 19 tests / 195 checks PASS (includes `test_b7z_failover_api`).
- `tests/test_b7d_provider_pin.py`: 12/12 PASS.
- All 16 files in `tune\test-dispatcher\tests`: 14 pass; `test_batch_r1u.py` 18/19 (known
  merge-plan source-hash test `test_merge_plan_source_hashes_match_files`, pending final
  integration) and `test_r2_plan.py` 1/11 (known, pending final integration).
- Simulated failures through `Router.requeue`: GOAT `ERROR 429 rate limit exceeded` -> failover
  switch, `class=limit` refund, retries 0, child requeued, parent stays `swarming`; OpenCode Go
  `HTTP 502 Bad Gateway` -> failover switch, `class=limit` (without the hook the default `infra`
  class counts a retry and fails the child at `max_attempts`, which is why the hook is required);
  quality/gate failures -> `action=none` (no provider move).
- Tiny identity calls 2026-12-17: `/models` 200 and tiny chat 200 on openkodo, opencode_go (zen and
  router endpoints) and goat; openkodo + opencode_go resolve to DeepSeek V4.1 Flash 1214, goat slug
  is labelled "(latest)" and cannot be proven to be 1214 from the API.

Live-router smoke record (fill in at merge, before `provider_pin_enabled`):

- date/time:
- `refusal-router.log` lines before -> after OpenCode Go pin: ___ -> ___ (must be equal)
- agent log provider/base_url line for OpenCode Go pin: ____________________ (must show opencode.ai,
  not api.openkodo.ai)
- `refusal-router.log` lines before -> after GOAT pin: ___ -> ___ (must be equal)
- unpinned control: `PRIMARY-OK ... openkodo` line: YES / NO
- result: PASS / FAIL (FAIL -> restore router backup `12b9a1f6...`, do not enable pins)
