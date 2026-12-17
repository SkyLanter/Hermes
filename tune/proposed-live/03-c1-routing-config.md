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

## R1-U Unreal rule (no config key; code-enforced)

Boss rule 07:33 PT Dec 17: any Unreal job or sub-job goes to the NUC first, then the Scar, and to the Acer ONLY as a
last resort when the NUC and the Scar are both unavailable (offline) or over their RAM gates (NUC 80%, Scar 85%).
Hard Unreal jobs never go to the Acer (hard never goes to the Acer at all, R1-C C4). No config key is needed; the
rule is in `dispatcher.py` (`UNREAL_ORDER`, `UNREAL_LAST_RESORT`) like `HARD_NEVER_DEVICES`, so a live config with
or without `overflow_order` behaves the same.

Detection (`detect_unreal` / `is_unreal_job`), first match wins:
1. brief header `unreal: no|false|0` -> not Unreal (explicit override);
2. brief header `unreal: yes|true|1` -> Unreal;
3. `kind:` containing `unreal` (`unreal`, `unreal-cpp`, `unreal-blueprint`, ...) -> Unreal;
4. a clear marker anywhere in the brief text: `<name>.uproject`, `UE5` / `UE4` / `UE-5` / `UE 5`, `Unreal Engine`,
   `Unreal 5` / `Unreal 4`, `Unreal C++`, `Unreal Blueprint(s)`, `UnrealEditor` / `UnrealBuildTool` / `UnrealPak` /
   `RunUAT` / `BuildCookRun`, or cook/cooking/cooked/package/packaging within 40 chars of
   `Unreal`/`Unreal Engine`/`UE5` on one line;
5. otherwise not Unreal: ordinary prose ("unreal deal", "feels unreal", "a blueprint for the app", "package",
   "cook", "UE" alone, lowercase "unreal") never triggers.

Routing: `UNREAL_ORDER = {"hard": ["nuc", "scar"], "easy": ["nuc", "scar", "acer"]}` - NUC under 80%, then Scar
under 85%, then (EASY Unreal only) Acer under 85% when NUC and Scar are both ineligible (offline, worker not
running, over RAM gate, max_jobs reached, infra-avoided). A held Unreal job stays queued with
`no device room (unreal hard: NUC and Scar unavailable or over RAM gate; Acer never for hard)` or the matching
`unreal easy` reason. ROUTE lines for Unreal jobs carry `unreal=yes` after `prio=`; non-Unreal lines are unchanged.
The same `route()` runs for new jobs, retries, infra requeues, offline rerouting, schedule and the direct-launch
guard; B7 swarm children use the same router (set `"unreal": true` on the child, give it a kind containing unreal
or a title/`brief`/`text` with a clear marker, or create it with `make_job()` from its brief). No live config
change is required for this rule.
