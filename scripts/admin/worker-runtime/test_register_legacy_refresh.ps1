<#
.SYNOPSIS
Regression test for Register-WorkerStartupTasks.ps1: a pre-existing elevated (Highest) task that has
the SAME name as one of the new Limited tasks (HermesGateway / HermesWorkerStartup) must be refreshed
to Limited and left ENABLED by -Apply, not disabled after registration.

.DESCRIPTION
Register-WorkerStartupTasks.ps1 disables legacy Highest tasks whose actions launch worker.py,
worker-startup.ps1 or Hermes_Gateway. Before this fix it collected those legacy entries before
registering, registered the new Limited tasks with -Force (which reuses the same task name and
replaces the old definition), and then disabled every collected name in the same run. A host that
already had an old Highest HermesGateway (or HermesWorkerStartup) task ended with the freshly
refreshed Limited task disabled, so neither the gateway nor the worker ever started at logon.

The test cannot create real RunLevel Highest tasks without elevation, so it runs the real
Register-WorkerStartupTasks.ps1 in a child PowerShell session where Get-ScheduledTask,
Register-ScheduledTask, Disable-ScheduledTask and the New-ScheduledTask* helpers are replaced by
an in-memory task store that records every register/disable call to an event log. The script file
itself is not modified.

Run:
    powershell -NoProfile -ExecutionPolicy Bypass -File scripts/admin/worker-runtime/test_register_legacy_refresh.ps1
Exit: 0 pass, 1 fail.
#>
param([switch]$Keep)

$ErrorActionPreference = 'Stop'
$here = $PSScriptRoot
$reg = Join-Path $here 'Register-WorkerStartupTasks.ps1'
$runtimeSrc = Join-Path $here 'Start-WorkerRuntime.ps1'

$baseTmp = if ($env:TMPDIR) { $env:TMPDIR } else { [IO.Path]::GetTempPath() }
$tmp = Join-Path $baseTmp ('reglegacy-' + [guid]::NewGuid().ToString('n'))
$router = Join-Path $tmp 'router'
$homeDir = Join-Path $tmp 'home'
$gwDir = Join-Path $homeDir 'gateway-service'
New-Item -ItemType Directory -Path $router -Force | Out-Null
New-Item -ItemType Directory -Path $gwDir -Force | Out-Null
Set-Content -LiteralPath (Join-Path $gwDir 'Hermes_Gateway.vbs') -Value "' stub gateway launcher" -Encoding ASCII
$seedPath = Join-Path $tmp 'seed.json'
$eventsPath = Join-Path $tmp 'events.json'
$runnerPath = Join-Path $tmp 'runner.ps1'

$seed = @(
  [ordered]@{
    TaskName = 'HermesGateway'; RunLevel = 'Highest'; State = 'Ready'
    Actions = @([ordered]@{ Execute = 'wscript.exe'; Arguments = '//B //Nologo C:\old\Hermes_Gateway.vbs' })
  },
  [ordered]@{
    TaskName = 'HermesWorkerStartup'; RunLevel = 'Highest'; State = 'Ready'
    Actions = @([ordered]@{ Execute = 'powershell.exe'; Arguments = '-NoProfile -File C:\old\worker-startup.ps1 -Mode Start' })
  },
  [ordered]@{
    TaskName = 'OldHermesWorker'; RunLevel = 'Highest'; State = 'Ready'
    Actions = @([ordered]@{ Execute = 'python.exe'; Arguments = 'C:\old\worker.py' })
  },
  [ordered]@{
    TaskName = 'UnrelatedTask'; RunLevel = 'Highest'; State = 'Ready'
    Actions = @([ordered]@{ Execute = 'notepad.exe'; Arguments = 'C:\x.txt' })
  }
)
ConvertTo-Json -InputObject $seed -Depth 6 | Set-Content -LiteralPath $seedPath -Encoding UTF8

$runner = @'
$ErrorActionPreference = 'Stop'
$seed = Get-Content -Raw -LiteralPath '__SEED__' | ConvertFrom-Json
$global:store = New-Object System.Collections.ArrayList
foreach ($t in @($seed)) {
  [void]$global:store.Add([pscustomobject]@{
    TaskName = [string]$t.TaskName
    RunLevel = [string]$t.RunLevel
    State = [string]$t.State
    Actions = @($t.Actions | ForEach-Object { [pscustomobject]@{ Execute = [string]$_.Execute; Arguments = [string]$_.Arguments } })
  })
}
$global:events = New-Object System.Collections.ArrayList
function Add-Event {
  param([string]$op, [string]$name, [hashtable]$extra)
  $e = [ordered]@{ op = $op; name = $name }
  if ($extra) { foreach ($k in $extra.Keys) { $e[$k] = $extra[$k] } }
  [void]$global:events.Add([pscustomobject]$e)
  Add-Content -LiteralPath '__EVENTS__' -Value (([pscustomobject]$e) | ConvertTo-Json -Compress -Depth 6) -Encoding UTF8
}
function New-ScheduledTaskAction {
  [CmdletBinding()] param([string]$Execute, [string]$Argument, [string]$WorkingDirectory)
  [pscustomobject]@{ Execute = $Execute; Arguments = $Argument; WorkingDirectory = $WorkingDirectory }
}
function New-ScheduledTaskPrincipal {
  [CmdletBinding()] param([string]$UserId, [string]$LogonType, [string]$RunLevel)
  [pscustomobject]@{ UserId = $UserId; LogonType = $LogonType; RunLevel = $RunLevel }
}
function New-ScheduledTaskTrigger {
  [CmdletBinding()] param([switch]$AtLogOn)
  [pscustomobject]@{ AtLogOn = [bool]$AtLogOn }
}
function New-ScheduledTaskSettingsSet {
  [CmdletBinding()] param([switch]$AllowStartIfOnBatteries, [switch]$DontStopIfGoingOnBatteries, [switch]$StartWhenAvailable)
  [pscustomobject]@{ AllowStartIfOnBatteries = [bool]$AllowStartIfOnBatteries }
}
function Get-ScheduledTask {
  [CmdletBinding()] param([string]$TaskName)
  $list = @($global:store)
  if ($PSBoundParameters.ContainsKey('TaskName')) { $list = @($list | Where-Object { $_.TaskName -eq $TaskName }) }
  foreach ($t in $list) {
    [pscustomobject]@{
      TaskName = $t.TaskName
      Principal = [pscustomobject]@{ RunLevel = $t.RunLevel }
      Actions = @($t.Actions | ForEach-Object { [pscustomobject]@{ Execute = [string]$_.Execute; Arguments = [string]$_.Arguments } })
    }
  }
}
function Register-ScheduledTask {
  [CmdletBinding()] param([string]$TaskName, $Action, $Principal, $Trigger, $Settings, [switch]$Force)
  $existing = @($global:store | Where-Object { $_.TaskName -eq $TaskName })
  $prior = $null
  if ($existing.Count -gt 0) {
    $prior = [ordered]@{ runLevel = [string]$existing[0].RunLevel; state = [string]$existing[0].State }
    [void]$global:store.Remove($existing[0])
  }
  $acts = @()
  foreach ($a in @($Action)) { $acts += [pscustomobject]@{ Execute = [string]$a.Execute; Arguments = [string]$a.Arguments } }
  [void]$global:store.Add([pscustomobject]@{ TaskName = $TaskName; RunLevel = [string]$Principal.RunLevel; State = 'Ready'; Actions = $acts })
  $extra = @{ runLevel = [string]$Principal.RunLevel; existed = ($prior -ne $null) }
  if ($prior) { $extra['priorRunLevel'] = $prior.runLevel; $extra['priorState'] = $prior.state }
  Add-Event 'register' $TaskName $extra
}
function Disable-ScheduledTask {
  [CmdletBinding()] param([string]$TaskName)
  $t = @($global:store | Where-Object { $_.TaskName -eq $TaskName })
  if ($t.Count -eq 0) { throw "no such task: $TaskName" }
  $t[0].State = 'Disabled'
  Add-Event 'disable' $TaskName @{ runLevel = [string]$t[0].RunLevel }
}
& '__REG__' -Apply -RouterDir '__ROUTER__' -HermesHome '__HOME__' -WorkerStartupSource '__SRC__' -Json
'@
$repl = @{
  '__SEED__' = $seedPath; '__EVENTS__' = $eventsPath;
  '__REG__' = $reg; '__ROUTER__' = $router; '__HOME__' = $homeDir; '__SRC__' = $runtimeSrc
}
foreach ($k in $repl.Keys) { $runner = $runner.Replace($k, $repl[$k]) }
Set-Content -LiteralPath $runnerPath -Value $runner -Encoding UTF8

$stdoutPath = Join-Path $tmp 'stdout.txt'
$stderrPath = Join-Path $tmp 'stderr.txt'
$proc = Start-Process -FilePath 'powershell.exe' -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $runnerPath) -NoNewWindow -Wait -PassThru -RedirectStandardOutput $stdoutPath -RedirectStandardError $stderrPath
$stdout = if (Test-Path -LiteralPath $stdoutPath) { Get-Content -LiteralPath $stdoutPath -Raw } else { '' }
$stderr = if (Test-Path -LiteralPath $stderrPath) { Get-Content -LiteralPath $stderrPath -Raw } else { '' }

$failures = New-Object System.Collections.ArrayList
function Check($cond, $msg) {
  if ($cond) { Write-Output ("PASS: " + $msg) }
  else { [void]$failures.Add($msg); Write-Output ("FAIL: " + $msg) }
}

if ($proc.ExitCode -ne 0) {
  Write-Output ("FAIL: register script exited " + $proc.ExitCode)
  Write-Output ("STDOUT: " + $stdout)
  Write-Output ("STDERR: " + $stderr)
  [void]$failures.Add("exit code")
}
$events = @()
if (Test-Path -LiteralPath $eventsPath) {
  # One JSON event per line (JSONL) so Windows PowerShell ConvertFrom-Json never has to unwrap
  # a JSON array.
  $events = @(Get-Content -LiteralPath $eventsPath | Where-Object { $_.Trim() } | ForEach-Object { $_ | ConvertFrom-Json })
}
$regs = @($events | Where-Object { $_.op -eq 'register' })
$disables = @($events | Where-Object { $_.op -eq 'disable' } | ForEach-Object { $_.name })

$gwReg = @($regs | Where-Object { $_.name -eq 'HermesGateway' })
$wkReg = @($regs | Where-Object { $_.name -eq 'HermesWorkerStartup' })
Check ($gwReg.Count -eq 1) "HermesGateway was re-registered once"
Check ($wkReg.Count -eq 1) "HermesWorkerStartup was re-registered once"
if ($gwReg.Count -eq 1) {
  Check ($gwReg[0].runLevel -eq 'Limited') "HermesGateway refreshed to RunLevel Limited"
  Check ([bool]$gwReg[0].existed -and $gwReg[0].priorRunLevel -eq 'Highest') "HermesGateway replaced an existing Highest task"
}
if ($wkReg.Count -eq 1) {
  Check ($wkReg[0].runLevel -eq 'Limited') "HermesWorkerStartup refreshed to RunLevel Limited"
  Check ([bool]$wkReg[0].existed -and $wkReg[0].priorRunLevel -eq 'Highest') "HermesWorkerStartup replaced an existing Highest task"
}
Check ($disables -notcontains 'HermesGateway') "HermesGateway was NOT disabled after being refreshed"
Check ($disables -notcontains 'HermesWorkerStartup') "HermesWorkerStartup was NOT disabled after being refreshed"
Check ($disables -contains 'OldHermesWorker') "unrelated legacy Highest task OldHermesWorker WAS disabled"
Check ($disables -notcontains 'UnrelatedTask') "non-matching Highest task UnrelatedTask was not touched"

# Replay events on top of the seeded task store to get the final state of every task.
$state = @{}
foreach ($s in $seed) { $state[$s.TaskName] = @{ runLevel = [string]$s.RunLevel; state = [string]$s.State } }
foreach ($e in $events) {
  if ($e.op -eq 'register') { $state[$e.name] = @{ runLevel = [string]$e.runLevel; state = 'Ready' } }
  elseif ($e.op -eq 'disable' -and $state.ContainsKey($e.name)) { $state[$e.name].state = 'Disabled' }
}
Check ($state.ContainsKey('HermesGateway') -and $state['HermesGateway'].runLevel -eq 'Limited' -and $state['HermesGateway'].state -eq 'Ready') "final HermesGateway is Limited and enabled"
Check ($state.ContainsKey('HermesWorkerStartup') -and $state['HermesWorkerStartup'].runLevel -eq 'Limited' -and $state['HermesWorkerStartup'].state -eq 'Ready') "final HermesWorkerStartup is Limited and enabled"
Check ($state.ContainsKey('OldHermesWorker') -and $state['OldHermesWorker'].state -eq 'Disabled') "final OldHermesWorker is disabled"

if ($stdout -match '\{') {
  $jsonText = $stdout.Substring($stdout.IndexOf('{'))
  $plan = $null
  try { $plan = $jsonText | ConvertFrom-Json } catch {}
  if ($plan) {
    Check ($plan.ok -eq $true) "plan reports ok=true"
    $legacyNames = @($plan.legacyElevatedTasks | ForEach-Object { $_.name })
    Check ($legacyNames -notcontains 'HermesGateway' -and $legacyNames -notcontains 'HermesWorkerStartup') "plan legacyElevatedTasks excludes the refreshed task names"
    Check ($legacyNames -contains 'OldHermesWorker') "plan legacyElevatedTasks still lists OldHermesWorker"
    $disabledPlan = @($plan.disabled)
    Check ($disabledPlan -notcontains 'HermesGateway' -and $disabledPlan -notcontains 'HermesWorkerStartup') "plan disabled list excludes the refreshed task names"
    Check ($disabledPlan -contains 'OldHermesWorker') "plan disabled list contains OldHermesWorker"
  } else {
    [void]$failures.Add("plan JSON not parseable")
    Write-Output "FAIL: plan JSON not parseable"
  }
} else {
  [void]$failures.Add("no JSON plan on stdout")
  Write-Output "FAIL: no JSON plan on stdout"
}

if (-not $Keep) { Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue }
if ($failures.Count -gt 0) {
  Write-Output ("RESULT: FAIL (" + $failures.Count + " failed checks)")
  exit 1
}
Write-Output "RESULT: PASS"
exit 0
