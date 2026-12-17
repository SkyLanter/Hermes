# Proposed live switch: read GAME-RULES.md instead of the 58 KB lessons log

Status: PROPOSAL ONLY — not applied. Prepared by batch B1 in the TEST repo. Nothing under
`C:\hermes\home`, `C:\AI\shared\hermes-tuning\test-dispatcher` or `repo\live` was edited.

Prerequisite (one-time copy, after Boss approves):
`copy C:\AI\shared\hermes-tuning\b\config\GAME-RULES.md C:\hermes\home\jobs\games\GAME-RULES.md`
The 58 KB archive `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md` stays where it is; it is
never edited, only appended to.

## 1. Worker prompt — `C:\AI\shared\hermes-tuning\test-dispatcher\worker.py` lines 288-289 (PROMPT)

Before (current):

    "progress.md) plus the lessons file named in the brief or C:\\\\hermes\\\\home\\\\jobs\\\\games\\\\GAME-QUALITY-LESSONS.md.")

After (one line, same slot in the PROMPT tuple):

    "progress.md) plus the rules card C:\\\\hermes\\\\home\\\\jobs\\\\games\\\\GAME-RULES.md (open C:\\\\hermes\\\\home\\\\jobs\\\\games\\\\GAME-QUALITY-LESSONS.md only when a rule needs its lesson).")

## 2. Worker prompt — same PROMPT tuple, add the start read (after `read it and do exactly what it says.`)

Before:

    "read it and do exactly what it says. Work inside the folder {d}\\\\work. When you finish, write your final "

After:

    "read it and do exactly what it says. FIRST read C:\\\\hermes\\\\home\\\\jobs\\\\games\\\\GAME-RULES.md and obey it. Work inside the folder {d}\\\\work. When you finish, write your final "

## 3. Brief template — `C:\AI\shared\hermes-tuning\repo\live\job-templates\brief.md` line 9

Before:

    FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and obey every rule. Work in your own Slack thread ...

After:

    FIRST read C:\hermes\home\jobs\games\GAME-RULES.md and obey every rule (open GAME-QUALITY-LESSONS.md only when a rule needs the full lesson). Work in your own Slack thread ...

## 4. Parallel runner — `C:\AI\shared\hermes-tuning\repo\live\job-templates\parallel-runner.ps1` line 209

Before (start of `$prompt`):

    $prompt = "FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and obey every rule (R1-R9). Every QA pass must check against those rules. When finished, append ONE lesson line to C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md ...

After:

    $prompt = "FIRST read C:\hermes\home\jobs\games\GAME-RULES.md and obey every rule (R1-R9). Every QA pass must check against those rules; open GAME-QUALITY-LESSONS.md only for the full lesson. When finished, append ONE lesson line to C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md ...

## 5. Pipeline doc — `C:\AI\shared\hermes-tuning\repo\live\job-templates\game-pipeline.md` line 10

Before:

    - Every game job: own Slack thread (one game per thread), read the lessons file first (`FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and obey every rule.`), post START, ...

After:

    - Every game job: own Slack thread (one game per thread), read the rules card first (`FIRST read C:\hermes\home\jobs\games\GAME-RULES.md and obey every rule; full log only when needed.`), post START, ...

## 6. Archive rules header — `C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md` rule 2 (append-only file; add a new line, do not rewrite old ones)

Append directly after rule 2:

    - 2026-12-16 [B1] Jobs read the distilled card `C:\hermes\home\jobs\games\GAME-RULES.md` (~12 KB) at start and after compaction; this log stays the archive and the place to append lessons. Coverage of recurring issues is checked with `rules_coverage.py`.

## Rollback

Revert the four prompt/template lines (1-5 above) and delete
`C:\hermes\home\jobs\games\GAME-RULES.md`; the archive was never changed.
