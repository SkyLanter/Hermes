# Proposed live (merge-time, NOT run): device-router config for Batch C1 routing order

Not applied by the C1 job. The live config lives on the NUC at `C:\AI\device-router\config.json` and is maintained by
Retard at merge time. This note lists the keys to add/change there so the live dispatcher implements Boss's machine
roles (NUC first while under 80% RAM, overflow hard -> Scar ONLY, easy -> Acer then Scar while under 85%, both gates
leave >= 2 GB reserved). R1-C C4: a hard job must NEVER go to the Acer; the code enforces this
(`HARD_NEVER_DEVICES = ("acer",)` in `route_order`/`device_check`/`launch`) even if a config still lists acer for hard.

## What the live config has today (read-only check 2026-12-16)

- `difficulty_map`: `hard -> [scar, acer]`, `easy -> [acer, scar]` (no NUC in the overflow lists; the live dispatcher
  puts `primary` first itself). `difficulty_map` is legacy: `overflow_order` replaces it, and for hard jobs the Acer
  is dropped by `HARD_NEVER_DEVICES` whatever either list says.
- `devices.nuc`: `ram_gate_pct 80`, `max_jobs null`; `devices.scar` / `devices.acer`: `ram_gate_pct 85`.
- No `ram_cost_pct`, `reserve_gb`, `overflow_order`, `nuc_first`, `peak_hold_enabled`, `expected_minutes`,
  `provider_health_enabled`, `provider_stale_s`, `limit_retry_s`, `infra_avoid_s` keys yet (defaults in
  `dispatcher.py` `DEFAULT_CFG` fill them in).

## Keys to merge into the live config.json (dispatcher.py defaults already match if omitted)

```json
{
    "nuc_first": true,
    "overflow_order": {"hard": ["scar"], "easy": ["acer", "scar"]},
    "transfer_base_s": 120, "transfer_min_bps": 1048576, "transfer_max_s": 7200, "transfer_retries": 2,
    "ram_cost_pct": {"design": 4, "prototype": 8, "build": 15, "polish": 10, "packaging": 4,
                     "writing": 2, "research": 3, "coding": 6, "review": 2, "ops": 2, "default": 5},
    "reserve_gb": 2.0,
    "provider_health_enabled": true,
    "provider_stale_s": 1800,
    "provider_files": {"openkodo": "C:\\hermes\\home\\plugins\\cost-footer\\usage-openkodo.json",
                       "opencode": "C:\\hermes\\home\\plugins\\cost-footer\\usage-opencode.json",
                       "goat": "C:\\hermes\\home\\plugins\\refusal-router\\usage-state-commandcode.json"},
    "limit_state_dir": "C:\\hermes\\home\\plugins\\refusal-router",
    "limit_state_files": {"openkodo": "limit-state-openkodo.json",
                          "opencode": "limit-state-opencode_go.json",
                          "goat": "limit-state-commandcode.json"},
    "limit_retry_s": 600,
    "infra_avoid_s": 60,
    "peak_hold_enabled": false,
    "peak_windows_utc": [[1, 4], [6, 10]],
    "peak_days_utc": [0, 1, 2, 3, 4],
    "peak_min_offpeak": 0.70,
    "heavy_types": ["design", "prototype", "build", "polish"],
    "expected_minutes": {"design": 25, "prototype": 45, "build": 120, "polish": 60, "packaging": 20,
                         "writing": 15, "research": 20, "coding": 30, "review": 10, "ops": 5, "default": 30},
    "devices": {"nuc": {"ram_gb": 16}, "scar": {"ram_gb": 16}, "acer": {"ram_gb": 16}}
}
```

Notes for the merge:

- `ram_gb` per device is optional (report `ram_gb` wins; fallback 16). NUC measured 15.5 GB total on 2026-12-16;
  set the laptops' real values if known, otherwise the default 16 is used for the 2 GB reserve check.
- `peak_hold_enabled` stays **false** until Boss turns E-6 on (tuning jobs run during peak).
- Keep `difficulty_map` as is: it is the legacy fallback when `overflow_order` is absent (hard still never gets the
  Acer because `route_order` filters `HARD_NEVER_DEVICES` after reading either list).
- R1-C C1: `transfer_base_s` / `transfer_min_bps` / `transfer_max_s` / `transfer_retries` size the result-copy
  timeout (`clamp(base + bytes/min_bps, base, max)`; defaults above give a 400 MB result 520 s instead of the 15 s
  call cap). They are optional - the dispatcher defaults match.
- Deploy of the live dispatcher itself is Retard's call; this job only deployed the TEST copy
  (`deploy-test.ps1 -Part dispatcher`).

## Live config reconciliation at merge (R2-PLAN C-2)

Not applied by any job. The merge plan (`dispatcher-merge-plan.md`, section 6) performs this backed-up, verified
step while the router is stopped and before the single unpause:
- verify the live `config.json` still matches the section 4 final-backup hash, then write atomically:
  `overflow_order = {"hard": ["scar"], "easy": ["acer", "scar"]}`, `devices.nuc.ram_gate_pct = 80`,
  `devices.scar.ram_gate_pct = 85`, `devices.acer.ram_gate_pct = 85`, `review.enabled = true`,
  `review.pass_score = 9`, `review.min_loops = 5`; `gate_since` stays absent/null until first start (the dispatcher
  writes the real cutover time on its first start);
- keep every other key (`slack`, `difficulty_map`, `max_jobs`, `review.max_loops`, `review.mode`, ...); the keys in
  the JSON block above stay optional because the `dispatcher.py` defaults match;
- record before/after SHA-256 in `backups\batchA-<ts>\final\config-reconcile.json` and a byte-exact
  `config.reconciled.json` snapshot; the step prints the reconciled values and the snapshot hash;
- rollback restores the section 4 `config.json` byte-for-byte and checks its SHA-256 equals the manifest;
- the smoke's laptop routing overlay (temporary `devices.*.disabled` flags) is always restored byte-for-byte to
  `config.reconciled.json` and hash-verified (merge plan section 8.4).

## R1-U / R2-U Unreal rule, R3-U detection (no config key; code-enforced)

Boss rule 07:33 PT Dec 17: any Unreal job or sub-job goes to the NUC first, then the Scar, and to the Acer ONLY as a
last resort when the NUC and the Scar are both unavailable (offline) or over their RAM gates (NUC 80%, Scar 85%).
Hard Unreal jobs never go to the Acer (hard never goes to the Acer at all, R1-C C4). No config key is needed; the
rule is in `dispatcher.py` (`UNREAL_ORDER`, `UNREAL_LAST_RESORT`) like `HARD_NEVER_DEVICES`, so a live config with
or without `overflow_order` behaves the same.

Detection (`detect_unreal` / `is_unreal_job(job, parent=None)`), current rule (R1-U, R2-U, R3-U):
1. brief header `unreal: yes|true|1|y|on|enabled` -> Unreal (the first word counts, so `yes (UE project)` is yes); an
   unknown value is ignored with a WARNING;
2. brief header `unreal: no|false|0` (also `n|off|disabled`) is NOT an override when a definitive marker (rule 3 or 4) is present: the job
   is still treated as Unreal and a WARNING is logged (`unreal: no conflicts with Unreal markers ...`); the negative
   flag only stands for a brief with no definitive marker (checked at intake, child job and direct launch);
3. `kind:` containing `unreal` in any case (kinds `unreal-*`: `unreal`, `unreal-cpp`, `unreal-blueprint`, ...) -> Unreal,
   as the job's own kind or as a `kind:` header inside the brief text of a child job;
4. a clear engine marker anywhere in the brief text or the title (the file name when there is no `title:`),
   in ANY case with word boundaries: `.uproject` / `.uplugin` / `.uasset` / `.umap`, `unreal engine` / `unreal-engine` /
   `unreal_engine` / `UnrealEngine`, `unreal editor`, `unreal project` / `unreal game` / `unreal level`, `unreal 4` /
   `unreal 5`, `ue4` / `ue5` / `UE-5` / `UE 5`, `UE4Editor` / `UE5Editor`, `unreal-cpp` and the other `unreal-*` kind
   words, `Unreal C++`, `Unreal Blueprint(s)`, `UnrealEditor` / `UnrealBuildTool` / `UnrealPak` / `RunUAT` /
   `BuildCookRun`. One exception to "any case": cook/cooking/cooked/package/packaging within 40 chars of `Unreal`,
   `Unreal Engine` or `UE5` on one line counts only with the engine name written with capitals;
5. otherwise not Unreal: bare `unreal` prose ("unreal results", "unreal deal", "feels unreal"), "a blueprint for
   the app", "package", "cook", "UE" alone never trigger;
6. children: `is_unreal_job(job, parent=None)` is True when the job is Unreal itself OR its parent job is Unreal -
   a child job of an Unreal parent inherits `unreal: true`, and an `unreal: no` on the child does not cancel it. The
   parent can be the parent job, an embedded `job["parent"]`, or a parent job id known to the dispatcher state.
   `is_unreal_job` only answers; it does not store the flag on the child. Swarm/B7 therefore create the child with
   `make_job(..., parent=parent_job)`, set `child["unreal"] = True`, or embed the parent;
7. jobs queued before the merge (no `unreal` field) are checked again from their brief file when the new dispatcher
   starts (`UNREAL-BACKFILL` log lines); if the brief file cannot be read, the check is repeated before dispatch.

Routing: `UNREAL_ORDER = {"hard": ["nuc", "scar"], "easy": ["nuc", "scar", "acer"]}` - NUC under 80%, then Scar
under 85%, then (EASY Unreal only) Acer under 85% when NUC and Scar are both ineligible (offline, worker not
running, over RAM gate, max_jobs reached, infra-avoided, Scar busy-app guard below). A held Unreal job stays queued with
`no device room (unreal hard: NUC and Scar unavailable or over RAM gate; Acer never for hard)` or the matching
`unreal easy` reason. ROUTE lines for Unreal jobs carry `unreal=yes` after `prio=`; non-Unreal lines are unchanged.
The same `route()` runs for new jobs, retries, infra requeues, offline rerouting, schedule and the direct-launch
guard; B7 swarm children use the same router (`is_unreal_job(child, parent=parent_job)`, or set `"unreal": true` on
the child, give it a kind containing unreal or a title/`brief`/`text` with a clear marker). No live config change is
required for this rule.

## X3 Scar busy-app rule (owner, 2026-12-17 11:32; code-enforced, on by default)

While Unreal or Blender runs on the Scar, the Scar gets ZERO jobs of any kind: easy, hard, Unreal, retries, infra
requeues and swarm children. Process names (without `.exe`, any case): `UnrealEditor`, `UE4Editor`, `UE5Editor`,
`UnrealBuildTool`, `ShaderCompileWorker`, `UnrealEditor-Cmd`, `CrashReportClientEditor`, `blender`.

- Hard jobs (Unreal or not) then run only on the NUC under its 80% gate, otherwise they stay queued; never the Acer.
- Easy jobs go NUC, then Acer under 85%. Easy Unreal jobs may use the Acer as their last resort, because the Scar
  counts as unavailable.
- The dispatcher reads the Scar process list over ssh every tick and again right before a launch. If it cannot read the
  list, the Scar counts as busy (fail closed). Log: `SKIP scar: Unreal or Blender running (treated as busy)` or
  `SKIP scar: application probe failed or timed out (treated as busy)`; ROUTE lines show `scar Unreal or Blender
  running`.
- A job already running on the Scar is not killed when one of these apps starts.
- Optional config keys; the `dispatcher.py` defaults already match, so nothing has to be added to the live config:
  `scar_guard_enabled` (default true) and `scar_guard_processes` (default: the list above). The merge refuses a live
  config with `scar_guard_enabled: false`.
- Deploy, live check and rollback: merge plan sections 5.1 and 8.4.
