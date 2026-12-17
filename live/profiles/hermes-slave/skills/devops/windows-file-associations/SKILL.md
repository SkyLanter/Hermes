---
name: windows-file-associations
description: "Fix Windows default apps, file assoc, Explorer thumbs."
version: 1.0.0
author: Hermes Agent
license: MIT
metadata:
  hermes:
    tags: [windows, registry, file-associations, default-apps, thumbnails, shell]
---

# Windows default apps, file associations and Explorer thumbnails

## When to Use

A task says double-clicking a file "does nothing", media "stopped opening" after a debloat/cleanup, Explorer
"lost its thumbnails", or "make VLC / Photos / some viewer the default for these extensions". Covers the
whole loop: read the *effective* association, install or restore the viewer, write the UserChoice default
correctly, repair thumbnail providers, and prove it by actually opening the file and rendering a thumbnail.

## Procedure

1. **Probe the effective association, not just HKCR.** For each extension read three layers:
   - the UserChoice key: `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts\<ext>\UserChoice` → `ProgId` + `Hash`
   - the extension's class: `HKCR\<ext>` default value (or `HKCU\Software\Classes\<ext>`)
   - the thumbnail handler: `HKCR\<ext>\ShellEx\{e357fccd-a995-4576-b01f-234630154e96}`
   Effective default = UserChoice.ProgId when present, else the extension's class.
2. **Resolve the ProgId.** `reg query 'HKCR\<ProgId>'`. A ProgId that exists **nowhere** (typically
   `AppX…` for a Store app the debloat removed) is a dangling association: the file opens nothing and no
   error appears. That, not a broken codec, is the usual cause of "media playback broke".
3. **Probe thumbnails for real** with `scripts/thumbtest.ps1` (IShellItemImageFactory, `THUMBNAILONLY`) —
   never infer from registry keys. It returns `OK <w>x<h>` per file or the exact HRESULT.
4. **Install the missing pieces** (see `windows-cli-tool-install` for the general loop):
   - `winget install -e --id VideoLAN.VLC --silent --accept-package-agreements --accept-source-agreements`
   - photo viewer: check `Get-AppxPackage -Name *Photos*` first — Photos is usually still installed and
     `Status: Ok`; a reinstall is wasted work. Registering it as the default is the actual fix.
5. **Write the default properly.** Do NOT try to delete UserChoice: Windows protects it — `Remove-Item`
   answers *"Cannot delete a subkey tree because the subkey does not exist"*, `reg delete` answers
   *"Access is denied"*, and an elevated delete is undone because Explorer **rewrites the old value on
   shutdown**. Set ProgId + a correctly computed Hash instead, with `Set-FTA` from PS-SFTA
   (`git clone https://github.com/DanysysTeam/PS-SFTA`, `Import-Module …\SFTA.ps1`, then
   `Set-FTA -ProgId 'VLC.mp4.Document' -Extension '.mp4'`; read back with `Get-FTA .mp4`). Mechanism, ACL
   notes and why a hand-written hash is a trap: `references/userchoice-hash.md`.
6. **Fix extension-class hijacks** at `HKCU\Software\Classes\<ext>` default (user scope wins over HKLM for the
   shell). A photo/RAW editor taking over `.jpg` leaves images opening in the wrong app and loses thumbnails;
   point it back at the shell class (`jpegfile`, `pngfile`) while leaving the UserChoice app alone.
7. **Thumbnail providers.** Resolution order is ext key → class key (`jpegfile`, `pngfile`) →
   `SystemFileAssociations\image|video`. A third-party CLSID at ext level (Google Drive, editors) overrides
   the working system provider — check `CLSID` values resolve to a DLL that exists on disk.
8. **Refresh the cache, then verify.** Stop Explorer, delete `%LOCALAPPDATA%\Microsoft\Windows\Explorer\thumbcache_*.db`
   (+ `iconcache_*.db`), start Explorer. Then: re-run `scripts/thumbtest.ps1` for every extension, and open
   one file per extension with `Start-Process` and assert the expected viewer process appeared
   (`vlc` / `Photos`). Close the windows you opened afterwards.

## Pitfalls

- **PowerShell paths eat braces.** `Test-Path`/`Get-ChildItem` treat `{e357fccd-…}` in a path as a wildcard
  and report the key missing while `reg query` finds it. Use `-LiteralPath` or `reg.exe` for ShellEx/UserChoice.
- **bash mangles registry paths.** Use `MSYS_NO_PATHCONV=1 reg query 'HKLM\…\FileExts\.mp4\UserChoice'`
  (single quotes, one backslash). Doubled backslashes inside double quotes produce *"Invalid key name"* or a
  silent miss. `cmd //c` in this bash opens an interactive `cmd.exe`; call `cmd.exe /c '…'` from PowerShell.
- **HKLM\SOFTWARE\Classes needs elevation; HKCU\Software\Classes does not** and shadows it for the shell, so
  association and class-default repairs can be user-scope. Elevated one-shots via
  `Start-Process powershell -Verb RunAs -Wait -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-File',<ps1>`
  work on this host and return when the script ends.
- **UserChoice is protected.** Editing values needs the key's ACL drained first (take ownership, grant the
  user SID FullControl) or every write fails `Access denied`/`PermissionError`. PS-SFTA does the delete+write
  dance itself; a raw `winreg.CreateKeyEx` does not.
- **Explorer rewrites UserChoice on shutdown.** Delete or write while Explorer is stopped, and re-read the key
  after starting it — a value that "came back" is this, not a failed write.
- **A dangling default fails silently.** `Start-Process <file>` throws *"This command cannot be run completely
  because the system cannot find all the information required"*, and the earlier no-handler case opens nothing
  and shows no dialog. Assert on the viewer process, not on an error message.
- **AppX defaults: verify by window title, and never launch them with `Start-Process`.** A Store app's ProgId
  key carries `DelegateExecute={4ED3A719-…}` and no command line; PowerShell's `Start-Process` answers
  *"cannot be run completely because the system cannot find all the information required"* **even when the file
  opens fine** — that message is not proof of a dangling association. Use `cmd.exe /c start "" <file>` and assert
  on a window: AppX UI is hosted by `ApplicationFrameHost`, so the viewer process often has
  `MainWindowHandle=0` and an empty title. Enumerate top-level windows by title instead
  (`EnumWindows` + `GetWindowTextW`), and close via `PostMessage WM_CLOSE` to that window — `CloseMainWindow()`
  on the app process does nothing. Windows Media Player = package `Microsoft.ZuneMusic` (Store id
  `9WZDNCRFJ3PT`), exe `Microsoft.Media.Player.exe`, ProgId `AppXqj98qxeaynz6dv4459ayz6bnqxbyaqcs`, window title
  `Media Player`.
- **`vlc -I dummy --play-and-exit` can hang the tool call** (dummy vout never finishes in some builds). Verify
  playback by opening the file with its association and checking a `vlc` process with a window, not by
  headless decode loops.
- **VP9 thumbnails are a known Windows gap.** Windows' own provider renders VP8 `.webm` but returns
  `0x8004B200` for VP9 even with VP9 Video Extensions installed; MKV/WebM/AV1 often need an ffmpeg-based
  provider. The working fallback is Icaros (`winget install -e --id Xanashi.Icaros --silent`), which registers
  `{c5aec3ec-e812-4677-a9a7-4fee1f9aa000}` per extension — say plainly in the report that a third-party shell
  extension was added, and for which formats.
- **Store codec packages can be present but non-functional.** Reinstalling works:
  `winget install --id <StoreId> --source msstore --force --accept-package-agreements --accept-source-agreements`
  (VP9 Video Extensions = `9N4D0MSMP0PT`), then re-probe before concluding the format is unsupported.

## Files

- `scripts/thumbtest.ps1` — shell thumbnail probe for a list of files (hashes the real extraction path).
- `references/userchoice-hash.md` — why UserChoice resists deletion, the ACL hand-off, and the PS-SFTA route.
