param([ValidateSet('dispatcher','skills','templates','tools','all')][string]$Part = 'all')
# Deploys repo\tune\* to TEST locations only. Never touches live Hermes, live router or live queue.
$ErrorActionPreference = 'Stop'
$repo = 'C:\AI\shared\hermes-tuning\repo\tune'
$map = @{
  dispatcher = @{ src = "$repo\test-dispatcher"; dst = 'C:\AI\shared\hermes-tuning\test-dispatcher' }
  skills     = @{ src = "$repo\skills";          dst = 'C:\hermes\home\profiles\hermes-tune\skills\tuning' }
  templates  = @{ src = "$repo\templates";       dst = 'C:\AI\shared\hermes-tuning\templates' }
  tools      = @{ src = "$repo\tools";           dst = 'C:\AI\shared\hermes-tuning\tools' }
}
$allowed = @('C:\AI\shared\hermes-tuning\', 'C:\hermes\home\profiles\hermes-tune\')
$parts = if ($Part -eq 'all') { @('dispatcher','skills','templates','tools') } else { @($Part) }
foreach ($p in $parts) {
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
