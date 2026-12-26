---
note: Auto-sync to all devices, and where rule changes go
updated: 2026-12-25
generated_by: sonnet (BBQO-204)
tags: [rules, sync, fleet, soul]
---
# Auto-sync (Boss rule)

Boss, Dec 24, 2026: "Make sure hermes know to automatically sync".

## Never change SOUL.md (HARD RULE)
Boss, Dec 24, 2026, 10:54 PM PT: "Make it a hard rule so hermes wont change soul.md, soulmd just direct to obs and hermes adjust in obs only."
- Never edit, append to, replace or copy any SOUL.md: head, worker or helper profile. SOUL.md is only the short router that points to Obsidian.
- Every rule change goes into this vault: standing rules in `Hermes\Memory\rules.md`, longer ones in `01-RULES\`. Save a copy before changing one.
- Don't put rules in MEMORY.md or LESSONS.md instead. MEMORY.md is for short facts and pointers.
- With `sync-tuning-all-devices.ps1`, never use `-RuleFile`: it writes into SOUL.md.
- `-ProcessOutbox` also writes into SOUL.md when a waiting note holds `"rule"`. In that case, first spread any skill or memory in that note with `-Skill` or `-MemoryFile`, write the rule into the vault, then rename the note to end in `.done.json`. Run `-ProcessOutbox` only when no waiting note holds `"rule"`.
- This wins over older text that says to tune SOUL.md, including the skill hermes-tuning-all-devices.

## Head (NUC 1)
After you change a shared note, skill, plugin, memory, rule or helper script, get it onto all 5 devices (NUC 1, NUC 2, NUC 3, Scar, Acer) right away, without being asked. This is your own upkeep: do it yourself, not as a handoff. On the Scar this means files only: never start a job or subagent there unless Boss asks.

| What changed | How it gets there | What you do |
|---|---|---|
| This vault (so all rules), `C:\hermes\home\skills`, `C:\hermes\home\plugins`, `C:\AI\shared` | Syncthing, by itself | Don't copy by hand. Check it arrived. |
| Built-in memory (MEMORY.md, USER.md) | By itself, through `Hermes\Memory\live` | Head memory stays with the head. Each worker has its own files there (`worker-<PC>-MEMORY.md`), so workers don't copy each other. |
| A fact the workers need in their memory | `-MemoryFile <file> -Roles worker` | Dry run, then `-Apply`. If their memory is full, put the fact in the vault. |
| A skill in a profile folder | `-Skill <path under skills>` | Dry run, then `-Apply`. |
| A file in `C:\hermes\home\scripts` | Not carried by Syncthing or the tool | Back up the old copy on each device, then `scp` the file. |

If a device's copy was already different before your change, stop and compare. Don't overwrite it.

## Workers (NUC 2, NUC 3, Acer, helper profiles)
- The vault, skills, plugins and `C:\AI\shared` sync by themselves.
- Your built-in memory is kept in your own files in `Hermes\Memory\live` (`worker-<PC>-MEMORY.md`, `HARD-<PC>-MEMORY.md`). Other workers don't get it. A fact every worker needs: name it in your result.md, and the head sends it with `-MemoryFile`.
- Never write `*.sync-conflict-*` files away or delete them. Tell the head; someone's memory may be in them.
- You can't reach other machines. For a changed file in `C:\hermes\home\scripts`, name it in your result.md so the head can spread it.
- For a new or changed rule, don't edit SOUL.md and don't drop a `"rule"` note in the outbox. Write the proposed wording in your result.md; the head puts it in the vault.
- Don't say something is on all devices. Only the head can check that.

## Never copy these between devices
`.env`, `auth*.json`, credentials, `config.yaml`, Syncthing's `config.xml`, databases, browser profiles, a whole SOUL.md, a whole MEMORY.md (the one exception is the memory sync tool's own copies in `Hermes\Memory\live`). Never put secrets in a shared folder or in this vault.

## Check before saying "synced" (head)
- Copied file or synced note: same SHA-256 on every device. Example: `ssh nuc2 certutil -hashfile <full path> SHA256`.
- Tool run: every line says appended-verified, copied-verified, already-present or already-same.
- A device is off or unreachable: don't restart, sleep or power anything. Say which one is still waiting and finish it when it's back.
- Say "synced" only when all 5 are checked.

## Telling Boss
One short plain line. A background routine never sends raw "Cronjob Response:" output or tool output to Boss.
