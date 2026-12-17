# Troubleshooting

### Voice not working
1. Check `stt.enabled: true` in config.yaml
2. Verify provider: `python -c "import pm; pm.sync_venv(['stt-whisper'], explicit=True)"` or set API key
3. In gateway: `/restart`. In CLI: exit and relaunch.

### Tool not available
1. `hermes tools` — check if toolset is enabled for your platform
2. Some tools need env vars (check `.env`)
3. `/reset` after enabling tools

### Model/provider issues
1. `hermes doctor` — check config and dependencies
2. `hermes auth` — re-authenticate OAuth providers (or `hermes auth add <provider>`)
3. Check `.env` has the right API key
4. **GitHub Copilot** (`copilot` / `copilot-acp`) lives in the `github-copilot` labs plugin (`hermes plugins install github-copilot`); sign in with `hermes auth add copilot` — `gh` CLI logins are not read.

### Changes not taking effect
- **Tools/skills:** `/reset` starts a new session with updated toolset
- **Config changes:** In gateway: `/restart`. In CLI: exit and relaunch.
- **Code changes:** Restart the CLI or gateway process

### web_extract shows a stale page (result caching)
`web_search`/`web_extract` cache results for 20 minutes (PR #94618) — a
repeat fetch of the same URL within the TTL is served from cache, which
can look like "my website changes aren't showing up."

Automatic carveouts (always fetched live, never cached):
- localhost / 127.0.0.1 / `*.local` / `*.localhost` / single-label LAN
  hostnames / private + link-local IP ranges (dev servers, hot-reload
  builds, chat-GUI artifact previews)
- URLs matched by `security.website_blocklist`
- failed responses and keyless-rescue-served responses

Developing a site tested over the PUBLIC internet (Vercel/Netlify
preview, ngrok/cloudflared tunnel, staging domain)? Public DNS isn't
auto-carved-out — list the host in config.yaml:

```yaml
web:
  cache_exempt_hosts:      # always fetched live; effective immediately
    - mysite.vercel.app
    - "*.ngrok-free.app"
    - mysite.dev           # suffix match: also covers preview.mysite.dev
```

Blunt instruments: `web.cache_ttl_minutes: 1` (min) or
`web.cache_enabled: false` disables both caches entirely.

### Skills not showing
1. `hermes skills list` — verify installed
2. `hermes skills config` — check platform enablement
3. Load explicitly: `hermes -s name` (or the skill's own `/<name>` slash command)

### Gateway issues
Check logs first: `read_file` the last page of `~/.hermes/logs/gateway.log` (offset from `total_lines`), or `search_files` it for `[Ff]ailed to send|[Ee]rror` (matches come back oldest first, 50 at a time: for the newest, repeat with `offset` 50, 100, … until a call returns fewer than 50).

Common gateway problems:
- **"Several gateways running" on Windows / 2–3 `python.exe … gateway run` entries**: that is normally ONE gateway. `hermes gateway run` starts a launcher, which spawns a child, which re-execs the real interpreter, so two or three PIDs share the process. Identify the live gateway from `gateway.lock` (`{"pid": …}`) and the `ParentProcessId` chain (`Get-CimInstance Win32_Process | Select ProcessId,ParentProcessId`): every extra PID whose parent is another PID in the chain is part of the same gateway. Kill nothing until a PID has no parent in the chain AND the lock disagrees with which one owns the Slack socket.
- **Gateway dies on SSH logout**: Enable linger: `sudo loginctl enable-linger $USER`
- **Gateway dies on WSL2 close**: WSL2 requires `systemd=true` in `/etc/wsl.conf` for systemd services to work. Without it, gateway falls back to `nohup` (dies when session closes).
- **Gateway crash loop**: Reset the failed state: `systemctl --user reset-failed hermes-gateway`

### Gateway HTTP API probes (ticket auth)
The gateway API server (default `http://127.0.0.1:9120`) rejects unauthenticated requests with `{"error":"unauthenticated","reason":"no_cookie"}`. Mint a short-lived one-use ticket over JSON line protocol and send it in the `x-hermes-gateway-ticket` header:

```bash
printf '{"id":1,"purpose":"native-http"}\n' | hermes gateway tickets --serve
# line 1 = hello (endpoint, capabilities, instance_id); line 2 = {"ok":true,"ticket":"..."}
curl -s -H "x-hermes-gateway-ticket: <ticket>" http://127.0.0.1:9120/api/sessions?limit=2
```

`GET /api/sessions` returns the session list with a fresh ticket. There is no REST chat endpoint (`POST /api/sessions` and `POST /api/sessions/<id>/chat` return 405 Method Not Allowed); session RPC methods (`session.create`, `session.submit`, `session.resume`) live in the gateway/tui contract and WebSocket surface (`/api/ws`, socket ticket at `/api/webapp/socket-ticket`), while the simplest end-to-end reply test is still `hermes chat -q "..."` (canonical `platform=local` gateway session — see `references/cost-footer.md`).

### Platform-specific issues
- **Discord bot silent**: Must enable **Message Content Intent** in Bot → Privileged Gateway Intents.
- **Slack bot only works in DMs**: Must subscribe to `message.channels` event. Without it, the bot ignores public channels.
- **Posts from another bot are silently dropped**: the startup `allow_bots=mentions` line is informational, not an error — it only admits mentions. Bot-to-bot delivery also needs the other bot's Slack user id in `SLACK_ALLOWED_USERS` (or `GATEWAY_ALLOW_ALL_USERS=true`) and `message.channels` / `message.groups` / `message.im` subscribed on the LIVE app. Check the live app without touching it: `hermes slack manifest --agent-view --write`, then grep the generated `slack-manifest.json` for each event name and `channels:history` / `im:history`. Prove receipt from `logs/gateway.log`: an accepted post appears as `inbound message: … reply_to_id=<thread ts>`; an `ignored bot` line means the gate, not the socket, refused it.
- **Windows-specific issues** (`Alt+Enter` newline, WinError 10106, UTF-8 BOM config, line endings): see `references/windows-quirks.md`.

### Auxiliary models not working
If `auxiliary` tasks (vision, compression, session_search) fail silently, the `auto` provider can't find a backend. Either set `OPENROUTER_API_KEY` or `GOOGLE_API_KEY`, or explicitly configure each auxiliary task's provider:
```bash
hermes config set auxiliary.vision.provider <your_provider>
hermes config set auxiliary.vision.model <model_name>
```

### "Reset permissions" / auto-approving everything
See `references/security-privacy.md` — wipe the "Always allow" stores, don't touch yolo mode.

