# Hermes NUC autostart (user-level): gateway + games/marketing runners + slack-watch. Created Dec 15 2026 by Retard.
$J = 'C:\hermes\home\jobs'
$env:HERMES_HOME = 'C:\hermes\home'
Start-Sleep -Seconds 20
$procs = Get-CimInstance Win32_Process
if (-not ($procs | Where-Object { $_.CommandLine -match 'gateway run' })) { Start-Process wscript.exe -ArgumentList 'C:\hermes\home\gateway-service\Hermes_Gateway_7f8abc43.vbs' -WindowStyle Hidden }
foreach ($q in 'games','marketing') {
  if (-not ($procs | Where-Object { $_.CommandLine -match 'parallel-runner\.ps1' -and $_.CommandLine -match "-Name\s+$q(\s|$)" })) {
    Start-Process powershell.exe -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File',"$J\parallel-runner.ps1",'-Name',$q -WindowStyle Hidden
  }
}
if (-not ($procs | Where-Object { $_.CommandLine -match 'slack-watch\.ps1' })) { Start-Process powershell.exe -ArgumentList '-NoProfile','-ExecutionPolicy','Bypass','-WindowStyle','Hidden','-File',"$J\slack-watch.ps1" -WindowStyle Hidden }