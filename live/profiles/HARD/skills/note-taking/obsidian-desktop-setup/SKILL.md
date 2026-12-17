---
name: obsidian-desktop-setup
description: Install Obsidian, open the vault, wire Hermes to it
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows]
metadata:
  hermes:
    tags: [Obsidian, Setup, Vault, Windows]
    related_skills: [obsidian, vault-morning-brief]
---

# Obsidian Desktop Setup (Windows)

## When to Use

Use when the Obsidian desktop app must be installed, when the vault must be
opened or registered in the app, or when Hermes must be wired to a vault it
can already reach on disk.

## Procedure

1. **Install the app** (official build only):
   `winget install -e --id Obsidian.Obsidian --accept-package-agreements --accept-source-agreements --disable-interactivity`
   Then locate the exe — winget installs it per-user at
   `%LOCALAPPDATA%\Programs\Obsidian\Obsidian.exe`, not in Program Files.
2. **Desktop shortcut** (winget creates none): WScript.Shell `CreateShortcut`
   on `[Environment]::GetFolderPath('Desktop')`; target the exe above.
   Note the real desktop may be `OneDrive\Desktop`.
3. **Register the vault without clicking.** Obsidian keeps its vault list in
   `%APPDATA%\obsidian\obsidian.json`. Stop all `Obsidian` processes, write
   `{"vaults":{"<16 hex id>":{"path":"C:\\...\\HermesVault","ts":<ms>,"open":true}}}``
   clearing `open` on every other entry, then start `Obsidian.exe`. The app
   opens that vault and creates `<vault>\.obsidian\`.
4. **Verify** by window title: `Get-Process Obsidian | % MainWindowTitle` should
   read `<tab> - <VaultName> - Obsidian <version>`, and `<vault>\.obsidian\`
   must exist.
5. **Wire Hermes** the filesystem-first way: `OBSIDIAN_VAULT_PATH` in `$HERMES_HOME\.env`
   (append only, back up first, `restart needed to load: OBSIDIAN_VAULT_PATH`),
   then use the bundled `obsidian` skill (`read_file`, `search_files`,
   `write_file`/`patch`). No community plugin, no MCP, no app running required.
6. **Prove the app agrees**: `Start-Process 'obsidian://open?path=<URL-encoded absolute path>'`
   and re-read the window title — it should now carry the note name.

## Pitfalls

- `winget install` on an already-present package prints "Found an existing
  package already installed" and exits 0 — always locate the exe before
  concluding it failed.
- The file tools do not expand `$OBSIDIAN_VAULT_PATH`; pass absolute paths.
- Never drive other windows or send keystrokes to other apps; Obsidian config
  files and the `obsidian://` URI cover everything needed.
- Vault write rules live in `<vault>\06-SYSTEM\HERMES.md`; read it first.
