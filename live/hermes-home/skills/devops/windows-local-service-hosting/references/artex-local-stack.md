# ARTEX local stack (RuoJi6/ARTEX v0.3.39, Windows native)

Operational map for the ARTEX install on Boss's laptop. No credentials here.

## Layout
- `C:\hermes\artex-app` — `artex.exe`, `config.json` (DB creds + `skill_dir`), `skills/`, `data/`, `start-all.bat` (autostart: header proxy → pg → artex), `run-artex.ps1` (detached launcher), `llm-header-proxy.py` + `run-proxy.ps1` + `proxy.out.log`/`proxy.err.log` (LLM header proxy), `ADMIN-PASSWORD.txt`, `artex.out.log` / `artex.err.log`.
- `C:\hermes\pg16` — portable PostgreSQL 16.16, `data/`, port 5433, user/db `artex`.
- `C:\hermes\artex` — source clone of RuoJi6/ARTEX (reference for API/DB shape).
- Autostart: HKCU Run value `ARTEX` → `C:\hermes\artex-app\start-all.bat`.

## Ports / URLs
- Console + API: `http://127.0.0.1:8787` (LAN: `http://<laptop-ip>:8787`, bound `0.0.0.0:8787`; firewall rule `ARTEX console (LAN)` TCP 8787 LocalSubnet).
- Recording MITM proxy: `127.0.0.1:8788` (localhost only).
- External MCP endpoint: `POST http://127.0.0.1:8787/mcp`, header `Authorization: Bearer <artex_mcp_ token>`. 11 tools: list_tasks, get_task, get_task_graph, list_task_findings, list_companies, list_task_categories, list_llm_profiles, spawn_task, pause_task, resume_task, add_task_hint.
- Hermes side: MCP server `artex` in `C:\hermes\home\config.yaml`, token in `C:\hermes\home\.env` as `MCP_ARTEX_API_KEY`. New Slack sessions need `/new` to see `mcp__artex__*` tools.

## Which repo
RuoJi6/ARTEX is the fork that has the external MCP server (`/mcp`, settings key `mcp_server_enabled`). BaaRai/ARTEX does not have it. Start command: `artex.exe -addr 0.0.0.0:8787 -proxy 127.0.0.1:8788`.

## Auth API (v0.3.39)
- `GET /api/auth/status` → `{"initialized": bool}`.
- `POST /api/auth/init {"password": "..."}` → `{token}` (no setup token in this version; min 8 chars). Only when uninitialized.
- `POST /api/auth/login {"username":"ARTEX","password":"..."}` → `{token}` (JWT for `Authorization: Bearer`).
- `POST /api/auth/change-password {"old_password","new_password"}` with JWT.

## Enable MCP + issue a Hermes token without the UI
In Postgres `artex`:
```sql
INSERT INTO settings(key, value, updated_at) VALUES ('mcp_server_enabled','true',now())
  ON CONFLICT (key) DO UPDATE SET value='true', updated_at=now();
INSERT INTO api_tokens(name, token_hash, token_prefix, scopes, company_ids, max_active_tasks, max_tasks_per_hour)
VALUES ('Hermes', '<sha256 hex of token>', '<token first 15 chars>',
        '["read","task:create","task:control"]'::jsonb, '[]'::jsonb, 0, 0);
```
Token format: `artex_mcp_` + 64 hex chars (`secrets.token_hex(32)`); hash is SHA-256 hex; prefix is the first 15 chars. No-auth `/mcp` returns 401 once enabled. Verify with a `tools/list` JSON-RPC POST using the bearer token.

## LLM profile API
- `GET /api/llm/profiles` → `{profiles:[...]}`.
- `POST /api/llm/profiles` `{name, format:"openai", model, base_url, api_key, streaming:true, priority}` → `{id}`. Blank `api_key` on update keeps the stored key. To UPDATE, send the numeric `id` — GET returns ids as JSON strings, and a string id fails with `cannot unmarshal string into Go struct field .LLMProfile.id of type int64`.
- `POST /api/llm/profiles/active {"id": <id>}` makes it the default; engine hot-applies (`artex.err.log`: "LLM reapplied from active profile"). Re-POST it after profile edits so the running engine rebuilds providers.
- `POST /api/llm/test {provider:"openai", model, base_url, api_key, streaming:true}` → `{ok, latency_ms, reply}` — run this before saving.
- `session_header_key` (profile field, e.g. `x-opencode-session`): when set, every LLM request carries that header with the per-session id (chat `conv-<id>`, worker ids). Required for session-aware relays — OpenCode Go rejects requests without it with `400 MissingSessionID`.
- No LLM profile → log line "[engine] no LLM provider configured — engine idle until set via /api/llm or env"; spawn_task won't run.
- Saving a profile does NOT change the default: check `is_default`, then `POST /api/llm/profiles/active {"id": N}` to switch.

## Failover pool (LLM 轮询)
- Off by default. Enable with settings rows `llm_pool_enabled`='true' and `llm_pool_bind_fallback`='true' (bind_fallback lets pinned/bound agents fail over too), then re-POST the active profile to rebuild the chain. Log line when live: `[llmpool] LLM 轮询已启用，链路(N): ...`.
- Chain order: the active/default profile leads, then the rest by `priority` DESC, skipping `pool_exclude=true`. Equal priorities rotate (load sharing). Circuit breaker: hard failures (401/402/403/404) trip instantly; soft failures need repeated fails; cooling windows persist in Postgres and survive restarts.
- Rotation triggers: connection/HTTP errors, empty responses, quota-exhaustion markers. A polite in-content refusal ("I can't help with that") is a SUCCESS — the pool does not rotate on it. 'Fall through on refusal' is not a pool feature; if refusals are the concern, put an uncensored profile in the chain, not behind a refusal detector.
- `/api/llm/test {"profile_id": N}` probes the WRONG upstream unless the payload also carries provider/model/base_url/streaming (+ `session_header_key` for relay profiles): profile_id alone defaults the probe to api.openai.com, so EVERY profile reports a fake `401 invalid_api_key` that hides whether the stored key is real. It can also return `{ok:false, error:"context deadline exceeded"}` for a provider that actually works. When a test fails, curl chat/completions directly against the profile's real base_url (Bearer key, `max_tokens` ~64) before blaming the key or model.
- Deleting the ACTIVE profile returns 409 当前激活的 LLM 配置不能删除 — activate another profile first, delete, then re-activate the intended default.

## Boss's LLM chain for ARTEX (implemented) + header proxy
Failover order mirrors the smart router (active leads, then priority DESC; polite refusals never rotate — the uncensored profile sits in-chain as the refusal-free tier):
| Profile | base_url | model | key | priority |
|---|---|---|---|---|
| OpenCode Go DeepSeek (id 3, ACTIVE) | `http://127.0.0.1:8790/go/v1` | `deepseek-v4.1-flash` | `OPENCODE_GO_API_KEY` | 40 |
| GOAT (CommandCode) (id 4) | `http://127.0.0.1:8790/goat/v1` | `deepseek/deepseek-v4.1-flash` | `COMMANDCODE_API_KEY` | 30 |
| OpenUncensored (id 2) | `https://api.openuncensored.com/v1` | `deepseek-v4.1-flash-1214-uncensored` | `OU_API_KEY` | 20 |
| Nebius (id 1) | `https://api.tokenfactory.nebius.com/v1` | `deepseek-ai/DeepSeek-V4.1-Flash-1017` | `NEBIUS_API_KEY` | 10 |

Header proxy (`llm-header-proxy.py`, 127.0.0.1:8790): OpenCode Go and GOAT reject requests without a User-Agent (Cloudflare 403 code 1010) and ARTEX's Go client sends none — the proxy adds `hermes-agent/1.0 (artex-llm-proxy/1.0)` and forwards everything else; `x-opencode-session` comes from ARTEX itself via `session_header_key`. Routes: `/go/…` → `https://opencode.ai/inference/go/openai/v1`, `/goat/…` → `https://api.commandcode.ai/provider/v1`. Start via `run-proxy.ps1` (Start-Process hidden; logs to `proxy.out/err.log`); `start-all.bat` launches it before pg/artex. Restart = Stop-Process the PID on 8790, re-run — an old instance keeps serving stale code.

STILL OPEN: `llm_pool_enabled`='true' + `llm_pool_bind_fallback`='true' settings rows are NOT yet set — the profiles exist and all four pass `/api/llm/test`, but until the pool is enabled only the active profile serves. Enable both, re-POST the active profile, confirm the `[llmpool]` chain log line lists OpenCode → GOAT → OpenUncensored → Nebius.
- Uncensored is NOT required for ARTEX — aligned models just refuse payload/exploit text more often mid-run, and small abliterated models plan and tool-call worse. Keep the strongest model first; uncensored is the fallback, not the default.

## Gotchas
- `/api/llm/test` can return `{ok:false, error:"context deadline exceeded"}` for a provider that actually works. Before blaming the key or model, probe the endpoint directly with a chat/completions POST (Bearer key, `max_tokens` ~64, no stream) — a ~5 s `"OK"` reply means the profile is fine.
- Logged `[sandbox] mode=local` on Windows (no container isolation, no root needed).
- Default bind is `0.0.0.0`; pass `-addr 127.0.0.1:8787` when LAN exposure is not wanted.
- Frontend is Chinese-language; API/field names are English.
- RESTART: stop PID on 8787 via PowerShell, re-run `run-artex.ps1`. If `llm-header-proxy.py` changed, also stop the PID on 8790 and re-run `run-proxy.ps1` — the old proxy keeps serving stale code.
