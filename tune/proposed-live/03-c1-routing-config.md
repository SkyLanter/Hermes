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
