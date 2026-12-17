---
name: windows-cli-tool-install
description: "Install, PATH-wire, authenticate Windows CLIs."
version: 1.1.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [windows, git-bash, pip, winget, path, tooling]
---

# Installing CLI tooling on this Windows host

## When to Use

A task says "check if tool X is installed, install it if not, verify it works" — yt-dlp, ffmpeg, jq, gh,
an image/audio converter, a Python package's console script. Covers the loop: probe → install → make the
bare command name resolvable → verify with real output. Also load it for "finish/redo the OAuth login for
`vercel` / `wrangler` / `gh`" — the interactive-login section below is the part that has to survive a turn
ending mid-approval.

## Procedure

1. **Probe before installing.** `which tool; tool --version` for everything you were asked about, in one
   call. Also probe the near-misses (`ffprobe` when asked for `ffmpeg`) so the report is complete.
2. **Install to a PATH-visible location, not just "installed".** A package that installs but whose entry
   point is not on PATH still fails the task:
   - Python console scripts: `python -m pip install --user <pkg>`. There is **no `-y` flag** on pip —
     `pip install -y x` fails with `no such option: -y`; pip never prompts, so drop the flag.
   - Native/GUI tools: `winget install --id <Id> -e --accept-package-agreements --accept-source-agreements`.
     A `--silent` flag is harmless and keeps MSI installers from blocking. Check elevation first
     (`powershell -NoProfile -Command "([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)"`):
     for an installer whose manifest requires admin, winget's UAC prompt auto-cancels in a non-elevated session
     (`0x800704c7 : The operation was canceled by the user`) — do not retry it in a loop. Fall back to a per-user
     install: grab the official portable zip from the project's GitHub release, `Expand-Archive` it under
     `%LOCALAPPDATA%\Programs\<app>\`, and create a Start Menu `.lnk` via `New-Object -ComObject WScript.Shell`
     (`CreateShortcut` → `TargetPath` / `WorkingDirectory` / `Save`). Verify by launching the exe, checking the
     process appears, then stopping only that copy.
   - Store (AppX) packages and codec extensions: `winget install --id <StoreId> --source msstore --force
     --accept-package-agreements --accept-source-agreements`. The `--id` is the Store product ID (`9WZDNCRFJBBG`
     for Windows Camera), NOT the AppX package name — `winget show Microsoft.WindowsCamera` fails, resolve it with
     `winget search --source msstore --query '<app name>'`. msstore installs per-user and works without elevation
     (verify with `Get-AppxPackage -Name <pkg>` and `Get-StartApps`). `--force` re-installs over a
     present-but-broken package, which re-registers it — check `Get-AppxPackage -Name <pkg>` before assuming the
     package is missing. Desktop-app repair (default apps, file associations, Explorer thumbnails) is a
     different class: load `windows-file-associations`.
   - **Download installers into a native scratch path, not MSYS `/tmp`.** `curl -o file.exe` under `/tmp` then
     `./file.exe` gives `Permission denied` (MSYS path translation/noexec); write to
     `C:/hermes/home/cache/scratch/` and run through PowerShell `Start-Process` with `-ArgumentList`, and delete
     the archive/setup after extraction.
   - Node CLIs: `npm i -g <pkg>`. The npm prefix on this host is the bundled node dir
     (`C:\hermes\home\tools\node-<ver>-win32-x64` — confirm with `npm config get prefix`), which is already
     on PATH, so the generated `vercel` shell shim resolves with no copy step. Still `hash -r` before `which`.
3. **Wire the name into PATH yourself.** `pip --user` puts console scripts in
   `C:\Users\<user>\AppData\Roaming\Python\Python<ver>\Scripts`, which is **not** on PATH.
   `C:\Users\<user>\.local\bin` **is** on PATH and is searched early — copy the generated `*.exe` shim there:
   `mkdir -p "$HOME/.local/bin" && cp "$HOME/AppData/Roaming/Python/Python<ver>/Scripts/<tool>.exe" "$HOME/.local/bin/"`
   then `hash -r`.
   - Do **not** substitute a `<tool>.cmd` or `.bat` wrapper: git-bash resolves exact names plus native `.exe`,
     so a `.cmd`-only file reports `command not found` in `terminal` even though cmd/PowerShell would run it.
   - `python -m <module>` is the always-works fallback when a shim is not wanted.
   - A copied `.exe` goes stale on the next `pip install -U`; when you upgrade, re-copy, or prefer the
     `python -m` form in scripts you write.
4. **Verify each tool with its own call and no pipe.** `tool --version` unpiped. Piping a version check
   through a line-limiting command returns the *pipe's* exit code, so a failing command reads as success and
   the output comes back truncated; run it bare and read the whole line, or redirect to a temp file in the
   scratch dir and read that.
5. **Report versions, plus coupling caveats.** State the exact version strings returned. If a tool was
   already present under the Hermes app install path (`C:\Program Files\WindowsApps\NousResearchInc.HermesAgent_*\...\tools\`),
   say so: it is bundled and disappears on a Store update / uninstall, so pin a standalone copy if the
   project needs it long-term.

## Interactive logins (OAuth / device code)

Install is only half the job when the tool needs an account. `vercel login` (device code) and
`npx wrangler login` (local OAuth callback on `localhost:8976`) are driven the same way:

1. Launch in the background with a pty: `terminal(background=true, pty=true, timeout=...)` running
   `tool login`. Wrangler's callback listener and other `isTTY`-gated CLIs need it. **Vercel is the
   exception**: `vercel login` prints its device banner and polls fine on a plain pipe, so a detached
   subshell is better than a pty there — `(node <nodedir>/node_modules/vercel/dist/vc.js login > log 2>&1 < /dev/null &)`
   survives the turn with no PowerShell window and no `process_manage` polling: `sleep` ~12s, then read
   the log for `https://vercel.com/oauth/device?user_code=XXXX-XXXX`. Call the real `vc.js` entry
   (what `vercel.cmd` wraps) rather than the bash shim; it spawns the native
   `@vercel/vc-native-<os>-<arch>/bin/vercel.exe`, and `ps -W | grep -i vc-native` is the proof it is
   still polling.
2. Poll with `process_manage(action='poll')` until the banner/URL appears. Vercel prints
   `Visit https://vercel.com/oauth/device?user_code=XXXX-XXXX`; wrangler prints the full auth URL and
   opens the default browser tab itself on this machine.
3. Hand Boss the URL and code verbatim and leave the process running — it completes on its own when he
   approves. Never type a code, password, or 2FA value, and never ask for one in chat.
4. After approval, verify from a **new** call with `tool whoami` (`vercel whoami`, `npx wrangler whoami`) and
   report the account/team identifiers.

Pitfalls: device codes expire in roughly 15 minutes, so report the URL in the same turn you capture it; one
process per login (each holds a listener or a code) — never multiplex two logins through one pty; and a
login sitting at a URL prompt is *waiting on the human*, not hung — do not kill it or "retry" it.

### When the approval happens after the turn ends

A pty started with `terminal(background=true)` is tied to this session and is gone once the turn/session
ends — for wrangler that kills the `localhost:8976` listener before Boss can click Allow. When Retard or
Boss explicitly wants the login to stay alive past the turn, launch a **detached** PowerShell window
instead (`Start-Process` detaches it; `-NoExit` keeps the window open after the CLI finishes so any error
stays readable):

1. Write a small script to the scratch dir, then launch it by path — quoting a nested
   `-ArgumentList '-NoExit','-Command','npx ...'` one-liner through bash mangles itself. Bash also expands
   `$_`, `$?` and `$(...)` inside a double-quoted `powershell -Command "..."` before PowerShell ever sees
   them (`"$_.DisplayName"` arrives as `"/c/Users/<user>.DisplayName"` and every property access throws), so
   any PowerShell that uses pipeline variables or `$()` goes in a `.ps1` run with `-File`, never inline:
   ```powershell
   $log = 'C:\hermes\home\cache\scratch\<tool>-login.log'
   Set-Location '<project dir>'
   "START $(Get-Date -Format o)" | Out-File -FilePath $log -Encoding utf8
   & 'C:\hermes\home\tools\node-<ver>-win32-x64\npx.cmd' -y wrangler@latest login *>&1 |
     Tee-Object -FilePath $log -Append
   "EXITCODE $LASTEXITCODE" | Out-File -FilePath $log -Append -Encoding utf8
   ```
   Launch: `powershell -NoProfile -Command "Start-Process -FilePath powershell -ArgumentList '-NoExit','-ExecutionPolicy','Bypass','-File','C:\hermes\home\cache\scratch\<tool>-login.ps1'"`
2. **Call the real `npx.cmd`, never `npx`.** `C:\hermes\home\bin\npx` and `npm` are bash shims with a
   shebang; a plain PowerShell window cannot execute them, so the window sits there doing nothing and no
   listener ever appears. The native shims ship in the bundled node dir (`npx.cmd`, `npm.cmd`); also use
   `-y` so a missing package cannot wedge on the "Ok to proceed?" prompt in an unattended window.
3. Verify from a separate call that the process really detached and the listener exists — do not trust the
   launch exit code:
   `netstat -ano | grep ':8976.*LISTENING'` plus `Get-CimInstance Win32_Process -Filter "Name='node.exe'"`
   to confirm the node child under the wrangler powershell. A window with no node child means the launch
   failed silently.
4. Pull the auth URL out of the log rather than asking for it: `Tee-Object` writes **UTF-16LE**, so decode
   with `open(path,'rb').read().decode('utf-16-le', errors='ignore')` and regex for
   `https://dash\.cloudflare\.com/oauth2/auth\S+`. The PKCE challenge/state are already in that URL, so it
   is safe to paste to Boss — it is the same link the CLI would show.
5. Fire the wake webhook right after the listener is confirmed, and say in the reply whether the *other*
   pending login verified (`vercel whoami` printing `Logged out`, and no `~/.vercel/auth.json`, means the
   login never completed — report it as failed instead of assuming the earlier attempt took).

## Pitfalls

- "Installed" ≠ "on PATH". Always finish with the bare command name resolving in a fresh call.
- Hermes bundles `ffmpeg`, `ffprobe`, `gh`, `ripgrep`, `node`, `pnpm`. `which` finds them and they are on PATH;
  do not install a second copy at the same name unless the user wants independence from the app dir.
- Python on this host is 3.14 at `C:\Users\<user>\AppData\Local\Programs\Python\Python314`; `--user` site is
  versioned (`Roaming\Python\Python314`), so re-check the path after a Python upgrade.
- Install is a state change: it needs Boss's approval for that exact command, and the report must show the
  command that was run, not just the outcome.
