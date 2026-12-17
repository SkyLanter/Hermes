# vault-cleanup.ps1 (PROPOSED LIVE - not applied in the test copy)
# Cleans the live Obsidian vault C:\Users\skyla\Documents\HermesVault after Boss approves the dry-run.
# -DryRun is the DEFAULT and the only mode allowed in the test copy:
#   counts node_modules/build/dist folders inside the live vault,
#   lists stale notes that would get a SUPERSEDED banner pointing at SYSTEM-MAP,
#   reports the duplicate skills mirror, and daily notes over 10 KB.
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File vault-cleanup.ps1 [-DryRun]
# Nothing is modified when -DryRun is given or when -Apply is missing.
param(
  [string]$Vault = 'C:\Users\skyla\Documents\HermesVault',
  [switch]$DryRun,
  [switch]$Apply
)
$ErrorActionPreference = 'Stop'
if (-not $Apply) { $DryRun = $true }
if ($Apply -and $DryRun) { throw 'choose either -DryRun (default) or -Apply, not both' }
if ($Apply) { throw 'Apply is disabled in this test copy: dry run only' }

$out = New-Object System.Collections.Generic.List[string]
function Say([string]$s) { $out.Add($s); Write-Output $s }

Say "vault-cleanup DRY RUN (read-only, nothing will be changed)"
Say "vault: $Vault"
Say "time:  $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
Say ""

# 1. heavy folders (node_modules / build / dist) anywhere in the vault
$heavyNames = @('node_modules', 'build', 'dist')
$heavy = New-Object System.Collections.Generic.List[object]
$topDirs = Get-ChildItem -LiteralPath $Vault -Directory -Force | Where-Object { $_.Name -ne '.obsidian' }
foreach ($td in $topDirs) {
  $stack = New-Object System.Collections.Stack
  $stack.Push($td.FullName)
  while ($stack.Count -gt 0) {
    $cur = $stack.Pop()
    try { $kids = Get-ChildItem -LiteralPath $cur -Directory -Force -ErrorAction SilentlyContinue } catch { continue }
    foreach ($k in $kids) {
      if ($heavyNames -contains $k.Name) {
        $files = @(Get-ChildItem -LiteralPath $k.FullName -Recurse -File -Force -ErrorAction SilentlyContinue)
        $bytes = ($files | Measure-Object -Property Length -Sum).Sum
        if (-not $bytes) { $bytes = 0 }
        $heavy.Add([pscustomobject]@{ Path = $k.FullName.Substring($Vault.Length).TrimStart('\'); Files = $files.Count; MB = [math]::Round($bytes / 1MB, 1) })
      } else {
        $stack.Push($k.FullName)
      }
    }
  }
}
Say "== 1. heavy folders (node_modules / build / dist) =="
Say ("count: {0} folder(s), {1} file(s), {2} MB total" -f $heavy.Count, (($heavy | Measure-Object -Property Files -Sum).Sum), [math]::Round((($heavy | Measure-Object -Property MB -Sum).Sum), 1))
foreach ($h in ($heavy | Sort-Object Path)) {
  Say ("  {0}  ({1} files, {2} MB)  -> would be excluded from sync/backup, not deleted" -f $h.Path, $h.Files, $h.MB)
}
Say ""

# 2. stale notes that would get a SUPERSEDED banner pointing at SYSTEM-MAP
$stalePatterns = @(
  @{ Label = 'round-robin routing'; Rx = 'round[\s-]*robin' },
  @{ Label = 'Nebius as default/option'; Rx = 'nebius' },
  @{ Label = 'laptops have no gateway'; Rx = 'laptops? (have|has) no gateway' },
  @{ Label = 'uncensored model option'; Rx = 'uncensored' }
)
$systemMap = Join-Path $Vault '06-SYSTEM\SYSTEM-MAP.md'
if (-not (Test-Path -LiteralPath $systemMap)) { $systemMap = '06-SYSTEM\SYSTEM-MAP.md (to be deployed at merge)' }
$stale = New-Object System.Collections.Generic.List[object]
$skipNames = @('node_modules', '.obsidian', '.batchC14', '99-TUNE-TEST', 'tmp')
$mdFiles = New-Object System.Collections.Generic.List[System.IO.FileInfo]
$stack2 = New-Object System.Collections.Stack
$stack2.Push($Vault)
while ($stack2.Count -gt 0) {
  $cur = $stack2.Pop()
  try { $kids = Get-ChildItem -LiteralPath $cur -Directory -Force -ErrorAction SilentlyContinue } catch { continue }
  foreach ($k in $kids) { if ($skipNames -notcontains $k.Name) { $stack2.Push($k.FullName) } }
  try { $fs = Get-ChildItem -LiteralPath $cur -File -Filter '*.md' -Force -ErrorAction SilentlyContinue } catch { continue }
  foreach ($f in $fs) { $mdFiles.Add($f) }
}
foreach ($f in $mdFiles) {
  $text = ''
  try { $text = [System.IO.File]::ReadAllText($f.FullName) } catch { continue }
  $hits = @()
  foreach ($p in $stalePatterns) { if ($text -match $p.Rx) { $hits += $p.Label } }
  if ($hits.Count -gt 0) {
    $stale.Add([pscustomobject]@{ Path = $f.FullName.Substring($Vault.Length).TrimStart('\'); Hits = ($hits -join '; ') })
  }
}
Say "== 2. stale notes (would get a SUPERSEDED banner pointing at $systemMap) =="
Say ("scanned {0} markdown files; stale: {1}" -f $mdFiles.Count, $stale.Count)
foreach ($s in ($stale | Sort-Object Path)) { Say ("  {0}  [{1}]" -f $s.Path, $s.Hits) }
Say ""

# 3. duplicate skills mirror (vault copy of the profile skills)
$mirror = Join-Path $Vault '06-SYSTEM\skills'
Say "== 3. duplicate skills mirror =="
if (Test-Path -LiteralPath $mirror) {
  $mirrorMd = @(Get-ChildItem -LiteralPath $mirror -Recurse -File -Filter 'SKILL.md' -ErrorAction SilentlyContinue)
  $profSkill = 'C:\hermes\home\skills'
  $profMd = @()
  if (Test-Path -LiteralPath $profSkill) { $profMd = @(Get-ChildItem -LiteralPath $profSkill -Recurse -File -Filter 'SKILL.md' -ErrorAction SilentlyContinue) }
  Say ("mirror: 06-SYSTEM\skills  ({0} SKILL.md files)" -f $mirrorMd.Count)
  Say ("profile: {0}  ({1} SKILL.md files)" -f $profSkill, $profMd.Count)
  Say "verdict: duplicate copy of the profile skills; the profile copy is the source of truth -> mirror can be archived at merge"
  $top = @(Get-ChildItem -LiteralPath $mirror -Directory -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name)
  Say ("mirror top folders: {0}" -f ($top -join ', '))
} else { Say "mirror 06-SYSTEM\skills: not present" }
Say ""

# 4. daily notes over 10 KB
$dailyDir = Join-Path $Vault '01-DAILY'
Say "== 4. daily notes over 10 KB =="
if (Test-Path -LiteralPath $dailyDir) {
  $bigDaily = @(Get-ChildItem -LiteralPath $dailyDir -File -Filter '*.md' -ErrorAction SilentlyContinue | Where-Object { $_.Length -gt 10240 } | Sort-Object Length -Descending)
  Say ("count: {0} (of {1} daily notes)" -f $bigDaily.Count, @(Get-ChildItem -LiteralPath $dailyDir -File -Filter '*.md' -ErrorAction SilentlyContinue).Count)
  foreach ($d in $bigDaily) { Say ("  {0}  ({1:N1} KB)  -> split old entries into archive notes" -f $d.Name, ($d.Length / 1KB)) }
} else { Say "01-DAILY: not present" }
Say ""
Say "DRY RUN complete: 0 changes made."
