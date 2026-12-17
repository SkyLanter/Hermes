# hermes-tune profile config (E-5 Option A, applied to the TEST profile)

Patched live file: `C:\hermes\home\profiles\hermes-tune\config.yaml` (median 2026-12-16 23:55 PT).
Backup of the pre-change file: `C:\AI\shared\hermes-tuning\b\backups\config-20261216-235515\config.yaml`.

Only two lines were added under the existing `agent:` key; every other byte is identical:

```diff
 agent:
+  max_turns: 400
+  budget_warning_ratio: 0.8
   disabled_toolsets:
```

Rollback (from Git Bash):

```bash
cp "/c/AI/shared/hermes-tuning/b/backups/config-20261216-235515/config.yaml" "/c/hermes/home/profiles/hermes-tune/config.yaml"
```

or PowerShell:

```powershell
Copy-Item -Force 'C:\AI\shared\hermes-tuning\b\backups\config-20261216-235515\config.yaml' 'C:\hermes\home\profiles\hermes-tune\config.yaml'
```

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
