# Install the non-elevated interactive desktop start for the device-router worker.
# Run from an ordinary (non-elevated) PowerShell as the logged-on user.
# Replaces the Task Scheduler worker autostart (HermesWorkerLimited / HermesWorkerDesk),
# whose job object refuses CREATE_BREAKAWAY_FROM_JOB (WinError 5), with the Startup
# folder launcher that runs the worker in the normal interactive desktop session at
# medium integrity. This script does not stop or start the running worker process.
#
# Safety: this script NEVER unregisters a scheduled task by default. It only lists the
# legacy tasks and prints them for Boss. Removing a scheduled task deletes data and
# needs Boss's OK first, so unregistering requires BOTH:
#   -BossApprovedRemoveTasks   explicit switch, only after Boss approved the removal
#   -ApprovalRow '<row ref>'   the row in Hermes\APPROVALS.md that records Boss's OK
[CmdletBinding()]
param(
    [switch]$BossApprovedRemoveTasks,
    [string]$ApprovalRow = ''
)
$ErrorActionPreference = 'Stop'
$startup = [Environment]::GetFolderPath('Startup')
$src = Join-Path $PSScriptRoot '..\startup-vbs\AI-device-router-worker.vbs'
$dst = Join-Path $startup 'AI-device-router-worker.vbs'

# The launcher silently does nothing when its interpreter or worker.py is missing, so
# verify the paths the VBS will use and warn clearly before installing it.
$vbsText = Get-Content -LiteralPath $src -Raw
$pyMatch = [regex]::Match($vbsText, 'py\s*=\s*"([^"]+)"')
$workerMatch = [regex]::Match($vbsText, 'worker\s*=\s*"([^"]+)"')
$launcherPaths = @()
if ($pyMatch.Success) { $launcherPaths += $pyMatch.Groups[1].Value } else { Write-Output "WARNING: could not read the pythonw.exe path from the launcher VBS" }
if ($workerMatch.Success) { $launcherPaths += $workerMatch.Groups[1].Value } else { Write-Output "WARNING: could not read the worker.py path from the launcher VBS" }
foreach ($p in $launcherPaths) {
    if (Test-Path -LiteralPath $p) {
        Write-Output ("launcher path ok " + $p)
    } else {
        Write-Output ("WARNING: launcher path missing " + $p + " ; the Startup launcher will do nothing until it exists")
    }
}

Copy-Item -LiteralPath $src -Destination $dst -Force
Write-Output ("installed " + $dst)

$legacyTasks = @('HermesWorkerLimited', 'HermesWorkerDesk')
$foundTasks = @()
foreach ($name in $legacyTasks) {
    $task = Get-ScheduledTask -TaskName $name -ErrorAction SilentlyContinue
    if ($task) {
        $foundTasks += $name
        Write-Output ("found legacy scheduled task " + $name + " ; still registered, not removed")
    } else {
        Write-Output ("legacy scheduled task not present " + $name)
    }
}

if (-not $BossApprovedRemoveTasks) {
    if ($foundTasks.Count -gt 0) {
        Write-Output ("WARNING: legacy scheduled tasks still registered (" + ($foundTasks -join ', ') + "). If they are enabled, the next logon can start a second, task-based worker alongside the Startup launcher, and the two workers can compete for jobs. Boss removes these tasks himself, or rerun with -BossApprovedRemoveTasks -ApprovalRow '<Hermes\APPROVALS.md row>' after Boss approves.")
        Write-Output ("LEFT IN PLACE (default): " + ($foundTasks -join ', '))
        Write-Output "Nothing was unregistered. Boss removes these tasks himself, or rerun with -BossApprovedRemoveTasks -ApprovalRow '<Hermes\APPROVALS.md row>' after Boss approves."
    } else {
        Write-Output "No legacy scheduled tasks found. Nothing was unregistered."
    }
    exit 0
}

if ([string]::IsNullOrWhiteSpace($ApprovalRow)) {
    Write-Output "REFUSED: -BossApprovedRemoveTasks needs -ApprovalRow naming the Hermes\APPROVALS.md row that records Boss's approval. Nothing was unregistered."
    exit 2
}

foreach ($name in $foundTasks) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    Write-Output ("removed task " + $name + " (approved, " + $ApprovalRow + ")")
}
Write-Output "done"
