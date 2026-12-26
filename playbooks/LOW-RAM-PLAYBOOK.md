---
note: How Hermes keeps NUC RAM low (NUC1, NUC2, NUC3)
updated: 2026-12-24
generated_by: retard
tags: [rules, ram, fleet, nuc1, nuc2, nuc3]
---
# Low-RAM Playbook (NUC1, NUC2, NUC3)

Scope: **NUC1 (hostname NUC), NUC2 and NUC3.** Never run cleanup on **Scar** (Boss's personal laptop) or Acer. Both scripts refuse on any other host.

Router gates (device-router config): NUC1 `ram_gate_pct=88`; NUC2 and NUC3 `ram_gate_pct=92`, `max_jobs=14`.

## 1. Inspect RAM (read-only)
```powershell
$os = Get-CimInstance Win32_OperatingSystem
"free {0:N1} GB of {1:N1} GB, {2:N0}% used" -f ($os.FreePhysicalMemory/1MB), ($os.TotalVisibleMemorySize/1MB), (100-100*$os.FreePhysicalMemory/$os.TotalVisibleMemorySize)
Get-Process | Group-Object Name | ForEach-Object { [pscustomobject]@{Name=$_.Name; N=$_.Count; MB=[math]::Round(($_.Group|Measure-Object WorkingSet64 -Sum).Sum/1MB)} } | Sort-Object MB -Descending | Select-Object -First 15
```

## 2. When RAM blocks queued jobs
1. Dry run first: `powershell -NoProfile -ExecutionPolicy Bypass -File C:\AI\scripts\trim-idle-ram.ps1`
2. Read the output. It must run in the interactive desktop session; if it says "cannot verify windows", it kept everything, so do not force anything.
3. If it lists only background Edge/Copilot, orphaned browser helpers, or idle bloat trims, and no browser job is active, run it again with `-Apply`. Background Edge/Copilot have no window, so `-Apply` force-stops them, but only after every idle check passes.
4. Wait a few minutes and re-check RAM (working-set trims can be temporary), then let the router retry the job.
5. Permanent baseline: dry run `debloat-worker-nuc.ps1`, then `debloat-worker-nuc.ps1 -Apply` (saves one permanent baseline per host; re-running keeps it and records any new item before changing it; refuses if the baseline is unreadable or belongs to another user). Undo: `debloat-worker-nuc.ps1 -Undo`. HKLM Edge policy needs an elevated shell.

## 3. When a clean reboot is better
- Trim freed little and RAM stays high because of leaked processes a trim must not touch (for example many stale SSH sessions), **and** no Hermes job, gateway reload, tuning run, or copy-test is active on that machine.
- A reboot needs Boss's OK first. Never reboot NUC1 while the main Hermes gateway or Claude runs are active.

## 4. Never
- Never touch Scar.
- Never kill live jobs, the Hermes gateway, Hermes Agent, hermes_cli or workers, Syncthing, Tailscale, SSH/sshd, Grok Bot, Claude CLI, Ollama, device-router, python/node processes, PowerShell sessions, or Teams.
- On NUC1 especially: the main Hermes gateway, Syncthing, Tailscale and Claude CLI stay untouched.
- Never purge the system standby list or disable Defender, Windows Search, or ASUS services.
- Stale SSH sessions: report count and MB to Boss/Retard; do not kill them yourself.
