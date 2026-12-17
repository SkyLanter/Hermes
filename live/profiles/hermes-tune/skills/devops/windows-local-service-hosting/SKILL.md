---
name: windows-local-service-hosting
description: "Run self-hosted services on Windows without Docker."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [windows, postgres, localhost, lan, firewall, autostart, self-hosted]
---

# Hosting a local service on Windows (no Docker, no admin)

## When to Use

Boss asks to download/install a self-hosted server on this Windows laptop — a web console + database, an API daemon, an internal tool to wire into Hermes via MCP — and Docker is not installed (or is overkill). Covers: portable database, detached process start, login autostart, localhost-vs-LAN binding, firewall rule, desktop shortcut. Concrete worked example (ARTEX + PostgreSQL): `references/artex-local-stack.md`; PostgreSQL recipe: `references/portable-postgres.md`.

## Procedure

1. **Probe the host first.** One call: `docker --version`, `docker compose version`, `wsl --status`, `command -v psql winget go`, `net session` (admin or not), `df -h /c`. Do not assume Docker Desktop exists; installing it needs WSL2 + admin + usually a reboot, so prefer a native release + portable database when the app ships a Windows binary.
2. **Check which fork/edition is the real one before cloning.** For apps with multiple competing repos, rank by fit for the task (e.g. the fork that exposes an MCP/API server) and recency, then verify by grepping the clone for the feature. Keep only one source tree.
3. **Install portable binaries, not installers.** App: official release zip (check `SHA256SUMS`). Database: EDB PostgreSQL binaries zip (see `references/portable-postgres.md`). Both extract into user-writable dirs under `C:\hermes\` with no UAC.
4. **Start long-running servers DETACHED.** Never start a database/server from a foreground `terminal` call that waits: when the call hits its timeout Hermes kills the process tree, and the server dies later (PostgreSQL logged `exception 0xC0000142` at its next checkpoint). Write a tiny `.ps1` and launch it:
   ```powershell
   Start-Process -FilePath 'C:\hermes\app\app.exe' -ArgumentList @('-addr','127.0.0.1:8787') `
     -WorkingDirectory 'C:\hermes\app' `
     -RedirectStandardOutput 'C:\hermes\app\app.out.log' `
     -RedirectStandardError  'C:\hermes\app\app.err.log' -WindowStyle Hidden
   ```
   `powershell -NoProfile -ExecutionPolicy Bypass -File '<path>.ps1'`, then `sleep 4` and hit the health endpoint. Same pattern for `pg_ctl`.
5. **Write `.bat`/`.ps1` files with Python raw strings from a quoted heredoc** (`python - <<'PY'` + `r'''...'''`). Bash `printf` and non-raw Python turn `\a`, `\t`, `\n` inside Windows paths into control characters — `C:\hermes\artex-app` became `C:\hermes<BEL>rtex-app` and PowerShell reported DirectoryNotFoundException. Verify with `cat` after writing.
6. **Autostart at logon without admin**: `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` value pointing at `start-all.bat`, set via `winreg` (not `reg add` from MSYS). The bat calls the DB start script then `start "" /min "<app>.exe" <flags>`.
7. **Bind localhost by default — and check.** Many apps default to `0.0.0.0`. After start run `netstat -ano | grep LISTENING | grep -E ':<port>'`; if it shows `0.0.0.0` or `[::]`, find the bind flag (e.g. `-addr 127.0.0.1:8787`) and put it in both the launcher and the autostart bat. Keep internal helpers (MITM/recording proxies) on 127.0.0.1 even when exposing the console.
8. **Expose to the LAN only on request**:
   - Rebind to `0.0.0.0:<port>`, restart, test `curl http://<lan-ip>:<port>/api/health`.
   - Get the LAN IP with `ipconfig | grep IPv4` (127.0.0.1 is loopback — only this laptop).
   - Firewall: write `add-fw-rule.ps1` (`New-NetFirewallRule -DisplayName "<App> console (LAN)" -Direction Inbound -Protocol TCP -LocalPort <port> -Action Allow -Profile Any -RemoteAddress LocalSubnet`) and elevate from bash: `powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File','<ps1>' -WindowStyle Hidden -Wait"`. This host's Wi-Fi profile is **Public**, so a Private-only rule does nothing; `-Profile Any -RemoteAddress LocalSubnet` works without changing the network category. Verify with `netsh advfirewall firewall show rule name="<name>"`.
9. **Desktop shortcut** ("open it on my laptop"): write `<App>.url` with `[InternetShortcut]` + `URL=http://127.0.0.1:<port>` to `C:\Users\<user>\Desktop` and `...\OneDrive\Desktop` if it exists.
10. **Stop/restart**: PID from `netstat -ano | grep LISTENING | grep :<port> | awk '{print $NF}'`, then `powershell -NoProfile -Command "Stop-Process -Id <pid> -Force"`. MSYS mangles `taskkill //F //PID` and `reg query //v` ("Invalid syntax") — use PowerShell or Python instead.

## Pitfalls

- A server started in a foreground terminal call is not persistent: pg_ctl said "server started" and the next call timed out, taking Postgres down with 0xC0000142. Detach first, then stop the old PID before relaunching so two processes don't share a port.
- `Start-Process` to a `.bat` file silently does nothing useful; run `.ps1` with `-File` or `.exe` directly.
- Never write the app's generated admin password into the vault; keep it in a file next to the app (e.g. `ADMIN-PASSWORD.txt`) and tell Boss the path. Prefer API calls over browser forms for admin setup so no password is typed into a page.
- Verify each state change with a real probe (`/api/health`, `netstat`, `curl` via the LAN IP) before reporting success.
- Apply multi-step config changes (profiles, settings, activations) in small verifiable increments, never one long script: when Boss interjects mid-run ('wait'), stop immediately and report exactly what is applied and what is half-done, so the next pass can resume instead of re-guessing state.
- When an upstream API 403s the app's HTTP client (Cloudflare error code 1010 = missing User-Agent), front the upstream with a tiny local reverse proxy that adds the header — do not try to reconfigure the app's client. Three traps: set `allow_reuse_address = False` on the Windows server class (the default lets a stale second instance silently share the port and serve old code), emit real chunked framing when you set `Transfer-Encoding: chunked` (copying raw response bytes makes the client die parsing the body), and strip the version path segment (`v1`) the client's base_url already contributed or the upstream sees `/v1/v1`.
- After patch-tool edits to a class-based Python service script, re-read the file before restarting: a partial match can absorb neighboring methods into the wrong class — prefer a full rewrite when the edit moves structure.
