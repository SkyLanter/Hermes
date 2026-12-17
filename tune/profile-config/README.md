# hermes-tune profile config (E-5 Option A, applied to the TEST profile)

Patched live file: `C:\hermes\home\profiles\hermes-tune\config.yaml` (edited 2026-12-16 23:55 PT).
Backup of the pre-change file (B3: MOVED out of the Syncthing-synced `C:\AI\shared` tree on
2026-12-17; it holds the ORIGINAL credentials, so it lives only in a protected, non-synced folder):

    C:\Users\skyla\HermesProtectedBackups\config-20261216-235515\config.yaml

ACL on that folder + file: `NUC\skyla` and `NT AUTHORITY\SYSTEM` full control only, inheritance
removed. The old path `C:\AI\shared\hermes-tuning\b\backups\config-20261216-235515\` now holds a
`README.md` pointer (path only) and nothing else. Never print, copy or commit the protected file.

Only two lines were added under the existing `agent:` key; every other byte is identical:

```diff
 agent:
+  max_turns: 400
+  budget_warning_ratio: 0.8
   disabled_toolsets:
```

Rollback (B3 scheme - restores ONLY from the protected original; from Git Bash):

```bash
python "C:/AI/shared/hermes-tuning/tools/protected_backup.py" restore \
  "C:/hermes/home/profiles/hermes-tune/config.yaml" \
  "C:/Users/skyla/HermesProtectedBackups/config-20261216-235515/config.yaml"
```

(equivalent manual copy, if Python is not wanted:)
```bash
cp "/c/Users/skyla/HermesProtectedBackups/config-20261216-235515/config.yaml" "/c/hermes/home/profiles/hermes-tune/config.yaml"
```

or PowerShell:

```powershell
Copy-Item -Force 'C:\Users\skyla\HermesProtectedBackups\config-20261216-235515\config.yaml' 'C:\hermes\home\profiles\hermes-tune\config.yaml'
```

## Backup scheme for any later profile-config edit (B4b rollback, fixed in B3)

Do NOT copy a live profile `config.yaml` into `C:\AI\shared\hermes-tuning\b\backups\` (that tree
is Syncthing-synced and tuning backups must stay secret-free). Use the helper:

```bash
python "C:/AI/shared/hermes-tuning/tools/protected_backup.py" backup \
  "C:/hermes/home/profiles/<profile>/config.yaml" config-<YYYYMMDD-HHMMSS>
```

It writes two things:
1. `<protected>\config-<time>\config.yaml` - the byte-exact credential-bearing original,
   ACL current user + SYSTEM only (the only file rollback may restore from).
2. `b\backups\config-<time>\config.redacted.yaml` + `POINTER.md` + `manifest.json` - a redacted
   copy for review/diff, the protected path, and the original's sha256. No secrets.

Verification (read-only, real profile):

```bash
hermes -p hermes-tune config get agent.max_turns            # -> 400
hermes -p hermes-tune config get agent.budget_warning_ratio # -> 0.8
```

## Why `config.yaml` here is redacted

The live profile config contains credential values (MCP `Authorization` headers, `api_key`,
dashboard `password_hash`/`secret`, GitHub `auth`). They are NOT copied into the repo.
`tune\profile-config\config.yaml` is the patched file with exactly those 6 scalar values replaced by
`<REDACTED>`; all other lines and ordering match the live file byte for byte (CRLF preserved).
Never commit the raw profile config.
