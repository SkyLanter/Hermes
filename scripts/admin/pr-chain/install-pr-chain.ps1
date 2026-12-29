# Installs or updates the HermesPrChain scheduled task.
#
# The chain now runs continuously: pr_chain.py --continuous scans open PRs
# every few seconds and starts each ready PR on an independent reviewer slot
# immediately, instead of waiting for the next 5-minute task tick.  The task
# still fires every 1 minute as a watchdog; a lock file makes the extra
# instances exit at once while the continuous chain is alive, and the next
# minute's instance takes over if it died.
#
# Usage (on NUC1, elevated PowerShell):
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/admin/pr-chain/install-pr-chain.ps1
#
# Optional:
#   -Pythonw C:/hermes/payload/bin/pythonw.exe
#   -Script  C:/AI/orchestrator/pr_chain.py
#   -IntervalMinutes 1
#   -PollSeconds 2
#   -Slots 16
#   -LockFile C:/AI/orchestrator-home/orchestrator/pr-chain.lock
param(
    [string]$TaskName = "HermesPrChain",
    [string]$Pythonw = "pythonw.exe",
    [string]$Script = "C:/AI/orchestrator/pr_chain.py",
    [int]$IntervalMinutes = 1,
    [double]$PollSeconds = 2,
    [int]$Slots = 16,
    [string]$LockFile = "C:/AI/orchestrator-home/orchestrator/pr-chain.lock"
)

$ErrorActionPreference = "Stop"

if ($IntervalMinutes -lt 1) {
    throw "IntervalMinutes must be at least 1 (Task Scheduler minimum)."
}

$action = "`"$Pythonw`" `"$Script`" --continuous --poll-seconds $PollSeconds --slots $Slots --lock-file `"$LockFile`""

# /F replaces the existing HermesPrChain task (previously every 5 minutes).
& schtasks.exe /Create /TN $TaskName /TR $action /SC MINUTE /MO $IntervalMinutes /F | Out-Host
if ($LASTEXITCODE -ne 0) {
    throw "schtasks /Create failed with exit code $LASTEXITCODE"
}

# Verify the registered task and its repetition interval.
$query = & schtasks.exe /Query /TN $TaskName /FO LIST /V
if ($LASTEXITCODE -ne 0) {
    throw "schtasks /Query failed with exit code $LASTEXITCODE"
}
$query | Select-String -Pattern "TaskName:|Task To Run:|Repeat: Every:|Status:" | ForEach-Object { $_.Line.Trim() }
