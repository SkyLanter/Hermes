---
name: v5-1-create-folder-c-guards
description: "Auto-saved how-to (verify-guard): Guard test, multi-step v5: 1) create folder C:/Users/skyla/guards-test/skilltest5 2) write notes.txt there with three lines: alpha, beta, g…"
---

# v5-1-create-folder-c-guards

Saved automatically on 2026-12-16 13:58 after a verified multi-step success.

## Original request

Guard test, multi-step v5: 1) create folder C:/Users/skyla/guards-test/skilltest5 2) write notes.txt there with three lines: alpha, beta, gamma 3) make a copy named notes_backup.txt 4) count the lines of notes.txt and confirm the backup matches it with a hash comparison. Report done with proof.

## Steps that worked

1. terminal (mutation):

```
mkdir -p /c/Users/skyla/guards-test/skilltest5 && printf 'alpha\nbeta\ngamma\n' > /c/Users/skyla/guards-test/skilltest5/notes.txt && cp /c/Users/skyla/guards-test/skilltest5/notes.txt /c/Users/skyla/guards-test/skilltest5/notes_backup.txt && wc -l /c/Users/skyla/guards-test/skilltest5/notes.txt && sha256sum /c/Users/skyla/guards-test/skilltest5/notes.txt /c/Users/skyla/guards-test/skilltest5/notes_backup.txt && cat /c/Users/skyla/guards-test/skilltest5/notes.txt
```

## Verified result

Done. Created `C:\Users\skyla\guards-test\skilltest5` with `notes.txt` (alpha/beta/gamma) and `notes_backup.txt`. Proof from this turn's command: - Line count: `3` for notes.txt - SHA-256 both files: `4fdbc441...eca12996` — identical, backup matches - Content readback: alpha, beta, gamma

Adapt paths and names to the new task; verify the result the way Boss sees it before saying done.
