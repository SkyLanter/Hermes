# check-laptop-runners.ps1 - READ-ONLY check of the laptop runners over SSH. Run on the NUC.
#
# For each laptop (Scar, Acer) it runs only read-only commands (process list, heartbeat.json read,
# Get-ScheduledTask read, worker.log tail) and prints:
#   worker process (pid, start time, command line), heartbeat age + pid, HermesMerge-DeviceRouterWorker task state,
#   last run/result/next run, last worker.log line, and a verdict.
# Nothing is started, stopped, installed or modified; the SSH session closes before the script exits.
# Exit code 0 when every laptop is reachable, a worker.py process is running and heartbeat age <= HeartbeatMaxAgeS;
# 1 otherwise (details are printed per host).
#
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File check-laptop-runners.ps1 [-Hosts scar,acer]
[CmdletBinding()]
param(
    [string[]]$Hosts = @('scar', 'acer'),
    [int]$HeartbeatMaxAgeS = 90
)
$ErrorActionPreference = 'Continue'

# Prefer Windows' own OpenSSH client: on the NUC a PowerShell command lookup for "ssh" can hit an app-bundled
# ssh.exe that refuses to launch (Access is denied). C:\Windows\System32\OpenSSH\ssh.exe works headless.
$sshExe = 'C:\Windows\System32\OpenSSH\ssh.exe'
if (-not (Test-Path -LiteralPath $sshExe)) {
    $cmd = Get-Command ssh.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $cmd) { throw 'ssh.exe not found (expected C:\Windows\System32\OpenSSH\ssh.exe)' }
    $sshExe = $cmd.Source
}

$remoteScript = @'
$ErrorActionPreference = 'SilentlyContinue'
$o = @()
$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'device-router\\worker\.py' } | Select-Object -First 1
if ($p) {
    $o += ('WORKER_PID=' + $p.ProcessId)
    $o += ('WORKER_STARTED=' + $p.CreationDate.ToString('yyyy-MM-dd HH:mm:ss'))
    $o += ('WORKER_CMD=' + (($p.CommandLine -replace '\s+', ' ').Trim()))
} else { $o += 'WORKER_PID=none' }
$hbPath = 'C:\AI\device-router\heartbeat.json'
if (Test-Path -LiteralPath $hbPath) {
    try {
        $hb = Get-Content -LiteralPath $hbPath -Raw | ConvertFrom-Json
        $age = [math]::Round(([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() / 1000.0) - [double]$hb.at, 1)
        $o += ('HEARTBEAT_AGE_S=' + $age)
        $o += ('HEARTBEAT_PID=' + $hb.pid)
        $o += ('HEARTBEAT_RAM=' + $hb.ram)
    } catch { $o += 'HEARTBEAT_AGE_S=unreadable' }
} else { $o += 'HEARTBEAT_AGE_S=missing' }
$t = Get-ScheduledTask -TaskName 'HermesMerge-DeviceRouterWorker' -TaskPath '\' -ErrorAction SilentlyContinue
if ($t) {
    $ti = $t | Get-ScheduledTaskInfo
    $o += ('TASK_STATE=' + $t.State)
    $o += ('TASK_LAST_RUN=' + $ti.LastRunTime.ToString('yyyy-MM-dd HH:mm:ss'))
    $o += ('TASK_LAST_RESULT=' + $ti.LastTaskResult)
    $o += ('TASK_NEXT_RUN=' + $ti.NextRunTime.ToString('yyyy-MM-dd HH:mm:ss'))
} else { $o += 'TASK_STATE=not-installed' }
$wl = 'C:\AI\device-router\worker.log'
if (Test-Path -LiteralPath $wl) {
    $last = Get-Content -LiteralPath $wl -Tail 1
    if ($last) { $o += ('WORKER_LOG_LAST=' + $last) }
}
$o += 'REMOTE_OK=1'
$o -join "`n"
'@

$enc = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($remoteScript))
$allOk = $true
foreach ($h in $Hosts) {
    Write-Output ("==== {0} ====" -f $h)
    # -EncodedCommand avoids all quoting issues and stdin line-by-line parsing; the remote command is read-only.
    $lines = & $sshExe -o BatchMode=yes -o ConnectTimeout=10 -o LogLevel=ERROR $h ("powershell -NoProfile -EncodedCommand " + $enc) 2>$null
    $vals = @{}
    foreach ($line in @($lines)) {
        if ($line -match '^([A-Z0-9_]+)=(.*)$') { $vals[$Matches[1]] = $Matches[2].Trim() }
    }
    if ($vals['REMOTE_OK'] -ne '1') {
        Write-Output '  reachable      : NO (ssh failed or remote script did not run)'
        $allOk = $false
        continue
    }
    $workerPid = $vals['WORKER_PID']
    $ageText = $vals['HEARTBEAT_AGE_S']
    $age = 0.0
    $ageOk = [double]::TryParse($ageText, [ref]$age) -and ($age -le $HeartbeatMaxAgeS)
    $workerOk = ($workerPid -and $workerPid -ne 'none')
    Write-Output '  reachable      : YES'
    if ($workerOk) {
        Write-Output ("  worker process : pid={0} started={1}" -f $workerPid, $vals['WORKER_STARTED'])
        Write-Output ("                   cmd={0}" -f $vals['WORKER_CMD'])
    } else {
        Write-Output '  worker process : NONE'
    }
    if ($vals['HEARTBEAT_AGE_S'] -and $vals['HEARTBEAT_AGE_S'] -notin @('missing', 'unreadable')) {
        Write-Output ("  heartbeat      : age={0}s pid={1} ram={2}% (max {3}s)" -f $ageText, $vals['HEARTBEAT_PID'], $vals['HEARTBEAT_RAM'], $HeartbeatMaxAgeS)
    } else {
        Write-Output ("  heartbeat      : {0}" -f $vals['HEARTBEAT_AGE_S'])
    }
    if ($vals['TASK_STATE']) {
        if ($vals['TASK_STATE'] -eq 'not-installed') {
            Write-Output '  task           : HermesMerge-DeviceRouterWorker not installed'
        } else {
            Write-Output ("  task           : state={0} last_run={1} last_result={2} next_run={3}" -f $vals['TASK_STATE'], $vals['TASK_LAST_RUN'], $vals['TASK_LAST_RESULT'], $vals['TASK_NEXT_RUN'])
        }
    }
    if ($vals['WORKER_LOG_LAST']) { Write-Output ("  worker.log     : {0}" -f $vals['WORKER_LOG_LAST']) }
    $ok = $workerOk -and $ageOk
    if (-not $ok) { $allOk = $false }
    $verdict = if ($ok) { 'OK (worker running, heartbeat fresh)' } else { 'FAIL (worker missing or heartbeat stale)' }
    if ($vals['TASK_STATE'] -eq 'not-installed') { $verdict += ' [HermesMerge-DeviceRouterWorker task not installed]' }
    Write-Output ("  verdict        : {0}" -f $verdict)
    Write-Output ''
}
if ($allOk) { Write-Output 'ALL LAPTOP RUNNERS OK' } else { Write-Output 'LAPTOP RUNNER CHECK FAILED' }
if ($allOk) { exit 0 } else { exit 1 }
