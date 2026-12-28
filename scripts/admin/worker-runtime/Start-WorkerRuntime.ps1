<#
.SYNOPSIS
Non-elevated startup, readiness check and unhealthy-gateway/intake recovery for a device-router worker host.

.DESCRIPTION
A worker host (NUC 2 / NUC 3) accepts dispatched work only when both are healthy:
  * Hermes gateway: gateway_state.json fresh and "running", pid alive, HTTP /api/status 200, pid NOT elevated
  * device-router worker intake: worker.pid alive (NOT elevated), heartbeat.json fresh, inbox present

Modes:
  Check  - report readiness only, never change anything (safe on a live host)
  Repair - only fix what is unhealthy (clear stale lock/pid files, restart non-elevated)
  Start  - check, then repair if needed (used by the logon startup task)

SkipGatewayStart:
  When passed, this script never stops, launches or edits the gateway (it only checks
  gateway status and repairs the intake), and it never removes or modifies gateway.lock.
  The HermesGateway logon task is the single owner of gateway launch, so worker startup
  passes -SkipGatewayStart and the two logon tasks cannot race on gateway.pid /
  gateway.lock. With -SkipGatewayStart the script still waits up to TimeoutSec for the
  externally owned gateway to become ready, then bases ok/exit on the worker alone and
  reports the gateway state in gateway_ready.

Installed name:
  Register-WorkerStartupTasks.ps1 -Apply copies this file to <RouterDir>\worker-startup.ps1,
  so the logon task command worker-startup.ps1 -Mode Start -SkipGatewayStart -Json runs
  this exact param block and switch.

Concurrency:
  Start/Repair take a per-router named mutex (Local\HermesWorkerRuntime-<hash of RouterDir>).
  If another instance holds it, the new one waits up to TimeoutSec for it, then re-checks
  readiness instead of launching a second gateway/worker.

Safety:
  * Refuses to run Start/Repair from an elevated token (exit 3, ELEVATED-REFUSED).
  * Never launches with -Verb RunAs / runas. Every child inherits this normal user token.
  * Never clears a lock or pid file whose owner pid is still alive.
  * A gateway.lock whose pid cannot be parsed is retried briefly, then reported as
    gateway_lock_pid_unreadable (unknown / possibly live) and never treated as stale.
  * An elevated target process is never killed or relaunched: repair reports
    stop_failed_elevated:<role>:<pid> and skips the launch. "stopped_unhealthy_*" is
    logged only after the process is confirmed gone.

Exit: 0 ready, 1 unhealthy after the run, 3 refused (elevated).
#>
param(
  [ValidateSet('Check', 'Repair', 'Start')]
  [string]$Mode = 'Check',
  [string]$RouterDir = 'C:\AI\device-router',
  [string]$HermesHome = 'C:\hermes\home',
  [string]$PythonExe = 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe',
  [string]$WorkerScript = '',
  [string[]]$WorkerScriptArgs = @(),
  [string]$GatewayLauncher = '',
  [string[]]$GatewayLauncherArgs = @(),
  [string]$GatewayUrl = '',
  [int]$GatewayPort = 9120,
  [int]$TimeoutSec = 25,
  [int]$StaleSec = 90,
  [int]$HttpTimeoutSec = 8,
  [switch]$SkipHttp,
  [switch]$SkipGatewayStart,
  [switch]$Json
)

$ErrorActionPreference = 'Stop'

if (-not ('Tok' -as [type])) {
  Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class Tok {
  [DllImport("kernel32.dll", SetLastError=true)] static extern IntPtr OpenProcess(uint access, bool inherit, int pid);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool OpenProcessToken(IntPtr proc, uint access, out IntPtr token);
  [DllImport("advapi32.dll", SetLastError=true)] static extern bool GetTokenInformation(IntPtr token, int infoClass, out uint info, int len, out int retLen);
  [DllImport("kernel32.dll")] static extern bool CloseHandle(IntPtr h);
  // 1 = elevated, 0 = normal user, -1 = could not read token
  public static int Elevation(int pid) {
    IntPtr h = OpenProcess(0x1000, false, pid);
    if (h == IntPtr.Zero) return -1;
    try {
      IntPtr t;
      if (!OpenProcessToken(h, 0x0008, out t)) return -1;
      try {
        uint v; int r;
        if (!GetTokenInformation(t, 20, out v, 4, out r)) return -1;
        return (int)v;
      } finally { CloseHandle(t); }
    } finally { CloseHandle(h); }
  }
}
"@
}

function Get-IsElevated {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  $p = New-Object Security.Principal.WindowsPrincipal($id)
  return $p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Get-PidAlive([int]$ProcessId) {
  if ($ProcessId -le 0) { return $false }
  try { return [bool](Get-Process -Id $ProcessId -ErrorAction Stop) } catch { return $false }
}

function Get-ProcessElevated([int]$ProcessId) {
  try {
    $e = [Tok]::Elevation($ProcessId)
    if ($e -eq 0) { return $false }
    if ($e -eq 1) { return $true }
  } catch {}
  return $null
}

function Read-JsonFile([string]$Path) {
  try {
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    return (Get-Content -LiteralPath $Path -Raw -ErrorAction Stop | ConvertFrom-Json)
  } catch { return $null }
}

function Get-FileAgeSeconds([string]$Path) {
  try {
    $m = (Get-Item -LiteralPath $Path -ErrorAction Stop).LastWriteTimeUtc
    return [math]::Round(((Get-Date).ToUniversalTime() - $m).TotalSeconds, 1)
  } catch { return $null }
}

function Test-GatewayHttp {
  if ($SkipHttp) { return @{ ok = $true; probed = $false; url = 'skipped' } }
  $urls = New-Object System.Collections.Generic.List[string]
  if ($GatewayUrl) {
    $urls.Add($GatewayUrl)
  } else {
    $urls.Add("http://127.0.0.1:$GatewayPort/api/status")
    $ts = 'C:\Program Files\Tailscale\tailscale.exe'
    if (Test-Path -LiteralPath $ts) {
      try {
        $ip = (& $ts ip -4 2>$null | Select-Object -First 1)
        if ($ip) {
          $ip = $ip.Trim()
          if ($ip -match '^\d+\.') { $urls.Add("http://${ip}:$GatewayPort/api/status") }
        }
      } catch {}
    }
  }
  foreach ($u in $urls) {
    try {
      $r = Invoke-WebRequest -Uri $u -UseBasicParsing -TimeoutSec $HttpTimeoutSec -ErrorAction Stop
      if ([int]$r.StatusCode -eq 200) { return @{ ok = $true; probed = $true; url = $u } }
    } catch {}
  }
  return @{ ok = $false; probed = $true; url = ($urls -join ',') }
}

function Get-GatewayStatus {
  param([switch]$SkipGatewayStart)
  $reasons = New-Object System.Collections.Generic.List[string]
  $statePath = Join-Path $HermesHome 'gateway_state.json'
  $pidPath = Join-Path $HermesHome 'gateway.pid'
  $lockPath = Join-Path $HermesHome 'gateway.lock'
  $state = Read-JsonFile $statePath
  $pidFile = Read-JsonFile $pidPath
  $procId = 0
  if ($state -and $state.pid) { try { $procId = [int]$state.pid } catch { $procId = 0 } }
  if (-not $procId -and $pidFile -and $pidFile.pid) { try { $procId = [int]$pidFile.pid } catch { $procId = 0 } }
  $alive = Get-PidAlive $procId
  $elevated = $null
  if ($procId -le 0) { $reasons.Add('gateway_no_pid') }
  elseif (-not $alive) { $reasons.Add("gateway_pid_dead:$procId") }
  else {
    $elevated = Get-ProcessElevated $procId
    if ($elevated -eq $true) { $reasons.Add("gateway_elevated:$procId") }
  }
  $age = $null
  if (-not $state) { $reasons.Add('gateway_state_missing') }
  else {
    $gs = [string]$state.gateway_state
    if ($gs.ToLower() -ne 'running') { $reasons.Add("gateway_state_not_running:$gs") }
    if (-not $state.updated_at) { $reasons.Add('gateway_state_no_timestamp') }
    else {
      try {
        $ut = [datetimeoffset]::Parse([string]$state.updated_at).UtcDateTime
        $age = [math]::Round(((Get-Date).ToUniversalTime() - $ut).TotalSeconds, 1)
        if ($age -gt $StaleSec) { $reasons.Add("gateway_state_stale:${age}s") }
      } catch { $reasons.Add('gateway_state_bad_timestamp') }
    }
  }
  $http = Test-GatewayHttp
  if ($http.probed -and -not $http.ok) { $reasons.Add('gateway_http_unreachable') }
  $staleLock = $null
  # Under -SkipGatewayStart gateway.lock is never touched at all: the HermesGateway logon
  # task is its single owner, so this script neither reads nor removes it.
  if (-not $SkipGatewayStart -and (Test-Path -LiteralPath $lockPath)) {
    # A lock whose pid cannot be parsed (partial write by a just-started gateway, empty
    # file, extra text) is retried briefly, then treated as unknown / possibly live and
    # reported as gateway_lock_pid_unreadable, never as stale.
    $lockPid = 0
    for ($attempt = 0; $attempt -lt 3; $attempt++) {
      $lockPid = 0
      if (Test-Path -LiteralPath $lockPath) {
        $lockData = Read-JsonFile $lockPath
        if ($lockData -and $lockData.pid) { try { $lockPid = [int]$lockData.pid } catch { $lockPid = 0 } }
        if ($lockPid -le 0) {
          try {
            $rawLock = Get-Content -LiteralPath $lockPath -Raw -ErrorAction Stop
            if ($rawLock -and $rawLock.Trim().Length -gt 0) { $lockPid = [int]$rawLock.Trim() }
          } catch { $lockPid = 0 }
        }
      }
      if ($lockPid -gt 0 -or -not (Test-Path -LiteralPath $lockPath)) { break }
      if ($attempt -lt 2) { Start-Sleep -Milliseconds 50 }
    }
    if ($lockPid -le 0) {
      if (Test-Path -LiteralPath $lockPath) { $reasons.Add('gateway_lock_pid_unreadable') }
    } elseif (-not (Get-PidAlive $lockPid)) {
      $staleLock = $lockPath
    }
  }
  return @{
    ok = ($reasons.Count -eq 0); reasons = @($reasons); pid = $procId; pid_alive = $alive;
    elevated = $elevated; state_age_s = $age; http = $http; stale_lock = $staleLock
  }
}

function Get-WorkerStatus {
  $reasons = New-Object System.Collections.Generic.List[string]
  $pidPath = Join-Path $RouterDir 'worker.pid'
  $hbPath = Join-Path $RouterDir 'heartbeat.json'
  $inboxPath = Join-Path $RouterDir 'inbox'
  $procId = 0
  if (-not (Test-Path -LiteralPath $pidPath)) { $reasons.Add('worker_no_pid') }
  else {
    $rawPid = [string](Get-Content -LiteralPath $pidPath -Raw -ErrorAction SilentlyContinue)
    try {
      $trimPid = $rawPid.Trim()
      if ($trimPid.StartsWith('{')) {
        $pj = $trimPid | ConvertFrom-Json
        $procId = [int]$pj.pid
      } else { $procId = [int]$trimPid }
    } catch { $procId = 0 }
    if ($procId -le 0) { $reasons.Add('worker_pid_unreadable') }
    elseif (-not (Get-PidAlive $procId)) { $reasons.Add("worker_pid_dead:$procId") }
  }
  $alive = Get-PidAlive $procId
  $elevated = $null
  if ($alive) {
    $elevated = Get-ProcessElevated $procId
    if ($elevated -eq $true) { $reasons.Add("worker_elevated:$procId") }
  }
  $stalePidfile = [bool]((Test-Path -LiteralPath $pidPath) -and -not $alive)
  $hbAge = $null
  if (-not (Test-Path -LiteralPath $hbPath)) { $reasons.Add('worker_heartbeat_missing') }
  else {
    $hbAge = Get-FileAgeSeconds $hbPath
    if ($hbAge -ne $null -and $hbAge -gt $StaleSec) { $reasons.Add("worker_heartbeat_stale:${hbAge}s") }
  }
  if (-not (Test-Path -LiteralPath $inboxPath -PathType Container)) { $reasons.Add('worker_inbox_missing') }
  return @{
    ok = ($reasons.Count -eq 0); reasons = @($reasons); pid = $procId; pid_alive = $alive;
    elevated = $elevated; heartbeat_age_s = $hbAge; stale_pidfile = $stalePidfile
  }
}

function Get-GatewayLaunch {
  if ($GatewayLauncher) { return @{ exe = $GatewayLauncher; args = @($GatewayLauncherArgs) } }
  $vbsCandidates = @(
    (Join-Path $env:LOCALAPPDATA 'hermes\gateway-service\Hermes_Gateway.vbs'),
    (Join-Path $HermesHome 'gateway-service\Hermes_Gateway.vbs')
  )
  foreach ($v in $vbsCandidates) {
    if ($v -and (Test-Path -LiteralPath $v)) {
      return @{ exe = 'wscript.exe'; args = @('//B', '//Nologo', $v) }
    }
  }
  $hermes = 'C:\hermes\payload\bin\hermes.exe'
  if (Test-Path -LiteralPath $hermes) { return @{ exe = $hermes; args = @('gateway', 'run') } }
  return $null
}

function Stop-OwnedProcess([int]$ProcessId) {
  # Returns $true only when the process is confirmed gone.
  if ($ProcessId -le 0) { return $true }
  if (-not (Get-PidAlive $ProcessId)) { return $true }
  try { Stop-Process -Id $ProcessId -Force -ErrorAction Stop } catch {}
  $deadline = (Get-Date).AddMilliseconds(4000)
  while ((Get-Date) -lt $deadline) {
    if (-not (Get-PidAlive $ProcessId)) { return $true }
    Start-Sleep -Milliseconds 200
  }
  return (-not (Get-PidAlive $ProcessId))
}

function Invoke-RuntimeRepair {
  # Repair plan + execution. Testable with mock status objects and start/stop scriptblocks.
  # Returns the list of action strings.
  param(
    $Gateway,
    $Worker,
    [bool]$SkipGatewayStart,
    [string]$RouterDir,
    [string]$HermesHome,
    [scriptblock]$StartGateway = $null,
    [scriptblock]$StartWorker = $null,
    [scriptblock]$StopProcess = $null
  )
  $actions = New-Object System.Collections.Generic.List[string]
  $doStartGateway = if ($StartGateway) { $StartGateway } else { ${function:Start-GatewayNonElevated} }
  $doStartWorker = if ($StartWorker) { $StartWorker } else { ${function:Start-WorkerNonElevated} }
  $doStop = if ($StopProcess) { $StopProcess } else { ${function:Stop-OwnedProcess} }

  # Under -SkipGatewayStart gateway.lock is never removed or modified (the single owner
  # is the HermesGateway logon task).
  if (-not $SkipGatewayStart -and $Gateway.stale_lock) {
    Remove-Item -LiteralPath $Gateway.stale_lock -Force -ErrorAction SilentlyContinue
    $actions.Add("removed_stale_lock:$($Gateway.stale_lock)")
  }
  if (-not $Gateway.ok) {
    if ($SkipGatewayStart) {
      $actions.Add('gateway_repair_skipped_external_owner')
    } else {
      $canStartGateway = $true
      if ($Gateway.pid -gt 0 -and $Gateway.pid_alive) {
        if ($Gateway.elevated -eq $true) {
          # A medium-integrity token cannot kill a high-integrity process: do not try,
          # do not relaunch a second copy, report a blocker instead.
          $actions.Add("stop_failed_elevated:gateway:$($Gateway.pid)")
          $canStartGateway = $false
        } else {
          $gone = [bool](& $doStop ([int]$Gateway.pid))
          if ($gone) {
            $actions.Add("stopped_unhealthy_gateway:$($Gateway.pid)")
          } else {
            $actions.Add("stop_failed:gateway:$($Gateway.pid)")
            $canStartGateway = $false
          }
        }
      }
      if ($canStartGateway) {
        $res = & $doStartGateway
        if ($res -and $res.started) { $actions.Add("started_gateway_non_elevated:pid=$($res.pid)") }
        else {
          $err = if ($res) { $res.error } else { 'unknown' }
          $actions.Add("start_gateway_failed:$err")
        }
      } else {
        $actions.Add('gateway_launch_skipped_process_alive')
      }
    }
  }
  if ($Worker.stale_pidfile) {
    Remove-Item -LiteralPath (Join-Path $RouterDir 'worker.pid') -Force -ErrorAction SilentlyContinue
    $actions.Add('removed_stale_worker_pid')
  }
  if (-not $Worker.ok) {
    $canStartWorker = $true
    if ($Worker.pid -gt 0 -and $Worker.pid_alive) {
      if ($Worker.elevated -eq $true) {
        $actions.Add("stop_failed_elevated:worker:$($Worker.pid)")
        $canStartWorker = $false
      } else {
        $gone = [bool](& $doStop ([int]$Worker.pid))
        if ($gone) {
          $actions.Add("stopped_unhealthy_worker:$($Worker.pid)")
        } else {
          $actions.Add("stop_failed:worker:$($Worker.pid)")
          $canStartWorker = $false
        }
      }
    }
    if ($canStartWorker) {
      $res = & $doStartWorker
      if ($res -and $res.started) { $actions.Add("started_worker_non_elevated:pid=$($res.pid)") }
      else {
        $err = if ($res) { $res.error } else { 'unknown' }
        $actions.Add("start_worker_failed:$err")
      }
    } else {
      $actions.Add('worker_launch_skipped_process_alive')
    }
  }
  return @($actions)
}

function ConvertTo-QuotedArgument([string]$Value) {
  # Windows CommandLineToArgvW quoting: wrap in double quotes when the value has
  # whitespace or a quote. Backslashes are only counted while scanning; they are
  # emitted when the next character is reached: 2n+1 before an embedded quote and
  # 2n before the closing quote (n = run length immediately before it).
  if ($null -eq $Value -or $Value.Length -eq 0) { return '""' }
  if ($Value -notmatch '[\s"]') { return $Value }
  $sb = New-Object System.Text.StringBuilder
  [void]$sb.Append([char]'"')
  $backslashes = 0
  foreach ($ch in $Value.ToCharArray()) {
    if ($ch -eq [char]'\') {
      # Count only; emit them when the quote or the closing quote is reached.
      $backslashes++
    } elseif ($ch -eq [char]'"') {
      [void]$sb.Append([char]'\', ($backslashes * 2 + 1))
      [void]$sb.Append([char]'"')
      $backslashes = 0
    } else {
      if ($backslashes -gt 0) { [void]$sb.Append([char]'\', $backslashes) }
      $backslashes = 0
      [void]$sb.Append($ch)
    }
  }
  if ($backslashes -gt 0) { [void]$sb.Append([char]'\', ($backslashes * 2)) }
  [void]$sb.Append([char]'"')
  return $sb.ToString()
}

function Format-ArgumentString([string[]]$Values) {
  # Start-Process -ArgumentList joins an array with spaces WITHOUT quoting, so a
  # script or worker path with spaces would split into several arguments.
  # Quote every element ourselves and pass one pre-quoted string.
  $quoted = @()
  foreach ($v in @($Values)) { $quoted += (ConvertTo-QuotedArgument ([string]$v)) }
  return ($quoted -join ' ')
}

function Start-GatewayNonElevated {
  $launch = Get-GatewayLaunch
  if (-not $launch) { return @{ started = $false; error = 'gateway_launcher_missing' } }
  try {
    $argString = Format-ArgumentString @($launch.args)
    $p = Start-Process -FilePath $launch.exe -ArgumentList $argString -WorkingDirectory $HermesHome -WindowStyle Hidden -PassThru
    return @{ started = $true; pid = $p.Id; exe = $launch.exe; args = $argString; elevated_verb = $false }
  } catch {
    return @{ started = $false; error = [string]$_.Exception.Message }
  }
}

function Start-WorkerNonElevated {
  $script = $WorkerScript
  if (-not $script) { $script = Join-Path $RouterDir 'worker.py' }
  if (-not (Test-Path -LiteralPath $script)) { return @{ started = $false; error = "worker_script_missing:$script" } }
  try {
    $argList = @($script) + @($WorkerScriptArgs)
    $argString = Format-ArgumentString $argList
    $p = Start-Process -FilePath $PythonExe -ArgumentList $argString -WorkingDirectory $RouterDir -WindowStyle Hidden -PassThru
    return @{ started = $true; pid = $p.Id; exe = $PythonExe; args = $argString; elevated_verb = $false }
  } catch {
    return @{ started = $false; error = [string]$_.Exception.Message }
  }
}

$isElevated = Get-IsElevated
if ($isElevated -and $Mode -ne 'Check') {
  $refusal = @{
    ok = $false; host = $env:COMPUTERNAME; mode = $Mode; elevated = $true;
    error = 'ELEVATED-REFUSED'; reasons = @('refusing to start or repair worker services from an elevated token')
  }
  if ($Json) { $refusal | ConvertTo-Json -Depth 6 } else { Write-Output 'ELEVATED-REFUSED' }
  exit 3
}

$runtimeLock = $null
$runtimeLockHeld = $false
$lockWaitTimedOut = $false
if ($Mode -ne 'Check') {
  $sha = [Security.Cryptography.SHA1]::Create()
  $key = [Text.Encoding]::UTF8.GetBytes(([string]$RouterDir).ToLowerInvariant())
  $hash = ([BitConverter]::ToString($sha.ComputeHash($key))).Replace('-', '').Substring(0, 12)
  $mutexName = "Local\HermesWorkerRuntime-$hash"
  try {
    $runtimeLock = New-Object System.Threading.Mutex -ArgumentList $false, $mutexName
    try { $runtimeLockHeld = $runtimeLock.WaitOne(0) }
    catch [System.Threading.AbandonedMutexException] { $runtimeLockHeld = $true }
    if (-not $runtimeLockHeld) {
      # Another Start/Repair is working on this router dir: wait for it, then re-check.
      $lockDeadline = (Get-Date).AddSeconds([Math]::Max(1, $TimeoutSec))
      while (-not $runtimeLockHeld -and (Get-Date) -lt $lockDeadline) {
        Start-Sleep -Milliseconds 300
        try { $runtimeLockHeld = $runtimeLock.WaitOne(0) }
        catch [System.Threading.AbandonedMutexException] { $runtimeLockHeld = $true }
      }
      if (-not $runtimeLockHeld) { $lockWaitTimedOut = $true }
    }
  } catch {
    # Mutex setup failed (unexpected): fall through with no lock rather than skip repair.
    $runtimeLockHeld = $true
  }
}

$actions = New-Object System.Collections.Generic.List[string]
$gw = Get-GatewayStatus -SkipGatewayStart:$SkipGatewayStart
$wk = Get-WorkerStatus

if ($Mode -ne 'Check' -and -not $runtimeLockHeld) {
  $actions.Add('skipped_locked_by_other_instance')
}

if ($Mode -ne 'Check' -and $runtimeLockHeld) {
  $repairActions = Invoke-RuntimeRepair -Gateway $gw -Worker $wk -SkipGatewayStart ([bool]$SkipGatewayStart) `
    -RouterDir $RouterDir -HermesHome $HermesHome
  foreach ($a in $repairActions) { $actions.Add([string]$a) }
  $needsWait = ($Mode -in @('Repair', 'Start')) -and
               ($actions.Count -gt 0 -or ($SkipGatewayStart -and -not $gw.ok))
  if ($needsWait) {
    # Wait for both to be ready. With -SkipGatewayStart the gateway is never launched,
    # but the HermesGateway logon task may still be starting it, so wait for it up to
    # TimeoutSec too.
    $deadline = (Get-Date).AddSeconds($TimeoutSec)
    do {
      if ($wk.ok -and $gw.ok) { break }
      Start-Sleep -Milliseconds 600
      $gw = Get-GatewayStatus -SkipGatewayStart:$SkipGatewayStart
      $wk = Get-WorkerStatus
    } while ((Get-Date) -lt $deadline)
  }
}

if ($runtimeLock) {
  if ($runtimeLockHeld -and -not $lockWaitTimedOut) {
    try { $runtimeLock.ReleaseMutex() } catch {}
  }
  try { $runtimeLock.Dispose() } catch {}
}

$gatewayReady = [bool]$gw.ok
$workerReady = [bool]$wk.ok
# With -SkipGatewayStart the gateway is owned by the HermesGateway logon task, so this
# run's ok/exit is based on the worker alone; gateway state is reported in gateway_ready.
$overallOk = if ($SkipGatewayStart) { $workerReady } else { ($gatewayReady -and $workerReady) }
$result = @{
  ok = [bool]$overallOk;
  host = $env:COMPUTERNAME; mode = $Mode; elevated = $isElevated; at = (Get-Date).ToString('o');
  gateway = $gw; worker = $wk; actions = @($actions);
  gateway_ready = $gatewayReady; worker_ready = $workerReady;
  gateway_owned_externally = [bool]$SkipGatewayStart;
  skip_gateway_start = [bool]$SkipGatewayStart; locked = ($Mode -ne 'Check' -and -not $runtimeLockHeld)
}
if ($Json) { $result | ConvertTo-Json -Depth 6 }
else {
  $line = if ($result.ok) {
    if ($SkipGatewayStart -and -not $gatewayReady) { 'WORKER-READY gateway-pending-external-owner' } else { 'READY' }
  } else { 'UNHEALTHY' }
  Write-Output ("$line gateway=" + ($(if ($gw.ok) { 'ok' } else { $gw.reasons -join ',' })) +
                " worker=" + ($(if ($wk.ok) { 'ok' } else { $wk.reasons -join ',' })))
  foreach ($a in $actions) { Write-Output ("action: $a") }
}
if ($result.ok) { exit 0 } else { exit 1 }
