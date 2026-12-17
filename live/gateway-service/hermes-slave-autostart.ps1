# Hermes's slave autostart (user-level): dedicated isolated web server for profile hermes-slave on 100.87.220.115:9121.
# Created Dec 16 2026 by Retard. Does not touch the main gateway on 9120.
$env:HERMES_HOME = 'C:\hermes\home'
Start-Sleep -Seconds 35
$up = Get-NetTCPConnection -State Listen -LocalPort 9121 -EA SilentlyContinue
if (-not $up) {
  $exe = 'C:\Users\skyla\AppData\Local\Microsoft\WindowsApps\NousResearchInc.HermesAgent_sznbd6dv1j3v4\hermes.exe'
  Start-Process -FilePath $exe -ArgumentList '-p','hermes-slave','serve','--isolated','--host','100.87.220.115','--port','9121','--skip-build' -WindowStyle Hidden
}
