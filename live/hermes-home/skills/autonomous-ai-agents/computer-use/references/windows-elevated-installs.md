# Windows endpoint admin: elevated commands, software install/uninstall

Recipe for work that needs admin rights on a machine the user is sitting at, and
for removing a vendor product from it. Verified end to end on this host.

## 1. One elevated script that does the work AND the verification

A non-elevated PowerShell cannot read admin-only state, so a separate "verify"
step run at Medium answers "N/A: Must be an administrator to view exclusions" —
indistinguishable from "the setting is absent". Put both halves in one script.

```powershell
# C:\hermes\home\cache\scratch\<job>.ps1
$ErrorActionPreference = 'Continue'
$log = 'C:\hermes\home\cache\scratch\<job>.log'
"=== $(Get-Date -Format o) ===" | Out-File -FilePath $log -Encoding utf8
try { Add-MpPreference -ExclusionPath 'C:\hermes' -ErrorAction Stop; "ADD: ok" | Out-File $log -Append -Encoding utf8 }
catch { "ADD: FAILED $($_.Exception.Message)" | Out-File $log -Append -Encoding utf8 }
$p = (Get-MpPreference).ExclusionPath          # read back in the SAME elevated process
if ($p) { $p | Out-File $log -Append -Encoding utf8 } else { '(none)' | Out-File $log -Append -Encoding utf8 }
"DONE" | Out-File $log -Append -Encoding utf8
```

Launch it (this raises the UAC prompt; the call blocks until it is answered):

```
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"C:\hermes\home\cache\scratch\<job>.ps1\"'"
```

Then poll for the log file in a loop (`for i in $(seq 1 12); do [ -f <job>.log ] && break; sleep 10; done`).
A log that appears with `DONE` is the proof; the launch exit code proves nothing.

Rules:

- **Never send PowerShell through bash `-Command` when it contains `$_`** (or
  any `$`-variable bash knows): bash expands `$_.DisplayName` before PowerShell
  sees it and the script dies with `'/c/Users/...DisplayName' is not recognized`.
  Write the block to a `.ps1` with `write_file` and run `powershell -NoProfile
  -ExecutionPolicy Bypass -File <native path>` — every probe this recipe needs is
  a file anyway, and the log it leaves behind is the verification.
- Run the launch with `terminal(background=true)` when there is any chance the
  prompt sits unanswered — a foreground call hangs until timeout and takes the
  rest of the command with it.
- `The operation was canceled by the user` in the Start-Process error = the
  prompt was declined or timed out. Report it; do not re-raise the prompt more
  than once per task.
- The UAC prompt itself is never clicked by the agent. It lives on the secure
  desktop, so it appears in neither `list_windows` nor a capture — "nothing on
  screen" while a `-Verb RunAs` call is pending means a prompt is waiting, not
  that the launch failed. Check the installer's own process instead.
- Attach a lock-out guard to anything that changes AV/firewall state: state the
  exact command in the reply, and say what protection the machine is left with
  afterwards.

## 2. Enumerate what is actually installed before uninstalling

Uninstall strings live in three registry hives; `winget list <name>` alone hides
MSI-less products and shows stale ARP ids.

```powershell
$paths = @(
 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*',
 'HKLM:\SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall\*',
 'HKCU:\SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall\*')
Get-ItemProperty $paths -ErrorAction SilentlyContinue |
  Where-Object { $_.DisplayName -match '<vendor>' } |
  ForEach-Object { "$($_.DisplayName) | $($_.UninstallString) | QUIET=$($_.QuietUninstallString)" }
```

Note that a vendor suite is usually several ARP entries (main app + browser
plug-in + updater), each removed by its own uninstaller.

## 3. Run the uninstaller

- **MSI product** (`WindowsInstaller = 1` or a `{GUID}` id):
  `msiexec /x {GUID} /qn` inside the elevated script — no GUI, no clicking.
- **Vendor UI host** (e.g. `C:\Program Files\<Vendor>\MSC\mcuihost.exe
  /body:misp://…::uninstall.html /id:uninstall`): launch with `-Verb RunAs`, then
  the user clicks Checkbox → Remove. Its window is High integrity and, being an
  embedded-browser surface, exposes only window chrome to UIA — there is nothing
  for an elevated helper script to invoke either, so don't build one.
- **Standalone vendor `Uninstaller.exe` — try `/s` first.** These are
  frequently quiet-capable even when `QuietUninstallString` is empty and no docs
  mention it. Launch it elevated with the flag and let it run to exit:

  ```powershell
  # wrapper run via terminal(background=true); it logs instead of talking to you
  $p = Start-Process -FilePath 'C:\Program Files\<Vendor>\Uninstaller.exe' `
        -ArgumentList '/s' -Verb RunAs -PassThru -ErrorAction Stop
  "started pid $($p.Id)" | Out-File $log -Append -Encoding utf8
  if ($p.WaitForExit(600000)) { "exited code $($p.ExitCode)" | Out-File $log -Append -Encoding utf8 }
  ```

  Silent success looks like: process exits 0 within seconds, **no window ever
  appears in `list_windows`**, and the product's ARP entry, service and install
  folder are all gone. Exit 0 alone proves nothing — a stub launcher can exit 0
  and do nothing. If a window does appear or the code is non-zero, the flag was
  ignored: close nothing, go back to the click handoff and tell the user the
  exact control.
- **Guessing whether a quiet flag exists:** grep the binary for the switch
  names before spending a UAC prompt —
  `grep -a -o -E "[ -~]{4,60}" <exe> | grep -i -E "silent|/qn|/s ". A
  miss proves nothing (flags are often undocumented), so a single trial run is
  the real test; delete the guessed-flag attempts after one failure.
- Single-instance hosts make a second launch attach to the running instance: a
  non-elevated relaunch will NOT give you a Medium-integrity window to drive.
- Some uninstallers need admin but are launched explicitly; `cmd //c start`
  through git-bash mangles the switch and can leave an interactive cmd instead
  of the target. Use `Start-Process`.

## 4. Verify, and know what still needs a restart

Re-query the same sources afterwards; a vendor uninstall is rarely "finished"
at the moment its UI window closes.

```powershell
Get-ItemProperty $paths -ErrorAction SilentlyContinue | Where-Object { $_.DisplayName -match '<vendor>' }
Get-Service | Where-Object { $_.Name -match '<prefix>' -or $_.DisplayName -match '<vendor>' }
Get-Process  | Where-Object { $_.ProcessName -match '<prefix>' }
Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending'
Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired'
(Get-ItemProperty 'HKLM:\SYSTEM\CurrentControlSet\Control\Session Manager' -Name PendingFileRenameOperations -ErrorAction SilentlyContinue).PendingFileRenameOperations.Count
```

Interpreting it:

- ARP entry gone + most services gone/stopped + a leftover cleanup agent process
  (`mfeamcin.exe`-style installer-cleanup) + hundreds of
  `PendingFileRenameOperations` = **removed, restart pending**. Say exactly that
  instead of "uninstalled".
- A second suite product still in ARP is a separate removal, not a failure of the
  first — report it by name.

## 5. Machine etiquette

- Never reboot to finish the job: check what else is running first (`tasklist |
  grep -i` for agent/CLI processes) and leave the restart to the user, with the
  reason stated.
- Leave the desktop as found: no leftover elevated PowerShell windows, no stray
  UAC prompts (`process_manage(action='kill')` a launch that is still waiting).
- Strings that deepen `/tmp` on Windows: write scratch scripts under
  `C:\hermes\home\cache\scratch` and pass native forward-slash paths to native
  tools.
