# install-orch-loop.ps1
# Replaces the once-a-minute HermesOrchTick scheduled task with the self-looping
# orchestrator tick (orchestrator/orch_loop.py) plus a 1-minute watchdog fallback.
# Run on the orchestrator host (NUC 1) from an elevated PowerShell, by Boss or with Boss's
# explicit OK: it disables a scheduled task, registers one and writes a Startup launcher.
#   powershell -NoProfile -ExecutionPolicy Bypass -File install-orch-loop.ps1
#
# What it does:
#   1. Disables the old HermesOrchTick task (kept, not deleted, so re-enabling is one command).
#   2. Installs Hermes_OrchLoop_Autostart.vbs into the user's Startup folder: starts the
#      self-looping process hidden at every logon (watches inbox, ticks every 8 s idle).
#   3. Registers HermesOrchLoopFallback: every 1 minute runs orch_loop.py --watchdog.
#      It exits in milliseconds while the loop is alive; when the loop is dead it runs
#      one tick itself and starts a fresh loop.
# Idempotent: safe to run again after updating the code.

param(
    [string]$Root = 'C:\AI\orchestrator-home',
    [string]$Python = '',
    [double]$IdleSeconds = 8,
    [string]$Vault = '',
    [int]$ManagerTimeout = 300,
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
$TaskFallback = 'HermesOrchLoopFallback'
$OldTask = 'HermesOrchTick'
$orchestratorDir = Join-Path $Root 'orchestrator'
$loopScript = Join-Path $orchestratorDir 'orch_loop.py'
$startupDir = [Environment]::GetFolderPath('Startup')
$vbsPath = Join-Path $startupDir 'Hermes_OrchLoop_Autostart.vbs'

if ($Remove) {
    Unregister-ScheduledTask -TaskName $TaskFallback -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item -Force -ErrorAction SilentlyContinue $vbsPath
    $old = Get-ScheduledTask -TaskName $OldTask -ErrorAction SilentlyContinue
    if ($old) { Enable-ScheduledTask -TaskName $OldTask | Out-Null; Write-Output "OK re-enabled $OldTask" }
    Write-Output "OK removed loop autostart + fallback task"
    exit 0
}

if (-not (Test-Path $loopScript)) { throw "missing $loopScript (deploy orchestrator/ first)" }
if (-not (Test-Path (Join-Path $orchestratorDir 'orchestrator.py'))) { throw "missing orchestrator.py in $orchestratorDir" }

if (-not $Python) {
    $cmd = Get-Command pythonw.exe -ErrorAction SilentlyContinue
    if ($cmd) { $Python = $cmd.Source }
    elseif (Test-Path 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe') {
        $Python = 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe'
    } else { throw 'pythonw.exe not found; pass -Python <path to pythonw.exe>' }
}
if (-not (Test-Path $Python)) { throw "python not found: $Python" }

if ($IdleSeconds -lt 5) { $IdleSeconds = 5 }
if ($IdleSeconds -gt 10) { $IdleSeconds = 10 }

# --live-queue is NOT baked in here: orch_loop.py reads ALLOW-LIVE-QUEUE from the root on
# every tick, so creating or removing the marker takes effect on the next tick.
$common = "--root `"$Root`" --idle-interval $([int]$IdleSeconds) --manager-timeout $ManagerTimeout"
if ($Vault) { $common += " --vault `"$Vault`"" }

# 1. Retire the once-a-minute tick (keep the task, disabled, as a last-resort reference).
$old = Get-ScheduledTask -TaskName $OldTask -ErrorAction SilentlyContinue
if ($old) {
    $oldArgs = (($old.Actions | ForEach-Object { "$($_.Execute) $($_.Arguments)" }) -join ' | ')
    Write-Output "NOTE $OldTask action before disabling: $oldArgs"
    if ($old.State -ne 'Disabled') { Disable-ScheduledTask -TaskName $OldTask | Out-Null }
    Write-Output "OK disabled $OldTask (old 1-minute tick no longer runs)"
} else {
    Write-Output "NOTE $OldTask not found; nothing to disable"
}

# 2. Startup launcher for the self-looping process. The command line carries double quotes
#    (paths, --root, --vault), so every one is doubled for the VBScript string literal.
$cmdLine = '"' + $Python + '" "' + $loopScript + '" ' + $common
$runLine = 'sh.Run "' + ($cmdLine -replace '"', '""') + '", 0, False'
$vbs = @"
Set sh = CreateObject("WScript.Shell")
$runLine
"@
Set-Content -Path $vbsPath -Value $vbs -Encoding ASCII
$got = Get-Content -Raw -Path $vbsPath
if (-not $got.Contains($runLine)) { throw "VBS read-back failed: Run line missing in $vbsPath" }
Write-Output "OK wrote $vbsPath (Run line read back and verified)"

# 3. Watchdog fallback: every minute, no-op while the loop heartbeat is fresh.
$action = New-ScheduledTaskAction -Execute $Python -Argument "`"$loopScript`" --watchdog $common"
$trigger = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 3650)
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 20) -Hidden
Register-ScheduledTask -TaskName $TaskFallback -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Fallback watchdog for the orchestrator loop: exits when the loop heartbeat is fresh, otherwise runs one tick and restarts the loop.' `
    -Force | Out-Null
Write-Output "OK registered $TaskFallback (every 1 minute, fallback only)"

# 4. Prove the state we just installed: fallback task, old task, VBS launcher.
$t = Get-ScheduledTask -TaskName $TaskFallback
$oldNow = Get-ScheduledTask -TaskName $OldTask -ErrorAction SilentlyContinue
Write-Output "STATE $TaskFallback=$($t.State) $OldTask=$(if ($oldNow) { $oldNow.State } else { 'not-found' }) vbs=$((Get-Item $vbsPath).Length) bytes"
if (Test-Path (Join-Path $orchestratorDir 'orch_loop.py')) {
    $compile = & ($Python -replace 'pythonw\.exe$', 'python.exe') -c "import py_compile,sys; py_compile.compile(sys.argv[1], doraise=True); print('py ok')" $loopScript 2>&1
    Write-Output "CHECK orch_loop.py: $compile"
}
Write-Output "DONE. Start it now with: wscript `"$vbsPath`""
