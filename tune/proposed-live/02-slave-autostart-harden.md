# 02 — NUC: harden hermes-slave-autostart.ps1 (process-aware guard + log line)

- Fix covered: 3 (Hermes's slave autostart after a NUC restart) — optional hardening
- Machine: NUC only, file `C:\hermes\home\gateway-service\hermes-slave-autostart.ps1`
- Status: PROPOSAL, not run by the A4 review

## What

Replace the body of `hermes-slave-autostart.ps1` with a version that:
- skips only when a `hermes.exe` process with `-p hermes-slave ... serve` is running **or** port 9121 is listening (today it checks the port only);
- writes one timestamped line per run to `C:\hermes\home\logs\autostart-slave.log` (`started ...`, `skip: ...`, or `ERROR: ...`) so a silent failure is visible after the next logon;
- keeps the same behaviour otherwise: `HERMES_HOME=C:\hermes\home`, 35 s delay, `-p hermes-slave serve --isolated --host 100.87.220.115 --port 9121 --skip-build`, hidden window.

## Why

Current script (verified read-only): `if (-not (Get-NetTCPConnection -State Listen -LocalPort 9121 ...)) { Start-Process ... }`. If anything else owns 9121 it will skip without a trace, and if `Start-Process` fails there is no log. A process check plus a log line makes the next NUC restart verifiable.

## Exact steps (at merge time, on NUC)

1. Run (no elevation needed, it only writes the file after a backup and a syntax check):
   `powershell -NoProfile -ExecutionPolicy Bypass -File .\02-apply-slave-autostart.ps1`
   It copies the current file to `hermes-slave-autostart.ps1.bak-20261216`, writes the hardened script, validates it parses with `[scriptblock]::Create(...)`, and prints the result.
2. Do NOT restart Hermes's slave from this job; the change takes effect at the next NUC logon.
3. After the next logon verify:
   `Get-Content C:\hermes\home\logs\autostart-slave.log -Tail 3`
   and `Get-NetTCPConnection -State Listen -LocalPort 9121`.

## Rollback

Copy `C:\hermes\home\gateway-service\hermes-slave-autostart.ps1.bak-20261216` back over the file.

## Notes

- Same Startup entry (`Startup\Hermes_slave_autostart.vbs`) and same profile/port/host; nothing else changes.
- The WindowsApps `hermes.exe` path is kept (it is the standard Store alias, a symlink that retargets on update).
