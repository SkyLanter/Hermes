# 01-acer-disable-cmupdate-task.ps1
# RUN ON ACER AT MERGE TIME (elevated PowerShell). NOT run by the A4 review job.
# Disables the Acer Care Center scheduled task that would otherwise run at 02:37:54,
# after exporting its XML to a backup folder.
[CmdletBinding()]
param(
    [string]$TaskName = 'AcerCMUpdateTask2.1.20072',
    [string]$BackupDir = 'C:\hermes\home\backups\acer'
)
$ErrorActionPreference = 'Stop'
$t = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if (-not $t) { Write-Output "NOT FOUND: $TaskName (nothing to do)"; exit 0 }
New-Item -ItemType Directory -Force -Path $BackupDir | Out-Null
$xml = Export-ScheduledTask -TaskName $TaskName
$out = Join-Path $BackupDir ("task-" + $TaskName + ".xml")
Set-Content -LiteralPath $out -Value $xml -Encoding Unicode
Write-Output ("backup: " + $out)
if ($t.State -eq 'Disabled') { Write-Output ("already Disabled: " + $TaskName); exit 0 }
Disable-ScheduledTask -TaskName $TaskName | Out-Null
$now = Get-ScheduledTask -TaskName $TaskName
$i = $now | Get-ScheduledTaskInfo
Write-Output ("state=" + $now.State + " next=" + $i.NextRunTime + " last=" + $i.LastRunTime)
