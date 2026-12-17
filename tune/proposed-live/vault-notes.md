# Proposed live change: frequent keyword-tagged vault notes (Batch B6, test copy)

Status: PROPOSED - nothing live applied. Everything was built and tested on the hermes-tune
test profile and the test vault `99-TUNE-TEST`. The live profiles, live vault folders, live
dispatcher and live worker are untouched.

## Live paths at merge

| What | Test (current, working) | Live (proposed) |
|---|---|---|
| Notes folder | `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\Hermes\notes\` | `C:\Users\skyla\Documents\HermesVault\Hermes\notes\` |
| Keyword index | `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\Hermes\00-INDEX.md` | `C:\Users\skyla\Documents\HermesVault\Hermes\00-INDEX.md` |
| Index archives | `...\99-TUNE-TEST\Hermes\00-INDEX-archive-<YYYYMM>.md` | `...\HermesVault\Hermes\00-INDEX-archive-<YYYYMM>.md` |
| Retard index (read-only search) | `...\99-TUNE-TEST\Retard-Notes\00-INDEX.md` | `C:\Users\skyla\Documents\HermesVault\Retard-Notes\00-INDEX.md` |
| Retard-Brain master index (read-only search) | `...\99-TUNE-TEST\00-RETARD-BRAIN\00-INDEX.md` | `C:\Users\skyla\Documents\HermesVault\00-RETARD-BRAIN\00-INDEX.md` (NEVER written) |
| Tools | `C:\AI\shared\hermes-tuning\tools-B\vault_notes\vault_note.py`, `vault_note_from_job.py` | `C:\AI\shared\hermes-tuning\tools\vault_notes\` |
| Skill | `C:\hermes\home\profiles\hermes-tune\skills\tuning\vault-notes\SKILL.md` | `C:\hermes\home\skills\productivity\vault-notes\` (default profile) and `C:\hermes\home\profiles\hermes-slave\skills\productivity\vault-notes\` (+ Scar/Acer copies) |
| `DEFAULT_VAULT` in vault_note.py | `...\99-TUNE-TEST` | `C:\Users\skyla\Documents\HermesVault` |

The writer derives `Hermes\notes\`, `Hermes\00-INDEX.md`, archives and the read-only
`Retard-Notes\00-INDEX.md` from the vault root. Test copy keeps the 99-TUNE-TEST default so it
can never write the live vault; at merge either change `DEFAULT_VAULT` in the live copy or set
`HERMES_VAULT_NOTES_ROOT=C:\Users\skyla\Documents\HermesVault` in the worker/skill environment.

## R1-B B5/B6 fixes (rework round 1, after Opus+Astra review)

- **Real index format**: `collect_index_rows` now also reads `00-RETARD-BRAIN\00-INDEX.md` (the
  real Retard master index: `| # | [[link]] | description |` table rows + `- [[link]] - description`
  bullets, CRLF tolerant, `(tags: a, b)` parsed into keywords). Wikilink targets resolve to vault
  files (direct path, then `00-RETARD-BRAIN/`, then shortest-path/basename lookup); search scores
  description hits as well as keywords. This index is READ-ONLY: `write_note` only ever updates
  `Hermes\00-INDEX.md`, and `_apply_index_update` refuses any path inside `00-RETARD-BRAIN`.
  Tests copy the live file into %TEMP% and check its sha256 is unchanged before/after.
- **Redaction**: no minimum length for explicitly identified secrets - any non-empty value after
  `password/passwd/passphrase/pwd/pass/secret/token/api_key/apikey/client_secret/access_key`
  followed by `:` or `=` (bare, quoted, `=ab`, `pwd: x`) and any value after `Bearer` (except the
  prose phrase "Bearer token(s)") is replaced with `[REDACTED]`. Prose without an assignment
  ("password rules", "token count") is untouched. Applies to title, body, keywords, tags, job_id,
  filename, index row, roundup and logs.
- **Automatic job notes use approved sanitized fields only** (`AUTO_FIELDS`: job_id, title, state,
  self_score, loops, commits (count + up to 5 sanitized short lines), open_items (up to 3),
  result_path). Free prose from result.md / brief.md is NOT copied automatically; the worker hook
  stays `vault_note_from_job.py <job folder>` (default = safe). A human can opt in per run with
  `--include-summary` / `--include-lessons`; even then the text is redacted + whitespace-collapsed
  + truncated. All fields are sanitized (control chars stripped, length caps).
- Verify: `python "C:\AI\shared\hermes-tuning\repo-B\tune\tools-b\vault_notes\tests\test_vault_notes.py"`
  -> `Ran 23 tests ... OK` (includes real-index temp-copy search for CalcPad / admin uac / Hermes
  router, real-format fixture, short-secret tests `password=ab`, `pwd: q7`, `Bearer abc`, roundup
  and job-note cases).

## Dispatcher / worker hook (documented, NOT deployed)

Live worker: `C:\AI\device-router\worker.py`. Test copy (do not edit; contract gives job 4 the
hook): `C:\AI\shared\hermes-tuning\test-dispatcher\worker.py`.

In `loop()`, in the `RUNNING` branch right after `log(f"END {key} exit={rc}")` (live ~line 650,
test ~line 741) and in the `ADOPTED` branch right after
`log(f"END {key} (adopted, exit unknown)")` (live ~line 662, test ~line 753), add:

    try:
        subprocess.Popen(
            [sys.executable,
             r"C:\AI\shared\hermes-tuning\tools\vault_notes\vault_note_from_job.py",
             str(JOBS / key)],
            creationflags=0x08000000, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        log(f"VAULT-NOTE-FAIL {key}: {e!r}")

Both `subprocess` and `sys` are already imported in worker.py; confirm at merge. The hook is
best-effort and non-blocking: it never changes job state, never writes inside the job folder
(reads result.md / done.json / status.json only), and logs a failure instead of raising.
`JOBS` is `C:\AI\shared\jobs-tune\jobs-local` in the test worker; use the live jobs root at merge.

## Chat-session and daily roundup triggers (proposed, not scheduled)

- End of each chat session: the `vault-notes` skill tells Hermes to run `vault_note.py write`
  after anything worth keeping (decision, lesson, procedure, fact).
- Daily roundup per source, proposed as a Task Scheduler job at 23:55 PT on the NUC (or on
  each machine after its last job) - NOT created now:

       schtasks /Create /TN "Hermes vault roundup hermes" /SC DAILY /ST 23:55 /TR "C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe C:\AI\shared\hermes-tuning\tools\vault_notes\vault_note.py roundup --source hermes"

  Repeat with `--source hermes-slave`, `--source scar`, `--source acer`. Safe to re-run: the
  roundup dedupes against the same day's roundup note.

## Merge-time steps (in order)

1. Back up everything touched:

       set BK=C:\AI\shared\hermes-tuning\b\backups\vault-notes-<time>
       robocopy C:\Users\skyla\Documents\HermesVault\Hermes %BK%\Hermes /E
       copy C:\AI\device-router\worker.py %BK%\worker.py
       robocopy C:\AI\shared\hermes-tuning\tools\vault_notes %BK%\tools /E

2. Copy `tune\tools-b\vault_notes\*.py` to `C:\AI\shared\hermes-tuning\tools\vault_notes\`
   and set the live `DEFAULT_VAULT` (or `HERMES_VAULT_NOTES_ROOT`) to the live vault root.
   Keep the tests folder out of live tools if only the two scripts are wanted.
3. Run the test suite from the live tools folder (temp dirs; one read-only real job test):
   `python C:\AI\shared\hermes-tuning\tools\vault_notes\tests\test_vault_notes.py`.
4. Copy the `vault-notes` skill folder to the live skills folders (default profile,
   hermes-slave, Scar, Acer). Run `skill_lint.py` on each live skills root (exit 0).
5. Patch `C:\AI\device-router\worker.py` at the two hook lines above (backup already taken),
   then restart the live worker service cleanly.
6. Smoke test with one finished live job:
   `python C:\AI\shared\hermes-tuning\tools\vault_notes\vault_note_from_job.py <finished job folder>`,
   then `vault_note.py search "<keyword>"` and read `Hermes\00-INDEX.md` + `Hermes\notes\`.
   Confirm the job folder is unchanged and the worker log shows no VAULT-NOTE-FAIL.
7. Optional: add one pointer line to live profile memories only if `memory_lint.py` stays clean
   (caps: MEMORY.md 1500 chars, USER.md 900 chars).

## Rollback

1. Restore `C:\AI\device-router\worker.py` from `%BK%\worker.py` and restart the worker.
2. Remove `C:\AI\shared\hermes-tuning\tools\vault_notes\` and the copied `vault-notes` skill
   folders from the live skills dirs (or restore them from backups if they existed).
3. Restore the vault Hermes folder from `%BK%\Hermes` (robocopy /MIR or copy back), or delete
   only what the tool created: `Hermes\notes\`, `Hermes\00-INDEX.md`,
   `Hermes\00-INDEX-archive-*.md`. No live note pre-existed in `Hermes\notes\`, and the
   backup covers `Hermes\Memory\` unchanged.
4. Re-run `vault_note.py search` on the restored state and confirm the worker log has no new
   errors; job folders were never written by the tool.
