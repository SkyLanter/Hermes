# Exposing multiple machines as agents in the Hermes app

Use when the mobile/desktop app should show Hermes instances from several machines (for example NUC, Scar, Acer) as separate agents. Hermes multiplexes local profiles on one gateway (`gateway.multiplex_profiles` + `profiles_to_serve`); it does not turn another machine's profiles into local agents. The working pattern is one gateway webapp per machine, each exposed on the tailnet, and the user adds each server in the app and picks that server's default agent.

## Procedure

1. **Copy the already-working URL scheme.** Inspect the connected machine's `webapp:` block (`enabled`, `host`, `public_url`) and how its port is reachable. Where the working setup uses `public_url: http://<tailscale-ip>:8447`, it is the Windows portproxy forwarding 8447 to the gateway listener on 9120:
   ```powershell
   netsh interface portproxy add v4tov4 listenport=8447 listenaddress=0.0.0.0 connectport=9120 connectaddress=<tailscale-ip>
   netsh interface portproxy show all
   ```
   Mirror that scheme instead of introducing Tailscale Serve HTTPS mid-setup; the app's existing server is the known-good reference.
2. **Give each served profile a readable name without changing routing ids.**
   - Default profile: `hermes profile rename default NUC` (or `Scar` / `Acer`). The CLI writes `display_name` into root `profile.yaml`; the canonical id stays `default`. The app can also show a Bot Mode title from `ui_meta.hermes-bots.title` in WS `profiles.list` (for example NUC -> "Retarded Hermes"); `display_name` is the fallback.
   - **One agent per machine:** leave only the default profile served. A named profile such as `hard` must stay usable by `--profile hard` and the device-router's hard jobs, but it can be hidden from the app: stop its gateway lane (`hermes -p hard gateway stop`, which writes `profiles/hard/gateway.parked`), then on Windows rename the directory **case-only** `profiles\hard` -> `profiles\HARD`. `hermes -p hard ...` still resolves it case-insensitively and `profiles\hard\state.db` still opens, while `list_profiles` / `profiles.list` filters out the uppercase entry, so the app shows only that machine's default profile. Never delete the profile or rename it to a different name; this trick relies on a case-insensitive filesystem and does not work on case-sensitive hosts.
   - If a running gateway still holds `profiles\hard\state.db` after parking, restart that machine's gateway (not the NUC main gateway) and retry the rename.
   - Verify with WS `profiles.list`: one profile per machine with the expected `display_name` / `ui_meta.hermes-bots.title`, and `hermes -p hard config get model.default` still returns the hard profile's model.
3. **Enable the laptop gateway webapp.** Back up `config.yaml`, then set (prefer `hermes config set`, verify with `hermes config get`; if editing the block directly, replace only that line and re-parse the YAML before continuing):
   ```yaml
   gateway:
     multiplex_profiles: true
   webapp:
     enabled: true
     host: <tailscale-ip>
     public_url: http://<tailscale-ip>:8447
   ```
   Make the machine's `dashboard.basic_auth` block identical to the already-connected machine's so the existing admin username/password works there too. Copy the block without printing or echoing its `password_hash`/`secret`.
4. **Install gateway auto-start and start it.** On Windows over SSH, set the domain first or `schtasks` fails with `No mapping between account names and security IDs` because SSH sessions report `USERDOMAIN=WORKGROUP`:
   ```powershell
   $env:USERDOMAIN = $env:COMPUTERNAME
   & "<hermes.exe>" gateway install --force --start-on-login --start-now
   ```
   Confirm the scheduled task (`Hermes_Gateway_<hash>`) is `Ready`. If the gateway is already running after a config edit, `hermes gateway restart` is enough (do not reboot machines).
5. **Wait for readiness, then test.** `/api/health` returns `{"ok":true,...}` once profile/MCP discovery finishes; during boot it can answer `{"error":"gateway_not_ready","state":"starting"}` for roughly 30-60 s. Poll health before judging the webapp or profiles broken.
6. **Tell the user what to do in the app:** keep the existing server, add the other machines via the self-hosted server / connect flow using the addresses, sign in with the same dashboard admin login, and select the default agent from each. Example addresses are `http://<nuc-tailscale-ip>:8447`, `http://<scar-tailscale-ip>:8447`, `http://<acer-tailscale-ip>:8447`.

## Verifying the app API

`GET /api/profiles` is protected. With a running gateway, mint a native HTTP ticket and send it as `x-hermes-gateway-ticket` with a fresh ticket for **every** HTTP request:

```python
import subprocess, json, urllib.request

def mint(exe):
    p = subprocess.run([exe, "gateway", "tickets", "--serve"],
        input=json.dumps({"id": 1, "purpose": "native-http"}) + "\n",
        capture_output=True, text=True, timeout=30)
    return json.loads([l for l in p.stdout.splitlines() if l.strip()][-1])["ticket"]

r = urllib.request.Request("http://127.0.0.1:9120/api/profiles",
    headers={"x-hermes-gateway-ticket": mint(exe)})
print(urllib.request.urlopen(r, timeout=15).read().decode())
```

**The ticket is single-use.** Calling `/api/health` and then `/api/profiles` with the same ticket makes the second call return `401 {"detail":"Unauthorized"}` and falsely suggests broken auth; `/api/health` is public, so hit it without a ticket or mint again. The reusable probe is `scripts/hermes_profiles_api.py <hermes.exe>`.

For a true app-path check, run `scripts/gateway_agent_probe.py` on each machine: it mints a gateway ticket, calls WS `profiles.list` (roster and title), creates a fresh session with `session.create` (`source: gui`; `source: ios` and `cols` are rejected), submits with `prompt.submit` including a UUID `submission_id` (without it the gateway returns `4001 invalid_params`), waits for `message.complete`, and prints profile rows plus the reply/footer. Run it locally on that machine or pipe it over SSH: `ssh host 'python -' < scripts/gateway_agent_probe.py`.

You can also check a simple reply through the gateway path (same path app replies use):

```bash
# local machine
hermes chat -q "Reply with exactly: hi"
# remote Windows via SSH (PowerShell call operator preserves the quoted prompt)
ssh skyla@scar '& "C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\hermes.exe" chat -q "Reply with exactly: hi"'
```

A healthy reply shows the cost footer with `OpenKodo` (the router's first provider) and `gateway.log` records `platform=local` inbound and response lines on that machine. On a machine whose first gateway reply has just created `usage-openkodo.json`, that first footer may show only the provider line; a second short turn carries the 5h/Week/Month lines — send the second turn before calling the footer incomplete.

The WS ticket subprotocol is `hermes-gateway-ticket.<ticket>` (plus `hermes-gateway-v1`); the ticket request body is `{"id":1,"purpose":"interactive"}` with no `profile` key. The `hermes.exe` path varies by install: `C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\hermes.exe` on NUC/Scar, `C:\hermes\payload\venv\Scripts\hermes.exe` on some rebuilt machines, or under `C:\hermes\home\installs\<id>\environments\<env>\venv\Scripts\hermes.exe`; find it with `Get-ChildItem -Path C:\hermes -Recurse -Filter hermes.exe`.

## Pitfalls

- **Do not verify by `hermes chat --oneshot` / in-process chat.** Route through the gateway (`hermes chat -q` without oneshot) so the check exercises the same path as the app and logs `platform=local`.
- **PowerShell is the default SSH shell on these Windows boxes.** Use `& "C:\path\hermes.exe" args` for quoted arguments; passing through `cmd /c "..."` tends to split quoted prompts into separate argv tokens (`unrecognized arguments`). Use `cmd /c` only for simple `dir`/`type`/`findstr`/`netsh` file and portproxy commands, or absolute PowerShell cmdlets for hashes (`Select-Object Hash,Path | Format-List` avoids `$_` expanding in the outer shell).
- **Never print or paste secrets** — dashboard `basic_auth.secret` / `password_hash`, tickets, and `auth.json` tokens stay out of chat. Copy the auth block file-to-file when matching the admin login.
- **After changing infra for an agent setup, prove the router and dispatcher were not touched.** Compute SHA256 of `plugins/refusal-router/router.yaml` and `plugins/refusal-router/__init__.py` on every machine and confirm identical; confirm dispatcher RAM gates unchanged (NUC 80, Scar 85, Acer 85) and show one real reply per agent whose footer names `OpenKodo`. If a router change is actually needed, ask before editing.
- **Restarting a laptop gateway from inside the NUC gateway is blocked.** The local terminal guard refuses any command resolving to `hermes gateway restart` / `stop` while running inside the NUC gateway, even `--help`. Do not try to bypass the local guard; when a laptop gateway must be restarted (for example to release a parked profile's `state.db` lock before a case-only rename), run a detached script from a separate SSH session on that laptop, then verify the new pid, `/api/status` 200, and the served profile list. Never restart the NUC main gateway for a profile-change task unless explicitly allowed.
- **A machine mid-Windows-upgrade can be offline for many minutes.** Poll Tailscale status/SSH until it is back before applying its changes; install its auto-start task after it returns so it survives the reboot.
