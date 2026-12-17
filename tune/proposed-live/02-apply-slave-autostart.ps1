# 02-apply-slave-autostart.ps1
# RUN ON NUC AT MERGE TIME. NOT run by the A4 review job.
# Backs up C:\hermes\home\gateway-service\hermes-slave-autostart.ps1, writes the hardened
# version (process-aware guard + log line), and validates its syntax.
$ErrorActionPreference = 'Stop'
$target = 'C:\hermes\home\gateway-service\hermes-slave-autostart.ps1'
$bak = $target + '.bak-20261216'
if (-not (Test-Path -LiteralPath $bak)) { Copy-Item -LiteralPath $target -Destination $bak }
Write-Output ("backup: " + $bak)

$new = @'
# Hermes's slave autostart (user-level): isolated web server for profile hermes-slave on 100.87.220.115:9121.
# Original Dec 16 2026 (Retard); hardened per [A4] review proposal 02: process-aware guard + log line.
$ErrorActionPreference = 'Stop'
$env:HERMES_HOME = 'C:\hermes\home'
$log = 'C:\hermes\home\logs\autostart-slave.log'
function Write-Log([string]$m) {
  try { Add-Content -LiteralPath $log -Value ((Get-Date -Format 'yyyy-MM-dd HH:mm:ss') + ' ' + $m) -Encoding UTF8 } catch { }
}
Start-Sleep -Seconds 35
try {
  $me = Get-CimInstance Win32_Process -Filter "Name='hermes.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match '-p\s+hermes-slave' -and $_.CommandLine -match '\bserve\b' }
  $port = Get-NetTCPConnection -State Listen -LocalPort 9121 -ErrorAction SilentlyContinue
  if ($me -or $port) {
    Write-Log ("skip: hermes-slave already up (procs=" + @($me).Count + ", port9121=" + [bool]$port + ")")
  } else {
    $exe = Join-Path $env:LOCALAPPDATA 'Microsoft\WindowsApps\NousResearchInc.HermesAgent_sznbd6dv1j3v4\hermes.exe'
    if (-not (Test-Path -LiteralPath $exe)) { Write-Log ("ERROR: hermes.exe alias missing at " + $exe); exit 1 }
    Start-Process -FilePath $exe -ArgumentList '-p','hermes-slave','serve','--isolated','--host','100.87.220.115','--port','9121','--skip-build' -WindowStyle Hidden
    Write-Log "started hermes-slave serve on 100.87.220.115:9121"
  }
} catch { Write-Log ("ERROR: " + $_.Exception.Message) }
'@

$null = [scriptblock]::Create($new)
Set-Content -LiteralPath $target -Value $new -Encoding UTF8
$check = [scriptblock]::Create((Get-Content -LiteralPath $target -Raw))
Write-Output ("written: " + $target + " (" + (Get-Item -LiteralPath $target).Length + " bytes, syntax ok)")
