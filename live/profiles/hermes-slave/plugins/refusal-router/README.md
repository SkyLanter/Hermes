# refusal-router v1.3 (Hermes plugin): GOAT first, OpenCode Go on a GOAT limit, OpenUncensored for everything else

Every main-agent model call is tried on a provider chain. Only a LIMIT moves a call down the chain; a refusal, an
error or a timeout goes straight to OpenUncensored. No extra model calls are spent on detection.

~~~
 1. GOAT (Command Code Provider API, DeepSeek V4.1 Flash)
        | 5-hour / weekly / credit LIMIT, and OPENCODE_GO_API_KEY exists
        v
 2. OpenCode Go (DeepSeek V4.1 Flash)          <- inactive until the Go key exists
        |
 3. OpenUncensored (Hermes's own default model) <- refusal, error, timeout, outage pause, or every provider limited
~~~

## Keys and settings you provide (names only; values live in C:\hermes\home\.env, never in router.yaml)

| What | Name | When |
|---|---|---|
| GOAT API key | `COMMANDCODE_API_KEY` | needed now |
| OpenCode Go API key | `OPENCODE_GO_API_KEY` | later; until it exists the Go step is skipped |
| Go model (optional) | `OPENCODE_GO_MODEL` | default `deepseek-v4.1-flash` |

A provider without a key is skipped (fail closed). Keys are read from the process environment or from `.env`
(re-read when the file changes), so **adding the Go key later needs no restart**: the very next call after a GOAT
limit uses Go. Key values are never logged, never put in a ping, never written to a state file.

## What happens on every model call
1. The router acts only while Hermes's active model is OpenUncensored (`deepseek-v4.1-flash-1214-uncensored` on
   `api.openuncensored.com`). If you switch Hermes to another model, the router steps aside.
2. Providers are tried in `chain` order, skipping any that is disabled, has no key, is currently limited or is in an
   outage pause. The first provider that answers cleanly is used; its reply is returned to Hermes unchanged.
3. LIMIT (HTTP 429 / 402, "You've reached your 5-hour usage limit ... resets at ...", weekly limit, out of credits,
   Go's GoUsageLimitError): the provider is marked limited with the reset time (from the body, headers or message; capped
   at 24 h, then re-probed). The same call continues down the chain: GOAT -> Go (if keyed) -> OpenUncensored.
4. REFUSAL (content filter, refusal field, empty output, a short reply opening with "I can't..."): that call goes
   straight to OpenUncensored, even if Go has a key. The rest of that task (tool loop of the same turn) stays on
   OpenUncensored. A refusal never marks a provider limited.
5. ERROR / TIMEOUT / 401 / 403 / 404 / 5xx: that call goes straight to OpenUncensored and that provider is skipped for
   `error_cooldown_s` (120 s). The other provider is unaffected.
6. When a provider's reset time passes, exactly one call probes it; if it answers, it is back in the chain (LIMIT-OFF).
   GOAT is always tried before Go, so Go is only used while GOAT is limited.

Limit and outage state are kept per provider (`limit-state-<name>.json`), survive restarts, and are never sticky for
the turn. Pre-existing v1.2 safety behaviour is unchanged (probe tokens, limit-text filters that ignore quotes and
validation errors, atomic state files, billing gate, interrupt handling).

## OpenCode Go (the second step) and the Hermes user agent
OpenCode asks non-OpenCode clients to send their own user agent and a stable `x-opencode-session` header. The router
sends `User-Agent: hermes-agent/<version> (refusal-router/1.3)` and `x-opencode-session: <Hermes session id>`. It
does NOT pretend to be the OpenCode app. Endpoint: `https://opencode.ai/inference/go/openai/v1`, model
`deepseek-v4.1-flash`. Boss accepted the risk that OpenCode could still restrict the account.
**GOAT only today:** with no `OPENCODE_GO_API_KEY` a GOAT limit goes straight to OpenUncensored. To activate Go later,
add `OPENCODE_GO_API_KEY=...` to `C:\hermes\home\.env`; nothing else changes.

## Limit pings (to Retard)
On each LIMIT-ON and LIMIT-OFF of any provider the router starts `scripts/ping_retard.py --event router-limit --summary "<text>"`
in a background thread (20 s timeout, output discarded). It fires once per transition, never per call, never for a
re-arm of an already-limited provider, and a ping failure can never delay or break a model call. `notify: false` turns it off.

~~~
event   : router-limit
summary : GOAT 5h limit hit, resets 3:00 PM, now on OpenCode Go
          GOAT weekly limit hit, resets Sat 8:00 AM, now on OpenUncensored
          OpenCode Go 5h limit hit, resets 5:30 PM, now on OpenUncensored
          GOAT limit is over, back in use
~~~
The time is local (Pacific on this laptop). No keys, prompts or replies are ever in a summary.

## Plan usage for the cost-footer
Each billed reply adds (tokens x list price) / allowance x 70 credits to rolling 5-hour (cap 14) and weekly (cap 35)
windows in `usage-state-commandcode.json` (the window opens at the first request). A real limit response sets that
window to 100% until its reset time. Peak hours (01-04 and 06-10 UTC, Mon-Fri) are billed at 2x by GOAT, so the estimate counts those calls double. Every ~2 minutes (background thread, never blocks) the router also asks Command
Code's undocumented `GET /alpha/billing/credits`; if that answers, the real numbers are used (no "~"; checked live on 2026-12-14: it answers 200 with used/cap/resetAt for both windows); if it errors or its
shape changes, the local estimate stays and is marked "~". cost-footer v3.3.0 renders it on its model line, only while
`COMMANDCODE_API_KEY` is set:

```
🧠 GOAT deepseek-v4.1-flash · ctx 1.6% · GOAT 5h ~12% · wk ~4%
🧠 GOAT → OpenUncensored (refused) · ctx 1.7% · GOAT 5h ~13% · wk ~4%
🧠 OpenUncensored (GOAT limit) · ctx 1.8% · GOAT 5h 100% (resets 6:40 PM) · wk ~38%
```

The model name part comes from per-turn route notes the router writes to `route-notes.json` whenever a call did not stay on the first provider (refused, error, outage pause, limit); the footer shows and consumes the note. "~" = local estimate; no "~" = real numbers or a real limit response.

The footer text is stripped from every request sent to the model (cost-footer's llm_request middleware), so it is shown
only and costs no input tokens.

## Turning it on and off
* router.yaml ships with `enabled: true` (Hermes's default routing once loaded). Hot off-switch (no restart): set
  `enabled: false` in router.yaml; the next call passes straight through to OpenUncensored.
* To load it (one time, after the review and the live test): copy this folder to C:\hermes\home\plugins\refusal-router,
  put `COMMANDCODE_API_KEY` in C:\hermes\home\.env, re-add `refusal-router` under `plugins: enabled:` in config.yaml,
  and restart the gateway ONCE while Hermes is idle. The old v1.2 code is still held in memory by the running gateway until then.
* Nebius stays in router.yaml as a disabled optional provider (not in the chain).

## Files (C:\hermes\home\plugins\refusal-router\)
`__init__.py` (code), `plugin.yaml`, `router.yaml` (settings, live-reloaded), `test_router.py` (no Hermes needed),
`limit-state-<provider>.json`, `usage-state-<provider>.json`, `route-notes.json`, `refusal-router.log` (decisions only: no prompts, replies or keys).

## v1.8 (Dec 15 2026): OpenKodo first

- Chain: openkodo (DeepSeek V4.1 Flash 1214) -> opencode_go / commandcode (GOAT, split half and half per session) -> nebius (last resort).
- max_concurrent: 28 total on OpenKodo (Pro plan since Dec 16 2026: $37.50/5h, $75/week, $250/month; account cap 30 in flight shared by all 3 machines), split by `max_concurrent_by_host`: nuc 13 / scar 9 / acer 6 (was 5 per machine): one lock file per in-flight call in slots-openkodo/, shared by every Hermes process; stale after timeout_s + 60 s. Full = skip at once to the next provider (log SKIP-FULL).
- HTTP 429 concurrency_limit = OVERFLOW (next provider, no limit armed). HTTP 429 credit limits park OpenKodo until resets_5h_at / resets_7d_at from its usage endpoint (log CREDIT-LIMIT, then LIMIT-ON).
- The session_hash split now only swaps GOAT and OpenCode Go in their own positions, so OpenKodo stays first.
- cost-footer shows "OpenKodo · 5h X% · wk Y% · plan Z%" (usage-openkodo.json, polled at most every 120 s).
- Code changes load when a Hermes process starts; the long-running gateway keeps its old code until it restarts (router.yaml is re-read live).
