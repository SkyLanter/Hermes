---
name: vault-notes
description: Use after every job, chat end and daily roundup to write keyword vault notes; search before a job.
---

# Vault notes: write often, tag with keywords

Boss wants Hermes (main, hermes-slave, Scar and Acer) writing to the Obsidian HermesVault as
often as possible, with keywords so later sessions can find notes. This test copy writes only
under `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST`; live paths for merge are in
proposed-live\vault-notes.md (not applied).

## Before starting any job: search first

Search reads `Hermes\00-INDEX.md` and `Retard-Notes\00-INDEX.md` (Retard updates its index
twice daily) and prints the best rows plus the note paths:

    C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe C:\AI\shared\hermes-tuning\tools-B\vault_notes\vault_note.py search "<keywords>" --limit 5

Use `recent --limit 10` for the newest notes. Open the matching note paths before
re-deriving anything they already answer.

## When to write (as often as possible)

1. **After every finished job (mandatory):** run

       C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe C:\AI\shared\hermes-tuning\tools-B\vault_notes\vault_note_from_job.py <job folder>

   It reads result.md / done.json / status.json read-only, writes one job-result note, and
   writes a lesson note when result.md has lessons. It never writes inside the job folder.
2. **End of each chat session**, when something worth keeping happened (decision, lesson,
   procedure, fact): write one note:

       C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe C:\AI\shared\hermes-tuning\tools-B\vault_notes\vault_note.py write --source hermes --type decision --title "..." --keywords "kw1, kw2, kw3, kw4, kw5" --body "..."

   `--source`: hermes | hermes-slave | scar | acer.
   `--type`: lesson | decision | procedure | fact | job-result.
3. **Daily roundup** (one per source per day; safe to re-run, dedupe applies):

       C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe C:\AI\shared\hermes-tuning\tools-B\vault_notes\vault_note.py roundup --source hermes

## Note format and rules

- File name: `<YYYYMMDD-HHMM>-<source>-<type>-<slug>.md` under `Hermes\notes\`.
- Frontmatter fields: date (ISO with offset, e.g. 2026-12-17T01:05-08:00), source, type,
  tags, keywords (5-10), job_id (or empty).
- Body <= 2,500 characters. Keep it short and factual: what happened, verified
  result/evidence, next step, paths.
- Keywords: 5-10 lowercase words a later session would search for (tool, machine, job id,
  error name, product); no stopwords.
- Never write secrets: API keys, tokens, passwords, bearer strings, private keys. The writer
  strips them to [REDACTED]; do not paste them anyway.
- Dedupe: same source+type and >= 80% keyword/body similarity inside 7 days updates or skips
  instead of adding a duplicate; logged in `Hermes\notes\.vault-notes.log`.
- Index: `Hermes\00-INDEX.md` is newest first, 400 rows cap, older rows move to
  `00-INDEX-archive-<YYYYMM>.md`. Writes are atomic under a lock file. Never edit indexes
  by hand.
- Only write inside the test vault (`C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST`);
  never write live vault folders from the test copy.

## Quick examples

Lesson after a fixed bug:

    C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe C:\AI\shared\hermes-tuning\tools-B\vault_notes\vault_note.py write --source hermes --type lesson --title "Index lock timeout fix" --keywords "index, lock, timeout, vault-notes, atomic-write" --body "WHAT: fixed the lock timeout. VERIFIED: tests pass. NEXT: none."

Search before a new job:

    C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe C:\AI\shared\hermes-tuning\tools-B\vault_notes\vault_note.py search "vault notes keywords index" --limit 5
