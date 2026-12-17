# Cleanup fixes 1-8 — read-only review (Dec 16 2026)

- Job: `20261216-213349-batchA-4-cleanup-fixes-review__a1` (BATCH A4, test copy, tag `[A4]`)
- Reviewer: Hermes (profile hermes-tune), READ-ONLY: nothing live was changed by this review.
- Baseline ("before"): `C:\AI\shared\hermes-tuning\backups\20261216-fixall` (config snapshots taken 17:04-17:50 PT; fix edits landed 18:45-19:18 PT).
- Live evidence collected: 2026-12-16 21:40-22:10 PT. NUC read locally; Scar and Acer read over `ssh -o BatchMode=yes -o ConnectTimeout=10 <scar|acer> powershell -NoProfile -EncodedCommand <base64>` using only Get-Content / Test-Path / Get-ScheduledTask / Get-ItemProperty / Get-Process / registry reads.
- Secrets: no `.env` or auth content was read. `.env` files were reduced to key NAMES only. Values that look like tokens/keys are not quoted here.

## Verdict summary

| # | Fix | Verdict | One-line reason |
|---|-----|---------|-----------------|
| 1 | Acer reboot block | PASS | WU cannot auto-install/reboot tonight (AUOptions=2, NoAutoReboot=1, active hours 17-11, 5 Acer tasks Disabled); NOT a formal pause, one OEM task stays Ready 02:37 -> proposal 01 |
| 2 | Hwiki on all 7 agents | PASS | hwiki.json + provider hwiki on all 7; warnings only at 17:50/17:55, none after the 18:45 fix; post-fix live session pending |
| 3 | Slave autostart after NUC restart | PASS | Startup VBS -> hermes-slave-autostart.ps1 -> `-p hermes-slave serve --isolated --host 100.87.220.115 --port 9121`, pid 16552 listening; port guard present -> optional proposal 02 |
| 4 | Cost-footer usage task | PASS | HermesOpenKodoUsageRefresh Ready, PT5M, result 0, usage-openkodo.json fresh (<5 min) on NUC, Scar, Acer |
| 5 | Skill Curator every 24 h | PASS | `interval_hours: 24`, `enabled: true`, `.curator_state` paused=false on all profiles; HARD profiles' last run is Dec 14 (gateway parked) — recheck after next HARD session |
| 6 | Router fallback removed | PASS | chain openkodo -> opencode_go -> commandcode, `fallback: {}`, `fallback_on_empty: false`, no Nebius/uncensored values, reloaded in all 3 logs |
| 7 | Opus out of dispatcher | PASS | config `mode: hermes-self, pass_score: 9, min_loops: 5`; `review()` calls only `self_review()`; dead Opus functions (lines 821/858) remain uncalled |
| 8 | Slave keys | PASS | all provider keys and all env names referenced by the slave config/plugins are present; 20 names missing vs default are not referenced |

---

## 1. Acer reboot block — PASS

Backup comparison (`backups\20261216-fixall`):
- `reg-policy-WindowsUpdate.reg`: only `[WindowsUpdate\AU] NoAutoRebootWithLoggedOnUsers=1`.
- `reg-UX-Settings.reg`: `ActiveHoursStart=8`, `ActiveHoursEnd=17`, `UxOption=0`, plus 4 zero values.
- `task-*.xml`: 5 exports — AcerUpdIA, AcerUpdSmall, AcerWin11Upgrade4am, AcerWuScan, AcerWuSmall.

Live Acer (SSH, `reg query` / `Get-ItemProperty` / `Get-ScheduledTask` / `Get-Service` / `Get-WinEvent`):
```
HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate: SetActiveHours=1  ActiveHoursStart=17  ActiveHoursEnd=11
HKLM\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU: NoAutoRebootWithLoggedOnUsers=1  AUOptions=2  NoAutoUpdate=0
HKLM\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings: ActiveHoursStart=17  ActiveHoursEnd=11  SmartActiveHoursState=0  UxOption=0 (other values 0)
HKLM\SOFTWARE\Microsoft\WindowsUpdate\UpdatePolicy\Settings: PausedQualityStatus=0  PausedFeatureStatus=0
wuauserv: Stopped, StartType=Manual
WU RebootRequired=False   CBS RebootPending=True   LastBootUpTime=12/16/2026 12:26:39   explorer.exe count=1
WU client events (last 8): 12/16/2026 14:41 Store-app installs only (e.g. Microsoft.GamingApp, MICROSOFT.WINDOWSALARMS); no restart events
Tasks:
  \AcerUpdIA             Disabled
  \AcerUpdSmall          Disabled
  \AcerWin11Upgrade4am   Disabled (was already Disabled in backup)
  \AcerWuScan            Disabled
  \AcerWuSmall           Disabled
  \AcerCMUpdateTask2.1.20072  Ready  next=12/17/2026 02:37:54  daily  ->  "C:\Program Files (x86)\Acer\Amundsen\2.1.20072\AWC.exe" /task
```

What changed vs backup: active hours moved from 08-17 to 17-11 and written both as policy (`SetActiveHours=1`) and in UX\Settings; `AUOptions=2` (notify before download) and `NoAutoUpdate=0` added under `...\AU`; 4 of the 5 Acer tasks turned off (`task-AcerWin11Upgrade4am.xml` already had `<Enabled>false</Enabled>` in the backup, the other 4 XML exports carry no Enabled=false). `NoAutoRebootWithLoggedOnUsers=1` was already there.

Does it block a reboot tonight? WU: yes. No WU restart is pending (`WU RebootRequired=False`), downloads need approval (`AUOptions=2`), 21:5x PT is inside the 17:00-11:00 active-hours window, auto-restart is blocked while skyla is logged on (`NoAutoRebootWithLoggedOnUsers=1`, explorer running), wuauserv is stopped, and the 5 Acer update/scan tasks are Disabled.

Risks:
- It is NOT a Windows Update pause: `PausedQualityStatus=0`, `UxOption=0`, no Pause files. The block is policy + active hours rather than a hard pause, so it expires after 11:00 PT tomorrow and depends on the interactive session being logged on for the NoAutoReboot value.
- `CBS RebootPending=True` — a servicing operation (not WU) is already waiting for a reboot; nothing schedules it, but any reboot would apply it.
- `AcerCMUpdateTask2.1.20072` (Acer Care Center, `"C:\Program Files (x86)\Acer\Amundsen\2.1.20072\AWC.exe" /task`, last ran 12/16 17:07:13 result 0, daily 02:37:54, next run 12/17 02:37:54) is NOT in the disabled list, so it will run tonight. It is an OEM updater, not Windows Update, but its behaviour (silent driver install / reboot prompt) was not verified.
- Other Acer tasks left Ready (none is Windows Update / Acer update): Edge Update (next 22:44 and 23:14), Google Updater (22:12), Office C2R (00:08, 04:15), NVIDIA driver/profile checks (next 12:25), AcerNetworkOptimizerStart (no next run), Software Update Application `ListCheck.exe` (no next run, last 12:36).

Suggested change: `tune/proposed-live/01-acer-disable-cmupdate-task.md` (+ `.ps1`, run on Acer at merge time).

---

## 2. Hwiki on all 7 agents plus HARD profiles — PASS

Command: YAML-parse `config.yaml`, read `hwiki.json`, `Select-String 'hwiki.*unavailable'` over `logs\*.log`, `Test-Path` the wiki folder (local on NUC, SSH on laptops).

```
NUC  default (C:\hermes\home)                 hwiki.json 69 B 18:45  wiki_path=C:\Users\skyla\Documents\HermesVault\07-WIKI  memory={provider: hwiki, write_approval: false}
NUC  HARD (profiles\HARD)                     hwiki.json 69 B 18:45  same    memory={provider: hwiki, write_approval: false}
NUC  hermes-slave (profiles\hermes-slave)     hwiki.json 69 B 18:45  same    memory={provider: hwiki, write_approval: false}
Scar default / HARD                           hwiki.json present    wiki_path=...\HermesVault\07-WIKI   memory={provider: hwiki, write_approval: false}
Acer default / HARD                           hwiki.json present    wiki_path=...\HermesVault\07-WIKI   memory={provider: hwiki, write_approval: false}
```
Backup (17:04-17:50): NUC default, NUC hermes-slave, Scar default, Acer default were already `provider: hwiki`; NUC HARD, Scar HARD, Acer HARD were `provider: claude-mem`. So the fix = 3 HARD providers switched to hwiki + `hwiki.json` created on all 7 at 18:45 (the two 17:50/17:55 warnings happened because hwiki was already selected while `hwiki.json` did not exist yet).

Log scan for `hwiki.*unavailable` (warning text: "Memory provider 'hwiki' is selected but reports unavailable - external memory is disabled for this session"):
```
NUC hermes-slave   1 event  17:50:54  agent.log + errors.log                  [before fix]
Scar default       1 event  17:55:27  agent.log, errors.log, gateway-stdio.log [before fix]
NUC default        0        NUC HARD 0        Acer default 0        Acer HARD 0
```
No warning appears at or after the 18:45 change.

Wiki folder exists: NUC yes; Scar `Test-Path=True` (12 items); Acer `Test-Path=True` (12 items).

Real-session check: no live-profile session has started since the fix — NUC default gateway has been in a `Reconnecting local ... no adapter yet` loop (attempt 56 at 21:59:48) and hermes-slave was restarted at 19:08 with no inbound message after that; Scar/Acer `agent.log` last `Memory provider` lines are the 17:55 warning and a 15:33 `claude-mem` line. The only post-fix session in any log is this test session on `hermes-tune`: `2026-12-16 21:47:00` and `21:52:23` → `Memory provider 'hwiki' activated` (wiki `99-TUNE-TEST\wiki`), i.e. the same plugin with a valid `hwiki.json`.

Risks / open item: the live profiles have not yet produced a post-fix session, so "no hwiki unavailable warning" is proven only by absence of any log line after the fix plus the tune session. First thing to check after the next live session: `grep -i "hwiki" logs\agent.log | tail`.

---

## 3. Hermes's slave autostart after a NUC restart — PASS

```
Startup\Hermes_slave_autostart.vbs:
  CreateObject("WScript.Shell").Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File C:\hermes\home\gateway-service\hermes-slave-autostart.ps1", 0, False
hermes-slave-autostart.ps1 (793 B, verbatim):
  # Hermes's slave autostart (user-level): dedicated isolated web server for profile hermes-slave on 100.87.220.115:9121.
  # Created Dec 16 2026 by Retard. Does not touch the main gateway on 9120.
  $env:HERMES_HOME = 'C:\hermes\home'
  Start-Sleep -Seconds 35
  $up = Get-NetTCPConnection -State Listen -LocalPort 9121 -EA SilentlyContinue
  if (-not $up) {
    $exe = 'C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\NousResearchInc.HermesAgent_sznbd6dv1j3v4\hermes.exe'
    Start-Process -FilePath $exe -ArgumentList '-p','hermes-slave','serve','--isolated','--host','100.87.220.115','--port','9121','--skip-build' -WindowStyle Hidden
  }
Get-CimInstance Win32_Process -Filter 'ProcessId=16552': hermes.exe -p hermes-slave serve --isolated ... (CreationDate 12/16/2026 19:08:21)
netstat: 100.87.220.115:9121 LISTENING pid 16552
WindowsApps alias: C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\NousResearchInc.HermesAgent_sznbd6dv1j3v4\hermes.exe is a 0-byte app-execution alias (12/15 20:08); Get-AppxPackage InstallLocation = C:\Program Files\WindowsApps\NousResearchInc.HermesAgent_2026.8340.2061.0_x64__sznbd6dv1j3v4 (app\resources\agent-payload\bin\hermes.exe present)
Scheduled tasks matching Hermes*: only HermesOpenKodoUsageRefresh + HermesOpenCodeUsageRefresh (no second slave starter)
```
Profile `-p hermes-slave` matches the `profiles\hermes-slave` config (webapp port 9121, host 100.87.220.115). Not tested by a restart (brief forbids it).

Risks: the guard only tests "something is listening on 9121", not that the listener is hermes-slave; a failed start leaves no trace in any log (script has no logging); Startup folder means user-logon only with a 35 s delay. The exe alias path is the standard per-package MS Store alias (stable name, symlink retargets on update), so the Store-update risk is low.

Suggested change (optional hardening): `tune/proposed-live/02-slave-autostart-harden.md`.

---

## 4. Footer usage task (OpenKodo 5h / Week / Month) — PASS

```
NUC  \HermesOpenKodoUsageRefresh  Ready  rep=PT5M + AtLogon  StartWhenAvailable=True  limit=PT3M
     last=12/16/2026 21:46:41  next=21:51:40  result=0
     action=wscript.exe //B //Nologo "C:\hermes\home\plugins\cost-footer\refresh-openkodo-usage.vbs"  (-> python.exe refresh-openkodo-usage.py)
     usage-openkodo.json mtime 21:46:41 at check, 201 B (202 B after the 21:56 run): {"h5":1.57,"d7":8.66,"plan":8.44,"plan_name":"Pro", ...}
Scar \HermesOpenKodoUsageRefresh  Ready  rep=PT5M  last=21:44:18  result=0 ; usage-openkodo.json mtime 21:44:19 (HARD copy same) h5=1.62 d7=8.69 plan=8.45
Acer \HermesOpenKodoUsageRefresh  Ready  rep=PT5M  last=21:43:58  result=0 ; usage-openkodo.json mtime 21:43:59 (HARD copy same) h5=1.61 d7=8.68 plan=8.44
Backups had usage-openkodo.json on nuc/scar/acer (199/201/202 B at 17:47/17:55/15:33)
```
All three tasks are Ready, run every 5 minutes, last result 0, and each output file was < 5 minutes old at check time. The usage files on all 3 machines carry the same resets (`resets_5h_at 2026-12-17T09:17:39Z`, `resets_7d_at 2026-12-23T18:17:39Z`, `period_end 2027-01-16T18:17:39Z`).

Observation (outside fix 4, not a failure): the OpenCode-Go usage task differs per machine — NUC `HermesOpenCodeUsageRefresh` Ready (repetition 15 min: last run 22:02:35 result 0, next 22:17:34), Scar's is Disabled (last run 12/15 21:29), Acer has none. The cost-footer also polls OpenCode Go live itself (`OPENCODE_POLL_S=120`, `OPENCODE_LIVE_MAX_AGE_S=1800`), so the stale `usage-opencode.json` on the laptops is low impact.

---

## 5. Skill Curator every 24 h, enabled, not paused — PASS

YAML-parsed `curator` block, live vs backup:
```
NUC default / HARD / hermes-slave, Scar default / HARD, Acer default / HARD:
  live:   {interval_hours: 24, enabled: true, consolidate: false}
  backup: {enabled: true, consolidate: false}          <- interval_hours was missing, the fix added it (diff "174a175")
hermes-tune (test): {interval_hours: 24, enabled: false, consolidate: false}   <- stays disabled by design
```
`skills\.curator_state` (curator state lives under `<profile>\skills\`):
```
NUC/Scar/Acer default:  paused=false  last_run_at=2026-12-17T01:08:59.054707+00:00 (= 17:08:59 PT)  run_count=2
NUC/Scar/Acer HARD:     paused=false  last_run_at=2026-12-14T17:01:09.718150+00:00 (= 09:01 PT Dec 14)  run_count=1
hermes-tune:            paused=false  last_run_at=2026-12-17T01:08:59  run_count=2   (curator disabled in config)
```
The state files are unchanged by the fix on NUC (diff vs backup = 0 bytes; only mtime 18:52-18:53) and the `last_run_at` / `run_count` values are identical on Scar and Acer too (C:\hermes\home is Syncthing-synced, so the state cannot be attributed per machine). "Not paused" was already true; the fix was the 24 h interval.

Risks / open item: the HARD profiles have not actually run the curator since Dec 14 09:01 PT: `profiles\HARD\gateway.parked` exists (since 15:25) so the HARD gateway never starts the hook, and NUC `logs\curator\` holds only the `20261214-170109` report (the `20261217-010859` report path in state is not on disk). Expect HARD curation to fire at the next HARD session/gateway start; re-check `last_run_at` then.

---

## 6. Router fallback removed — PASS

YAML-parsed `router.yaml` for default / HARD / hermes-slave on all 3 machines (7 files; hermes-tune is byte-identical to NUC default):

| file | chain | fallback | fallback_enabled | fallback_on_empty | providers | uncensored/nebius values |
|------|-------|----------|------------------|-------------------|-----------|--------------------------|
| NUC default / HARD / slave, hermes-tune | openkodo, opencode_go, commandcode | `{}` | false | false | openkodo, commandcode, opencode_go | 0 |
| Scar default / HARD | same | `{}` | false | false | same | 0 |
| Acer default / HARD | same | `{}` | false | false | same | 0 |

All also have `rotation_mode: off`, `error_to_next_provider: true`, `split_ratio_goat: 0.7`, openkodo `max_concurrent: 13`, guards 85/90. A recursive scan of the loaded YAML for `uncensored|nebius|abliterat` found 0 hits in values (only in comments describing the removal). Backup files had a `fallback` block pointing at the uncensored model host and `fallback_on_empty: true`; live has neither.

Reload proof (plugin hot-reload): NUC `refusal-router.log` 19:02:05, 19:04:16, 19:09:59, 20:45:15 → `loaded ... chain=['openkodo', 'opencode_go', 'commandcode'], rotation_mode=off`; Scar 18:45:32 & 19:09:08; Acer 18:45:14 & 19:07:50 (same chain/rotation).

Risks (cosmetic only): the 4 laptop copies have 2 comment lines each with non-ASCII mojibake bullets (the `·` separators came out as `Â·`-style bytes) from the PowerShell edit; the three NUC `config.yaml` files got a UTF-8 BOM (PyYAML still loads the first key as `model`). Neither affects behaviour; no change needed.

---

## 7. Opus out of the dispatcher — PASS

```
C:\AI\device-router\config.json (mtime 19:03:58), "review" block lines 43-49:
  {"enabled": true, "pass_score": 9, "max_loops": 2, "mode": "hermes-self", "min_loops": 5}
Backup nuc\dispatcher\config.json: pass_score 8, claude_cmd ...\claude.exe, claude_model "opus", gemini_cmd null, timeout_s 900
dispatcher.py: 1074 lines, mtime 19:03:58
  def review() lines 934-978: docstring "Self-review gate: no Opus / Claude / box reviewer is called. Pass needs self-score >= pass_score (9).";
    calls only self.self_review(); no subprocess / claude / box call; logs "waiting for Hermes self-score in result.md (Opus review removed)"
  AST scan: external_review referenced 0 times, apply_review 0 times (only their def lines 821 and 858; test_guards.py:56,62,146 still calls apply_review as a unit test)
  stale leftovers: line 802 comment "# ---- Opus review gate"; dead methods at 821-891
Process: pythonw.exe pid 12616, CreationDate 12/16/2026 19:04:42 (after the 19:03:58 files)
dispatcher.log: "2026-12-16 19:04:42 dispatcher started pid=12616"; no REVIEW lines after restart
Old log lines from the pre-restart process: 14:44:53 and 14:45:18 `REVIEW ... by opus-box: 7/10` / `6/10 -> queued (fix loop 2, ...)`, 14:56:24 `REVIEW opus unavailable ... rc=1 Not logged in`
```

Risks: `external_review()` and `apply_review()` (about 70 lines) plus `# ---- Opus review gate` remain as dead code, and `test_guards.py` still calls `apply_review` as a unit test, so it should only be removed together with that test in a planned cleanup. Until then nothing calls the Claude/Opus path: `review()` = `self_review()` only, highest self-score gate `pass_score: 9`, minimum loops 5.

---

## 8. Slave keys — PASS

Key NAMES only (values never read):

```
profiles\hermes-slave\.env (7): OPENKODO_API_KEY, OPENCODE_GO_API_KEY, COMMANDCODE_API_KEY, WIKI_PATH, OBSIDIAN_VAULT_PATH, GITHUB_TOKEN, MCP_ARTEX_API_KEY
Needed by slave config:
  router.yaml key_env         -> OPENKODO_API_KEY, OPENCODE_GO_API_KEY, COMMANDCODE_API_KEY
  config providers.openkodo   -> key_env: OPENKODO_API_KEY
  config mcp_servers headers  -> ${GITHUB_TOKEN}, ${MCP_ARTEX_API_KEY}
  enabled plugins env reads   -> COMMANDCODE_API_KEY, OPENCODE_GO_API_KEY, OPENKODO_API_KEY (+ HERMES_HOME set by autostart)
Missing names vs the default .env (27 names): OPENAI_API_KEY, GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET, ANTHROPIC_API_KEY, XAI_API_KEY,
  GOOGLE_API_KEY, SLACK_BOT_TOKEN, SLACK_ALLOWED_USERS, SLACK_APP_TOKEN, SLACK_API_HUMAN_USERS, SLACK_ALLOW_BOTS,
  RETARD_WEBHOOK_URL, RETARD_WEBHOOK_SECRET, LM_API_KEY, LM_BASE_URL, LOCAL_HOME_CHANNEL, LOCAL_HOME_CHANNEL_THREAD_ID,
  OU_API_KEY, SLACK_HOME_CHANNEL, SLACK_HOME_CHANNEL_THREAD_ID
```
None of the 20 missing names occurs in the slave `config.yaml` (count 0 each): the slave has `platforms.slack.enabled: false`, no xai/openai/anthropic/google/lm/ou provider, and no retard webhook. `extra in slave`: none. So the provider keys for OpenKodo, OpenCode Go and GOAT/CommandCode are all present and no referenced name is missing.

---

## Reproduce (read-only one-liners; the exact scripts and raw outputs used are in the job root `evidence\` folder, copies of `work\`)

1. Acer: `ssh -o BatchMode=yes acer "powershell -NoProfile -Command Get-ItemProperty 'HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate','HKLM:\SOFTWARE\Policies\Microsoft\Windows\WindowsUpdate\AU','HKLM:\SOFTWARE\Microsoft\WindowsUpdate\UX\Settings','HKLM:\SOFTWARE\Microsoft\WindowsUpdate\UpdatePolicy\Settings' | fl; Get-Service wuauserv | fl Status,StartType; Get-ScheduledTask -TaskName 'Acer*' | ft TaskName,State; Get-ScheduledTask -TaskName 'AcerCMUpdateTask2.1.20072' | Get-ScheduledTaskInfo"`
2. NUC: `powershell -NoProfile -Command "Get-Content C:\hermes\home\hwiki.json; Select-String -Path C:\hermes\home\config.yaml,C:\hermes\home\profiles\HARD\config.yaml,C:\hermes\home\profiles\hermes-slave\config.yaml -Pattern 'provider:'; Select-String -Path C:\hermes\home\logs\*.log,C:\hermes\home\profiles\HARD\logs\*.log,C:\hermes\home\profiles\hermes-slave\logs\*.log -Pattern 'hwiki.*unavailable'"` (same on Scar/Acer with `ssh`)
3. NUC: `powershell -NoProfile -Command "Get-Content C:\hermes\home\gateway-service\hermes-slave-autostart.ps1; Get-NetTCPConnection -State Listen -LocalPort 9121 | ft LocalAddress,LocalPort,OwningProcess; Get-CimInstance Win32_Process -Filter 'ProcessId=16552' | fl CommandLine,CreationDate; Get-ChildItem 'C:\Users\skyla\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Startup\Hermes*' | ft Name,Length"`
4. NUC: `powershell -NoProfile -Command "Get-ScheduledTask -TaskName HermesOpenKodoUsageRefresh | Get-ScheduledTaskInfo | fl LastRunTime,LastTaskResult,NextRunTime; (Get-Item C:\hermes\home\plugins\cost-footer\usage-openkodo.json).LastWriteTime; Get-Content C:\hermes\home\plugins\cost-footer\usage-openkodo.json -Raw"`; laptops: `ssh scar 'schtasks /query /tn HermesOpenKodoUsageRefresh /fo list'` (or `Get-ScheduledTaskInfo`)
5. NUC: `powershell -NoProfile -Command "Select-String -Path C:\hermes\home\config.yaml,C:\hermes\home\profiles\HARD\config.yaml,C:\hermes\home\profiles\hermes-slave\config.yaml -Pattern 'curator:' -Context 0,3; Get-Content C:\hermes\home\skills\.curator_state -Raw; Get-Content C:\hermes\home\profiles\HARD\skills\.curator_state -Raw"`
6. each machine: `powershell -NoProfile -Command "Select-String -Path C:\hermes\home\plugins\refusal-router\router.yaml -Pattern 'chain|fallback|rotation_mode|nebius|uncensored|split_ratio_goat'; Get-Content C:\hermes\home\plugins\refusal-router\refusal-router.log -Tail 12"`
7. NUC: `powershell -NoProfile -Command "Get-Content C:\AI\device-router\config.json | Select-String '\"review\"' -Context 0,7; Select-String -Path C:\AI\device-router\dispatcher.py -Pattern 'def review|def self_review|def external_review|def apply_review'; Get-Content C:\AI\device-router\dispatcher.log -Tail 5; Get-CimInstance Win32_Process -Filter 'Name=\"pythonw.exe\"' | fl ProcessId,CreationDate,CommandLine"`
8. NUC: `powershell -NoProfile -Command "(Get-Content C:\hermes\home\.env,C:\hermes\home\profiles\hermes-slave\.env | ForEach-Object { ($_ -split '=',2)[0] })"` then compare the two name lists (never print values).

## Test profile hermes-tune

- `memory.provider: hwiki`, `hwiki.json` → `C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST\wiki` (set 19:18), curator `{interval_hours: 24, enabled: false}` (never enable curator/cron/Slack on the test profile), `router.yaml` byte-identical to the fixed NUC default, `.env` has the 3 provider key names.
- A semantic diff of `hermes-tune\config.yaml` vs live NUC default shows only the intended profile differences: `curator.enabled` false, `gateway.standalone` true, `platforms.slack.enabled` false with its home_channel removed, `webapp.port` 9122 / `public_url` `http://100.87.220.115:9122`. No hermes-tune file change was needed, so none was applied.

## Cross-cutting observations (not part of the 8 fixes)

- NUC default gateway keeps logging `Reconnecting local (attempt N) ... no adapter yet, next retry in 300s` (15:39:38 attempt 181; 21:59:48 attempt 56 — the counter started over after a gateway restart) and `Nous auth keepalive requires re-login: No access token found for Nous Portal login` at 21:50:34. Worth a look; unrelated to the 8 fixes.
- HARD profile on NUC is parked (`profiles\HARD\gateway.parked`, 15:25), which explains the Dec 14 HARD curator state and the absence of post-fix HARD log lines.
- Fix edits left a UTF-8 BOM on the three NUC `config.yaml` files and non-ASCII mojibake bullets in 2 comment lines per file in the four laptop `router.yaml` files; both harmless.

## Proposed live changes (apply only at merge time; not run by this job)

1. `tune/proposed-live/01-acer-disable-cmupdate-task.md` + `01-acer-disable-cmupdate-task.ps1` — Acer: disable `AcerCMUpdateTask2.1.20072` (runs tonight 02:37:54) after exporting its XML.
2. `tune/proposed-live/02-slave-autostart-harden.md` + `02-apply-slave-autostart.ps1` — NUC: process-aware guard + log line for `hermes-slave-autostart.ps1`.
