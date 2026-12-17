# nightly-curator.ps1 - PROPOSED live schedule script (Acer, 05:30 PT daily).
# NOT scheduled yet. Applied only at merge.
# Run by hand: powershell -NoProfile -ExecutionPolicy Bypass -File nightly-curator.ps1
# [R1-B B3/B6] Production flip = config.json "live_roots_enabled": true (+ the live skills root
# as -SkillsRoot default at merge). Extra pass-through params exist so the same script can be
# rehearsed against a temp COPY of a live skills folder with a temp state/inbox/backups dirs.
param(
    [string]$SkillsRoot = "C:\hermes\home\profiles\hermes-tune\skills\tuning",
    [string]$Python = "C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe",
    [string]$Curator = "C:\AI\shared\hermes-tuning\tools-B\skill_curator\curator.py",
    [string]$LogDir = "C:\AI\shared\hermes-tuning\b\curator\logs",
    [string]$Config = "",
    [string]$Inbox = "",
    [string]$State = "",
    [string]$Backups = "",
    [string]$Reports = "",
    [string]$Mirror = "",
    [switch]$NoMirror,
    [switch]$DryRun,
    [switch]$ForceWorse,
    [switch]$NoLlm
)
$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $Curator)) { Write-Error "curator not found: $Curator"; exit 2 }
if (-not (Test-Path -LiteralPath $SkillsRoot)) { Write-Error "skills root not found: $SkillsRoot"; exit 2 }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$log = Join-Path $LogDir ("curator-" + (Get-Date -Format "yyyy-MM-dd") + ".log")
$pyArgs = @()
$pyArgs += @($Curator, "--skills-root", $SkillsRoot)
if ($Config)   { $pyArgs += @("--config", $Config) }
if ($Inbox)    { $pyArgs += @("--inbox", $Inbox) }
if ($State)    { $pyArgs += @("--state", $State) }
if ($Backups)  { $pyArgs += @("--backups", $Backups) }
if ($Reports)  { $pyArgs += @("--reports", $Reports) }
if ($Mirror)   { $pyArgs += @("--mirror", $Mirror) }
if ($NoMirror) { $pyArgs += @("--no-mirror") }
if ($DryRun)   { $pyArgs += @("--dry-run") }
if ($ForceWorse) { $pyArgs += @("--force-worse") }
if ($NoLlm)    { $pyArgs += @("--no-llm") }
("[{0}] start curator skills-root={1} config={2} live_roots_enabled_flip_required" -f (Get-Date -Format o), $SkillsRoot, $Config) | Out-File -Append -Encoding utf8 $log
$out = & $Python @pyArgs 2>&1 | Out-String
$rc = $LASTEXITCODE
$out | Out-File -Append -Encoding utf8 $log
("[{0}] exit {1}" -f (Get-Date -Format o), $rc) | Out-File -Append -Encoding utf8 $log
exit $rc
