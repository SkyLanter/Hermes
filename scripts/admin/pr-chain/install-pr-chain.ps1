# Installs or updates the HermesPrChain scheduled task.
#
# The PR review chain used to run every 5 minutes and do one action per run.
# This task runs it every 1 minute (Windows Task Scheduler minimum) and the
# chain itself now drains several PRs per run with parallel reviews.
#
# Usage (on NUC1, elevated PowerShell):
#   powershell -NoProfile -ExecutionPolicy Bypass -File scripts/admin/pr-chain/install-pr-chain.ps1
#
# Optional:
#   -Pythonw C:/hermes/payload/bin/pythonw.exe
#   -Script  C:/AI/orchestrator/pr_chain.py
#   -IntervalMinutes 1
param(
    [string]$TaskName = "HermesPrChain",
    [string]$Pythonw = "pythonw.exe",
    [string]$Script = "C:/AI/orchestrator/pr_chain.py",
    [int]$IntervalMinutes = 1
)

$ErrorActionPreference = "Stop"

if ($IntervalMinutes -lt 1) {
    throw "IntervalMinutes must be at least 1 (Task Scheduler minimum)."
}

$action = "`"$Pythonw`" `"$Script`""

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
