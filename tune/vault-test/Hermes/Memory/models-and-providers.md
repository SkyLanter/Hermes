# Models and providers

## Rule
- DeepSeek V4.1 Flash 1214 only - every chat, delegation, subagent and vision/image check.
- No other provider: Nebius was removed Dec 15 2026 and is never called (no provider block in
  router.yaml or the profiles), never an uncensored or abliterated model, never the `-fast` /
  `-ultrafast` variants. Keys live in env/auth files - never print or copy them.

## Smart router (refusal-router plugin)
- Config: `C:\hermes\home\plugins\refusal-router\router.yaml` (hot-reloads on save; log
  `refusal-router.log` in the same folder; off switch `enabled: false`).
- Order for every main-agent call: OpenKodo first. Only when OpenKodo is limited/429/down
  does the call move to the OpenCode Go / GOAT (Command Code) split.
- Split: OpenCode Go / GOAT 30/70 (`split_ratio_goat: 0.7`) until Sun Dec 20 2026 4:00 PM PT,
  then 50/50 (`split_ratio_goat: 0.5`), session-hash split (`split_mode: session_hash`).
- `rotation_mode: off` - no round-robin across the whole chain.
- When all chain providers are limited: the call queues and retries the chain every 120 s
  (`all_limited_wait_s: 120`). It never falls back to Hermes's own active model.
- Chain: `[openkodo, opencode_go, commandcode]`; `fallback` is empty.
- Trigger models (router intercepts these labels): `deepseek-v4.1-flash`,
  `deepseek-v4.1-flash-1214`.
- Plugin code or main config change needs a gateway restart; desktop app needs close/reopen.

## Profiles on the NUC
- default = `C:\hermes\home\config.yaml`: main `custom:openkodo` / `deepseek-v4.1-flash-1214`;
  vision same model, base `https://api.openkodo.ai/v1`, fallback chain opencode-go
  (`deepseek-v4.1-flash`) then commandcode (`deepseek/deepseek-v4.1-flash`); webapp port 9120.
- hermes-slave = `C:\hermes\home\profiles\hermes-slave\config.yaml`: same model/vision;
  webapp port 9121; slack platform disabled; runs queue jobs first.
- hermes-tune = `C:\hermes\home\profiles\hermes-tune\config.yaml`: same model/vision; webapp
  port 9122; gateway standalone; slack disabled.
- Every profile declares provider `openkodo` only (base `https://api.openkodo.ai/v1`, model
  `deepseek-v4.1-flash-1214`, context 1,000,000); the `strata` custom provider is a local
  declared option, not the default. No profile or router block lists Nebius.

## Hermes app
- Update via Microsoft Store only. Windows scripts: use `npx.cmd` / `npm.cmd`; shims in
  `C:\hermes\home\bin`.
