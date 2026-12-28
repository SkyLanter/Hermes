<#
.SYNOPSIS
Register (or preview) the non-elevated worker startup tasks: gateway service + worker runtime supervisor.

.DESCRIPTION
Creates two At-Logon scheduled tasks with RunLevel Limited (never Highest):
  HermesGateway         - SINGLE owner of gateway launch at logon: runs the Hermes gateway service
                          launcher (vbs/exe) as the normal user
  HermesWorkerStartup   - runs worker-startup.ps1 -Mode Start -SkipGatewayStart, which checks readiness
                          and repairs ONLY the intake non-elevated (never elevated, never clears a live
                          lock). It skips gateway start because HermesGateway owns it, so the two logon
                          tasks cannot race on gateway.pid / gateway.lock.
                          worker-startup.ps1 is a copy of this repo's Start-WorkerRuntime.ps1 (made by
                          -Apply from -WorkerStartupSource, which defaults to Start-WorkerRuntime.ps1
                          next to this script). That file's param block declares -SkipGatewayStart and
                          handles -Mode Start, so the registered command line is valid for it.
Do not install the startup VBS in the Startup folder: the two Limited tasks above are the only logon
launchers (a third launcher would race with them).
Also finds legacy elevated (Highest) tasks that launch worker.py or the gateway and disables them
when -Apply is given (disable only, nothing is deleted). A legacy Highest task whose name is the
same as one of the new Limited tasks (HermesGateway, HermesWorkerStartup) is not treated as legacy:
it is refreshed in place to Limited by Register-ScheduledTask -Force and stays enabled. Anything
registered in the same run is never disabled afterwards.

Without -Apply this only prints the plan (JSON with -Json). Nothing on the machine is changed.

Exit: 0 ok, 1 error.
#>
param(
  [string]$RouterDir = 'C:\AI\device-router',
  [string]$HermesHome = 'C:\hermes\home',
  [string]$PythonExe = 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe',
  [string]$WorkerStartupSource = '',
  [string]$TaskPrefix = 'Hermes',
  [switch]$Apply,
  [switch]$Json
)

$ErrorActionPreference = 'Stop'

$runtimeSource = $WorkerStartupSource
if (-not $runtimeSource) { $runtimeSource = Join-Path $PSScriptRoot 'Start-WorkerRuntime.ps1' }
$runtimeTarget = Join-Path $RouterDir 'worker-startup.ps1'
$vbs = Join-Path $env:LOCALAPPDATA 'hermes\gateway-service\Hermes_Gateway.vbs'
if (-not (Test-Path -LiteralPath $vbs)) { $vbs = Join-Path $HermesHome 'gateway-service\Hermes_Gateway.vbs' }

$tasks = @(
  @{
    name = "${TaskPrefix}WorkerStartup";
    exe = 'powershell.exe';
    args = "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runtimeTarget`" -Mode Start -SkipGatewayStart -Json";
    principal = @{ userId = $env:USERNAME; logonType = 'Interactive'; runLevel = 'Limited' }
  },
  @{
    name = "${TaskPrefix}Gateway";
    exe = 'wscript.exe';
    args = "//B //Nologo `"$vbs`"";
    principal = @{ userId = $env:USERNAME; logonType = 'Interactive'; runLevel = 'Limited' }
  }
)

$taskNames = @($tasks | ForEach-Object { $_.name })
$legacy = @()
try {
  $all = Get-ScheduledTask -ErrorAction SilentlyContinue
  foreach ($t in $all) {
    $acts = ($t.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join ' '
    if ($acts -match '(worker\.py|worker-startup\.ps1|Hermes_Gateway)' -and [string]$t.Principal.RunLevel -eq 'Highest') {
      # Same-named tasks are refreshed to Limited by Register-ScheduledTask -Force below, not
      # disabled: they are the tasks this script owns, so keep them out of the legacy disable list.
      if ($taskNames -contains [string]$t.TaskName) { continue }
      $legacy += [pscustomobject]@{ name = $t.TaskName; runLevel = [string]$t.Principal.RunLevel; actions = $acts }
    }
  }
} catch {}

$plan = @{
  apply = [bool]$Apply; routerDir = $RouterDir; hermesHome = $HermesHome;
  runtimeSource = $runtimeSource; runtimeTarget = $runtimeTarget;
  gatewayOwner = "${TaskPrefix}Gateway";
  tasks = $tasks; legacyElevatedTasks = $legacy
}

if ($Apply) {
  if (-not (Test-Path -LiteralPath $runtimeSource)) { throw "runtime supervisor missing: $runtimeSource" }
  if (-not (Test-Path -LiteralPath $RouterDir)) { New-Item -ItemType Directory -Path $RouterDir -Force | Out-Null }
  if ([IO.Path]::GetFullPath($runtimeSource) -ne [IO.Path]::GetFullPath($runtimeTarget)) {
    Copy-Item -LiteralPath $runtimeSource -Destination $runtimeTarget -Force
  }
  # worker-startup.ps1 is now a byte copy of Start-WorkerRuntime.ps1, so confirm it declares the
  # switches the HermesWorkerStartup task passes (the task fails on an unknown parameter).
  $runtimeText = Get-Content -LiteralPath $runtimeTarget -Raw
  foreach ($sw in @('SkipGatewayStart', "'Check', 'Repair', 'Start'")) {
    if ($runtimeText -notmatch [regex]::Escape($sw)) { throw "runtime script missing expected parameter $sw : $runtimeTarget" }
  }
  $registered = @()
  foreach ($t in $tasks) {
    if ($t.name -like '*Gateway' -and -not (Test-Path -LiteralPath $vbs)) {
      $plan['warning'] = "gateway launcher not found, Gateway task skipped: $vbs"
      continue
    }
    $action = New-ScheduledTaskAction -Execute $t.exe -Argument $t.args -WorkingDirectory $(if ($t.name -like '*Gateway') { $HermesHome } else { $RouterDir })
    $principal = New-ScheduledTaskPrincipal -UserId $t.principal.userId -LogonType $t.principal.logonType -RunLevel $t.principal.runLevel
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable
    Register-ScheduledTask -TaskName $t.name -Action $action -Principal $principal -Trigger $trigger -Settings $settings -Force | Out-Null
    $registered += [string]$t.name
  }
  foreach ($old in $legacy) {
    # Never disable a task that was just (re)registered in this run, including a same-named task
    # that was refreshed from Highest to Limited: it must stay enabled so logon startup works.
    if ($registered -contains [string]$old.name) { continue }
    if ($taskNames -contains [string]$old.name) { continue }
    try { Disable-ScheduledTask -TaskName $old.name -ErrorAction Stop | Out-Null; $plan['disabled'] = @($plan['disabled']) + $old.name } catch {}
  }
  $plan['ok'] = $true
} else {
  $plan['ok'] = $true
}

if ($Json) { $plan | ConvertTo-Json -Depth 8 }
else {
  Write-Output ("plan: " + (($tasks | ForEach-Object { "$($_.name) [$($_.principal.runLevel)]" }) -join ', '))
  Write-Output ("legacy elevated tasks: " + $(if ($legacy.Count) { ($legacy | ForEach-Object { $_.name }) -join ', ' } else { 'none' }))
  if (-not $Apply) { Write-Output 'dry-run: pass -Apply to register tasks and disable legacy elevated ones' }
}
exit 0
