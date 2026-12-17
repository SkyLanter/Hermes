# sync-live-mirror.ps1 - refresh the read-only mirror of the LIVE Hermes setup inside this repo and commit.
# Never writes to live locations. Never copies secret files (.env, auth.json, *key*, credentials).
param([string]$Message = "")
$ErrorActionPreference = 'Continue'
$git = 'C:\hermes\home\tools\git-2.56.1+1-win32-x64\cmd\git.exe'
$R = Split-Path -Parent $MyInvocation.MyCommand.Path
$H = 'C:\hermes\home'
$exDirs = @('.git','sessions','logs','cache','__pycache__','.curator_backups','node_modules','.hub','.locks','audio_cache','image_cache','credentials','.secrets')
$exFiles = @('.env','.env.*','auth.json','*key*','*token*','*secret*','*.pem','*.log','*.lock','*.db','*.db-*','*.sqlite','*.pyc','.skills_prompt_snapshot.json')
function Mir($src, $dst, [string[]]$extraXd = @(), [switch]$Purge) {
  if (-not (Test-Path $src)) { "  missing source $src"; return }
  New-Item -ItemType Directory -Force $dst | Out-Null
  $mode = if ($Purge) { '/MIR' } else { '/E' }
  $a = @($src, $dst, $mode, '/COPY:DAT', '/DCOPY:T', '/R:1', '/W:1', '/NFL', '/NDL', '/NJH', '/NJS', '/NP', '/XD') + $exDirs + $extraXd + @('/XF') + $exFiles
  & robocopy @a | Out-Null
  if ($LASTEXITCODE -ge 8) { "  robocopy error $LASTEXITCODE for $src" }
}
# default profile (Retarded Hermes) top-level config files
$D = Join-Path $R 'live\hermes-home'
New-Item -ItemType Directory -Force $D | Out-Null
foreach ($f in 'config.yaml','SOUL.md','hwiki.json','profile.yaml','LESSONS.md') { if (Test-Path "$H\$f") { Copy-Item "$H\$f" "$D\$f" -Force } }
Mir "$H\memories" "$D\memories" @() -Purge
Mir "$H\skills" "$D\skills" @() -Purge
Mir "$H\plugins" "$D\plugins" @('.stversions') -Purge
Mir "$H\cron" "$D\cron" @() 
if (Test-Path "$H\cron\jobs.json") { Copy-Item "$H\cron\jobs.json" "$D\cron\jobs.json" -Force }
# named profiles: configs, memory, profile skills/plugins (minus secrets)
foreach ($p in Get-ChildItem "$H\profiles" -Directory -Force -EA SilentlyContinue) {
  $PD = Join-Path $R ("live\profiles\" + $p.Name)
  New-Item -ItemType Directory -Force $PD | Out-Null
  foreach ($f in 'config.yaml','SOUL.md','hwiki.json','profile.yaml','gateway.parked') { if (Test-Path "$($p.FullName)\$f") { Copy-Item "$($p.FullName)\$f" "$PD\$f" -Force } }
  Mir "$($p.FullName)\memories" "$PD\memories" @() -Purge
  Mir "$($p.FullName)\skills" "$PD\skills" @() -Purge
  Mir "$($p.FullName)\plugins" "$PD\plugins" @('.stversions') -Purge
}
# device router (dispatcher, worker, configs) - no logs/state/pid
$DR = Join-Path $R 'live\device-router'
New-Item -ItemType Directory -Force $DR | Out-Null
Get-ChildItem 'C:\AI\device-router' -File -Force | Where-Object { $_.Name -match '\.(py|json|ps1|yaml|yml|md|txt)$' -and $_.Name -notmatch 'state|heartbeat|status|\.log$|\.pid$|key|secret|token' } | ForEach-Object { Copy-Item $_.FullName "$DR\$($_.Name)" -Force }
# job templates / pipeline docs / runner scripts
$JT = Join-Path $R 'live\job-templates'
New-Item -ItemType Directory -Force $JT | Out-Null
foreach ($f in 'C:\AI\shared\jobs\game-pipeline.md','C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md','C:\hermes\home\jobs\parallel-runner.ps1','C:\hermes\home\jobs\LOCK-PROTOCOL.txt','C:\hermes\home\jobs\slack-watch.ps1') { if (Test-Path $f) { Copy-Item $f $JT -Force } }
Get-ChildItem 'C:\AI\shared\hermes-tuning\bundle' -Recurse -File -EA SilentlyContinue | Where-Object { $_.Name -match 'template|brief' } | ForEach-Object { Copy-Item $_.FullName $JT -Force }
# gateway autostart scripts (reference only)
$GS = Join-Path $R 'live\gateway-service'
New-Item -ItemType Directory -Force $GS | Out-Null
Get-ChildItem "$H\gateway-service" -File -Force -EA SilentlyContinue | Where-Object { $_.Name -match '\.(ps1|vbs|cmd)$' } | ForEach-Object { Copy-Item $_.FullName $GS -Force }

Set-Location $R
# redact dashboard sign-in secret/hash in mirrored configs (mirror copies only)
foreach ($cf in Get-ChildItem (Join-Path $R 'live') -Recurse -File -Filter config.yaml) {
  $t = [IO.File]::ReadAllText($cf.FullName)
  $t2 = [regex]::Replace($t, '(?m)^(\s*(?:secret|password_hash)\s*:\s*).+$', '$1<redacted>')
  if ($t2 -ne $t) { [IO.File]::WriteAllText($cf.FullName, $t2, (New-Object Text.UTF8Encoding($false))) }
}
& $git add -A 2>&1 | Out-Null
$changed = & $git status --porcelain
if ($changed) {
  if (-not $Message) { $Message = "sync-live " + (Get-Date -Format 'yyyy-MM-dd HH:mm') + " PT" }
  & $git -c user.name='Retard (tuning)' -c user.email='tuning@local' commit -q -m $Message 2>&1
  "committed: $Message"
} else { "no changes" }
& $git log --oneline -n 5