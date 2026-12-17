# install-laptop-runner-task.ps1 - MERGE-TIME script (do NOT run in the test job; run ON Scar / ON Acer at merge).
#
# Registers a per-user scheduled task that keeps the laptop device-router worker alive, detached:
#   Task name : DeviceRouterWorker (root folder, current user, Limited = no admin / no UAC)
#   Action    : pythonw.exe "C:\AI\device-router\worker.py" in C:\AI\device-router
#               (pythonw + scheduled task = no console, survives the SSH session closing)
#   Triggers  : at logon + once at install+1min, repeating every 5 minutes indefinitely
#   Settings  : MultipleInstances IgnoreNew (never a second copy), restart on failure 3 x 1 min,
#               no execution time limit, start when available, run on battery, hidden
# An existing task with the same name is exported to -BackupDir first so uninstall-laptop-runner-task.ps1
# can restore it. worker.py itself exits if C:\AI\device-router\worker.pid is a live worker, so starting the
# task while an older manually-started worker is alive is safe (the task's copy exits immediately).
#
# Usage (on the laptop, from a PowerShell prompt or over SSH):
#   powershell -NoProfile -ExecutionPolicy Bypass -File install-laptop-runner-task.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File install-laptop-runner-task.ps1 -Start
# No admin, no UAC. Nothing here restarts, sleeps or powers off the machine.
[CmdletBinding()]
param(
    [string]$TaskName = 'DeviceRouterWorker',
    [string]$PythonPath = 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe',
    [string]$WorkerPath = 'C:\AI\device-router\worker.py',
    [int]$RepeatMinutes = 5,
    [string]$BackupDir = 'C:\AI\device-router\task-backup',
    [switch]$Start
)
$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $PythonPath)) { throw "pythonw not found: $PythonPath" }
if (-not (Test-Path -LiteralPath $WorkerPath)) { throw "worker not found: $WorkerPath" }
if ($RepeatMinutes -lt 1 -or $RepeatMinutes -gt 1440) { throw "RepeatMinutes must be 1..1440" }
New-Item -ItemType Directory -Path $BackupDir -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$userId = if ($env:USERDOMAIN) { "$env:USERDOMAIN\$env:USERNAME" } else { $env:USERNAME }

# 1) Back up an existing task definition (XML) so rollback can restore it exactly.
$existing = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
$backupFile = ''
if ($existing) {
    $xml = Export-ScheduledTask -TaskName $TaskName -TaskPath '\'
    $backupFile = Join-Path $BackupDir ("{0}.{1}.xml" -f $TaskName, $stamp)
    Set-Content -LiteralPath $backupFile -Value $xml -Encoding UTF8
    Write-Output ("BACKUP=" + $backupFile)
}
Set-Content -LiteralPath (Join-Path $BackupDir ("{0}.installed.txt" -f $TaskName)) `
    -Value ("installed=$stamp;backup=$backupFile") -Encoding UTF8

# 2) Action: pythonw.exe worker.py (detached, no console window).
$action = New-ScheduledTaskAction -Execute $PythonPath -Argument ('"' + $WorkerPath + '"') `
    -WorkingDirectory (Split-Path -Parent $WorkerPath)

# 3) Triggers: at logon + repeat every RepeatMinutes indefinitely.
$repeat = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) `
    -RepetitionInterval (New-TimeSpan -Minutes $RepeatMinutes)
$atLogon = New-ScheduledTaskTrigger -AtLogOn -User $userId
$atLogon.Repetition = $repeat.Repetition
$triggers = @($atLogon, $repeat)

# 4) Settings: IgnoreNew, restart on failure, unlimited run time, battery friendly.
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew `
    -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) `
    -ExecutionTimeLimit ([TimeSpan]::Zero) -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden
$principal = New-ScheduledTaskPrincipal -UserId $userId -LogonType Interactive -RunLevel Limited
$desc = "Device-router laptop worker (pythonw worker.py) detached; at logon + every $RepeatMinutes min, IgnoreNew."
$task = New-ScheduledTask -Action $action -Trigger $triggers -Settings $settings -Principal $principal -Description $desc

Register-ScheduledTask -TaskName $TaskName -TaskPath '\' -InputObject $task -Force | Out-Null
$info = Get-ScheduledTask -TaskName $TaskName -TaskPath '\'
$sti = $info | Get-ScheduledTaskInfo
Write-Output ("TASK_REGISTERED name={0} state={1} next_run={2}" -f $info.TaskName, $info.State, $sti.NextRunTime)

if ($Start) {
    $running = Get-CimInstance Win32_Process |
        Where-Object { $_.CommandLine -match 'device-router\\worker\.py' } | Select-Object -First 1
    if ($running) {
        Write-Output ("NOTE_WORKER_ALREADY_RUNNING pid={0} (task start is safe: worker.py exits if worker.pid is alive)" -f $running.ProcessId)
    }
    Start-ScheduledTask -TaskName $TaskName -TaskPath '\'
    Write-Output 'TASK_STARTED'
}
Write-Output 'INSTALL_DONE'
