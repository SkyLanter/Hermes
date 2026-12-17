# nightly-curator.ps1 - PROPOSED live schedule script (Acer, 05:30 PT daily).
# NOT scheduled yet. Applied only at merge.
# Run by hand: powershell -NoProfile -ExecutionPolicy Bypass -File nightly-curator.ps1
param(
    [string]$SkillsRoot = "C:\hermes\home\profiles\hermes-tune\skills\tuning",
    [string]$Python = "C:\Users\skyla\AppData\Local\Programs\Python\Python314\python.exe",
    [string]$Curator = "C:\AI\shared\hermes-tuning\tools-B\skill_curator\curator.py",
    [string]$LogDir = "C:\AI\shared\hermes-tuning\b\curator\logs"
)
$ErrorActionPreference = "Stop"
if (-not (Test-Path -LiteralPath $Curator)) { Write-Error "curator not found: $Curator"; exit 2 }
if (-not (Test-Path -LiteralPath $SkillsRoot)) { Write-Error "skills root not found: $SkillsRoot"; exit 2 }
New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
$log = Join-Path $LogDir ("curator-" + (Get-Date -Format "yyyy-MM-dd") + ".log")
("[{0}] start curator skills-root={1}" -f (Get-Date -Format o), $SkillsRoot) | Out-File -Append -Encoding utf8 $log
$out = & $Python $Curator --skills-root $SkillsRoot 2>&1 | Out-String
$rc = $LASTEXITCODE
$out | Out-File -Append -Encoding utf8 $log
("[{0}] exit {1}" -f (Get-Date -Format o), $rc) | Out-File -Append -Encoding utf8 $log
exit $rc
