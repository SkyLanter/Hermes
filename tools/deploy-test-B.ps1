param([ValidateSet('skills','tools','config','vault','memory','all')][string]$Part = 'all')
# Batch B: deploys repo-B\tune\* to TEST locations only. Never touches live Hermes, live router, live queue or other vault folders.
$ErrorActionPreference = 'Stop'
$repo = 'C:\AI\shared\hermes-tuning\repo-B\tune'
$map = @{
  skills = @{ src = "$repo\skills";     dst = 'C:\hermes\home\profiles\hermes-tune\skills\tuning' }
  tools  = @{ src = "$repo\tools-b";    dst = 'C:\AI\shared\hermes-tuning\tools-B' }
  config = @{ src = "$repo\config-b";   dst = 'C:\AI\shared\hermes-tuning\b\config' }
  vault  = @{ src = "$repo\vault-test"; dst = 'C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST' }
}
$allowed = @('C:\AI\shared\hermes-tuning\', 'C:\hermes\home\profiles\hermes-tune\', 'C:\Users\skyla\Documents\HermesVault\99-TUNE-TEST')
$parts = if ($Part -eq 'all') { @('skills','tools','config','vault','memory') } else { @($Part) }
foreach ($p in $parts) {
  if ($p -eq 'memory') {
    $src = "$repo\profile-memories"; $dst = 'C:\hermes\home\profiles\hermes-tune\memories'
    if (-not (Test-Path $src)) { "skip memory (no $src)"; continue }
    $bk = 'C:\AI\shared\hermes-tuning\b\backups\memories-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
    New-Item -ItemType Directory -Force -Path $bk | Out-Null
    foreach ($f in 'MEMORY.md','USER.md') {
      if (Test-Path "$src\$f") {
        if (Test-Path "$dst\$f") { Copy-Item -LiteralPath "$dst\$f" -Destination "$bk\$f" -Force }
        Copy-Item -LiteralPath "$src\$f" -Destination "$dst\$f" -Force
      }
    }
    "deployed memory -> $dst (backup $bk)"; continue
  }
  $s = $map[$p].src; $d = $map[$p].dst
  if (-not ($allowed | Where-Object { $d.StartsWith($_, 'OrdinalIgnoreCase') })) { throw "refusing non-test target $d" }
  if (-not (Test-Path $s)) { "skip $p (no $s)"; continue }
  New-Item -ItemType Directory -Force -Path $d | Out-Null
  Get-ChildItem -LiteralPath $s -Recurse -File | Where-Object { $_.FullName -notmatch '\\(node_modules|__pycache__|\.pytest_cache)\\' } | ForEach-Object {
    $rel = $_.FullName.Substring($s.Length).TrimStart('\')
    $t = Join-Path $d $rel
    New-Item -ItemType Directory -Force -Path (Split-Path $t) | Out-Null
    Copy-Item -LiteralPath $_.FullName -Destination $t -Force
  }
  "deployed $p -> $d"
}
