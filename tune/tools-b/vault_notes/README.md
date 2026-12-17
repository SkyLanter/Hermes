# vault_notes (Batch B6, test copy)

Stdlib-only tools that write keyword-tagged notes into the Obsidian HermesVault and index
them for search. **Test copy: default vault root is
`C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST`.** Live wiring is in
`tune\proposed-live\vault-notes.md` and is not applied.

Files:

- `vault_note.py` - CLI/library: `write`, `search`, `recent`, `roundup`.
- `vault_note_from_job.py` - read a finished job folder (result.md / done.json / status.json
  read-only) and write a `job-result` note, plus a `lesson` note when result.md has lessons.
- `tests/test_vault_notes.py` - 20 plain-python tests (temp vaults + one real B1 job read-only).

Quick use (from this folder):

    python vault_note.py write --source hermes --type lesson --title "..." --keywords "a, b, c, d, e" --body "..." --job-id "..."
    python vault_note.py search "keywords here" --limit 5
    python vault_note.py recent --limit 10
    python vault_note.py roundup --source hermes
    python vault_note_from_job.py C:\AI\shared\jobs-tune\jobs-local\<finished-job-folder>
    python tests/test_vault_notes.py

Layout under the vault root:

- notes: `Hermes\notes\<YYYYMMDD-HHMM>-<source>-<type>-<slug>.md`
- index: `Hermes\00-INDEX.md` (newest first, cap 400 rows, atomic write + lock file)
- archive: `Hermes\00-INDEX-archive-<YYYYMM>.md` (rows pushed past the cap)
- log: `Hermes\notes\.vault-notes.log` (writes, duplicates, index updates; no secrets)
- read-only search index: `Retard-Notes\00-INDEX.md` (Retard writes it live)

Rules enforced by the writer: body <= 2,500 chars; 5-10 keywords; secret patterns stripped to
`[REDACTED]` before anything is written (including filenames, log lines, index rows, roundup
copies and job-note summaries): assigned secrets such as password/pwd/pass/secret/token/api key
with values of 4+ chars (quoted values may contain spaces), `Bearer` tokens of 8+ chars, and
key formats; duplicate
(source+type and >= 80% keyword/body similarity inside 7 days) skipped by default, or updated
in place with `--update`; both cases logged. `--vault-root` overrides the vault root.
