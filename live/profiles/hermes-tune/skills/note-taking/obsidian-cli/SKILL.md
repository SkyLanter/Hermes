---
name: obsidian-cli
description: Use the official Obsidian CLI (v1.15.1+) to read, search, and append vault notes.
version: 1.0.0
author: Hermes Agent
license: MIT
platforms: [windows, macos, linux]
metadata:
  hermes:
    tags: [Obsidian, CLI, Notes, Vault, HermesVault]
    related_skills: [obsidian, obsidian-daily-workflow, obsidian-desktop-setup]
---

# Obsidian CLI

The official CLI (ships with Obsidian 1.15.1+) talks to the **running Obsidian app** over its
local bridge — it is not a standalone file tool. That shapes everything below: no app, no CLI.

## Vault

- Name: `HermesVault`
- Path: `C:\Users\skyla\Documents\HermesVault`
- Target it explicitly on every call: `vault=HermesVault` goes **before** the subcommand.

## Invoking it

The app must be running (minimized is fine) or every command fails/returns empty.

Resolution order to try, in this order:

1. `obsidian` — on the user PATH at `C:\Users\skyla\AppData\Local\Programs\Obsidian\Obsidian.com`.
   Hermes's own shell is often **started before** the PATH change and does NOT resolve it
   (`command -v obsidian` → exit 1), so do not treat "not found" as "not installed".
2. `C:/Users/skyla/.local/bin/obsidian.cmd` — forwarder, contents are
   `"%LOCALAPPDATA%\Programs\Obsidian\Obsidian.com" %*`. Works from any shell.
3. `C:/Users/skyla/AppData/Local/Programs/Obsidian/Obsidian.com` — full path, last resort.

Always pass forward-slash native paths to the forwarder (MSYS `/c/...` paths are not translated
for native programs).

Syntax is `key=value` arguments, not flags. Quote values containing spaces:
`name="My Note"`. Use `\n` / `\t` escapes inside `content=`.

## Commands (verified against `obsidian help` on 1.15.1)

Read a note — resolve by `path=` (exact folder/note.md) or `file=` (by name, like a wikilink):

    obsidian vault=HermesVault read path=AGENTS.md
    obsidian vault=HermesVault read path=01-DAILY/2026-12-13.md

Search the vault (prints matching file paths; `search:context` adds the matching lines):

    obsidian vault=HermesVault search query=Hermes limit=10
    obsidian vault=HermesVault search:context query="shop loop" path=06-SYSTEM

List files:

    obsidian vault=HermesVault files total              # count
    obsidian vault=HermesVault files folder=01-DAILY    # folder filter
    obsidian vault=HermesVault files ext=md

Create a note (`name=` for bare name, `path=` for folder/note.md; `overwrite` to replace):

    obsidian vault=HermesVault create path=03-NOTES/topic.md content="# Topic\n\nBody"

Append to a note (adds on a new line; `inline` suppresses the newline; `heading=` targets a section):

    obsidian vault=HermesVault append path=01-DAILY/2026-12-13.md content="- a log line"

Other useful reads: `vault`, `outline path=...`, `tags`, `tasks`, `backlinks path=...`,
`properties file=...`, `recents`, `daily:path`, `daily:read`, `open`, `search:open`.

## Daily notes — read this before using `daily:*`

`daily:path` / `daily:read` / `daily:append` / `daily:prepend` follow the daily-notes core
plugin's folder setting. **In HermesVault that setting is unset**, so those commands resolve to
the **vault root** (`2026-12-13.md`), not to `01-DAILY\YYYY-MM-DD.md` — and Obsidian will create
an empty root file to satisfy them.

Do not use `daily:append` to write Boss's daily notes. Use the explicit path instead:

    obsidian vault=HermesVault append path=01-DAILY/2026-12-13.md content="- entry"

Fix the root cause only with Boss's approval (set the daily-notes folder to `01-DAILY` in app
settings); until then the empty root daily file is expected — leave it alone.

## Policy

- **Search and read**: prefer the CLI over `search_files`/`read_file` for vault searches and
  reads. It spans the whole vault by name resolution and respects Obsidian's own index.
- **Boss's `obs` / `obs <topic>` saves**: use the CLI (`create` for a new note, `append` to
  extend an existing one) so the running app indexes the change immediately.
- **Daily notes** (`01-DAILY\YYYY-MM-DD.md`): append via the CLI with an explicit `path=` (see
  above), after checking the line is not already present.
- **Structural edits** (rewriting a section, fixing a wrong sentence, whole-file rewrites):
  prefer file tools (`patch`, `write_file`) on the vault path — they are easier to review and
  are not subject to the app's bridge.
- Never delete or rewrite vault notes through the CLI without an explicit instruction.

## Fallback

If Obsidian is not running, the CLI errors, or a command returns empty where content is known
to exist:

1. Check the app: `tasklist | grep -i obsidian`; if absent, ask Boss to start it (do not launch
   it silently — it changes the desktop).
2. Fall back to direct file access on `C:\Users\skyla\Documents\HermesVault`: `read_file`,
   `search_files`, `patch`, `write_file` — the `obsidian` skill covers that path.
3. Say which route was used when reporting, so a stale index is not mistaken for missing content.

## Verify after writing

Read the note back (`read path=...`) and count the inserted line. The CLI does not return the new
file size, and an append to a path typo silently creates a new file at that path instead of
failing, so the read-back is the only proof.
