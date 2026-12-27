# Install the non-elevated interactive desktop start for the device-router worker.
# Run from an ordinary (non-elevated) PowerShell as the logged-on user.
# Replaces the Task Scheduler worker autostart (HermesWorkerLimited / HermesWorkerDesk),
# whose job object refuses CREATE_BREAKAWAY_FROM_JOB (WinError 5), with the Startup
# folder launcher that runs the worker in the normal interactive desktop session at
# medium integrity. This script does not stop or start the running worker process.
$ErrorActionPreference = 'Stop'
$startup = [Environment]::GetFolderPath('Startup')
$src = Join-Path $PSScriptRoot '..\startup-vbs\AI-device-router-worker.vbs'
$dst = Join-Path $startup 'AI-device-router-worker.vbs'
Copy-Item -LiteralPath $src -Destination $dst -Force
foreach ($name in @('HermesWorkerLimited', 'HermesWorkerDesk')) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($task) {
        Unregister-ScheduledTask -TaskName $name -Confirm:$false
        Write-Output ("removed task " + $name)
    }
}
Write-Output ("installed " + $dst)
