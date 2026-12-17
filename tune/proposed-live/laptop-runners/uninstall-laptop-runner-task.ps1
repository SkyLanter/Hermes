# uninstall-laptop-runner-task.ps1 - MERGE-TIME rollback for install-laptop-runner-task.ps1 (run ON Scar / ON Acer).
#
# Undoes install-laptop-runner-task.ps1:
#   1. Stops the scheduled task instance (Stop-ScheduledTask) and unregisters DeviceRouterWorker.
#   2. If a task XML backup exists in -BackupDir (or -RestoreBackup is given), re-registers the previous
#      task definition exactly as it was exported. If there was no previous task, nothing is re-registered.
#   3. With -StopWorker it also stops the running worker.py process, but only after checking that the pid in
#      C:\AI\device-router\worker.pid really has worker.py on its command line (never kills another process).
# Without -StopWorker a worker that is already running keeps running and is not touched; use -StopWorker only
# when rolling back to the old manual/SSH-started worker model.
#
# Usage:
#   powershell -NoProfile -ExecutionPolicy Bypass -File uninstall-laptop-runner-task.ps1
#   powershell -NoProfile -ExecutionPolicy Bypass -File uninstall-laptop-runner-task.ps1 -StopWorker
# No admin, no UAC.
[CmdletBinding()]
param(
    [string]$TaskName = 'DeviceRouterWorker',
    [string]$BackupDir = 'C:\AI\device-router\task-backup',
    [string]$RestoreBackup = '',
    [switch]$StopWorker
)
$ErrorActionPreference = 'Stop'

$task = Get-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue
if ($task) {
    try { Stop-ScheduledTask -TaskName $TaskName -TaskPath '\' -ErrorAction SilentlyContinue } catch { }
    Unregister-ScheduledTask -TaskName $TaskName -TaskPath '\' -Confirm:$false
    Write-Output ("TASK_REMOVED name={0}" -f $TaskName)
} else {
    Write-Output ("TASK_NOT_PRESENT name={0}" -f $TaskName)
}

# Restore the previous task definition when one was backed up.
$restore = $RestoreBackup
if (-not $restore -and (Test-Path -LiteralPath $BackupDir)) {
    $cand = Get-ChildItem -LiteralPath $BackupDir -Filter ("{0}.*.xml" -f $TaskName) -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    if ($cand) { $restore = $cand.FullName }
}
if ($restore) {
    if (-not (Test-Path -LiteralPath $restore)) { throw "backup XML not found: $restore" }
    $xml = Get-Content -LiteralPath $restore -Raw
    Register-ScheduledTask -TaskName $TaskName -TaskPath '\' -Xml $xml -Force | Out-Null
    $info = Get-ScheduledTask -TaskName $TaskName -TaskPath '\'
    Write-Output ("TASK_RESTORED name={0} state={1} from={2}" -f $info.TaskName, $info.State, $restore)
} else {
    Write-Output 'NO_BACKUP_TASK (no previous task to restore)'
}

if ($StopWorker) {
    $pidFile = 'C:\AI\device-router\worker.pid'
    if (Test-Path -LiteralPath $pidFile) {
        try {
            $wpid = [int]((Get-Content -LiteralPath $pidFile -Raw | ConvertFrom-Json).pid)
            $p = Get-CimInstance Win32_Process -Filter ("ProcessId={0}" -f $wpid) -ErrorAction SilentlyContinue
            if ($p -and $p.CommandLine -match 'device-router\\worker\.py') {
                Stop-Process -Id $wpid -Force
                Write-Output ("WORKER_STOPPED pid={0}" -f $wpid)
            } else {
                Write-Output ("WORKER_NOT_STOPPED pid={0} (process not found or command line is not worker.py)" -f $wpid)
            }
        } catch {
            Write-Output ("WORKER_NOT_STOPPED (could not read worker.pid: {0})" -f $_.Exception.Message)
        }
    } else {
        Write-Output 'WORKER_NOT_STOPPED (no worker.pid)'
    }
}
Write-Output 'UNINSTALL_DONE'
