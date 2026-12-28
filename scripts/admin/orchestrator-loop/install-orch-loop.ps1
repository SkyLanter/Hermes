# install-orch-loop.ps1
# Replaces the once-a-minute HermesOrchTick scheduled task with the self-looping
# orchestrator tick (orchestrator/orch_loop.py) plus a 1-minute watchdog fallback.
# Run on the orchestrator host (NUC 1) from an elevated PowerShell, by Boss or with Boss's
# explicit OK: it disables a scheduled task, registers one and writes a Startup launcher.
#   powershell -NoProfile -ExecutionPolicy Bypass -File install-orch-loop.ps1
#
# What it does:
#   1. Reads the old HermesOrchTick task's action arguments and carries over --root,
#      --manager-cmd, --manager-timeout and --vault when present. --live-queue is never
#      carried over or baked in: orch_loop.py reads the ALLOW-LIVE-QUEUE marker per tick.
#   2. Installs Hermes_OrchLoop_Autostart.vbs into the user's Startup folder: starts the
#      self-looping process hidden at every logon (watches inbox, ticks every 8 s idle).
#   3. Registers HermesOrchLoopFallback: every 1 minute runs orch_loop.py --watchdog.
#      It exits in milliseconds while the loop is alive; when the loop is dead it runs
#      one tick itself and starts a fresh loop.
#   4. Only after the replacement is written and verified does it disable HermesOrchTick
#      (kept, not deleted, so re-enabling is one command). If any earlier step fails, the
#      old task is left enabled so the orchestrator keeps ticking.
# Idempotent: safe to run again after updating the code.

param(
    [string]$Root = 'C:\AI\orchestrator-home',
    [string]$Python = '',
    [double]$IdleSeconds = 8,
    [string]$Vault = '',
    [int]$ManagerTimeout = 300,
    [string]$ManagerCmd = '',
    [switch]$Remove
)

$ErrorActionPreference = 'Stop'
$TaskFallback = 'HermesOrchLoopFallback'
$OldTask = 'HermesOrchTick'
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

function Split-ArgLine([string]$s) {
    # Windows-style argv splitter: handles "quoted values" and backslash-escaped quotes (\").
    $tokens = New-Object System.Collections.ArrayList
    if (-not $s) { return $tokens }
    $i = 0; $n = $s.Length
    while ($i -lt $n) {
        while ($i -lt $n -and [char]::IsWhiteSpace($s[$i])) { $i++ }
        if ($i -ge $n) { break }
        $sb = New-Object System.Text.StringBuilder
        $inQ = $false
        while ($i -lt $n) {
            $ch = $s[$i]
            if ($ch -eq '"') { $inQ = -not $inQ; $i++; continue }
            if ($ch -eq '\') {
                $bs = 0
                while ($i -lt $n -and $s[$i] -eq '\') { $bs++; $i++ }
                if ($i -lt $n -and $s[$i] -eq '"') {
                    if ($bs -gt 1) { [void]$sb.Append(('\' * [math]::Floor($bs / 2))) }
                    if ($bs % 2 -eq 1) { [void]$sb.Append('"'); $i++ }
                    else { $inQ = -not $inQ; $i++ }
                } else {
                    [void]$sb.Append(('\' * $bs))
                }
                continue
            }
            if (-not $inQ -and [char]::IsWhiteSpace($ch)) { break }
            [void]$sb.Append($ch)
            $i++
        }
        [void]$tokens.Add($sb.ToString())
    }
    return $tokens
}

function Get-ArgValue([string]$argsText, [string]$name) {
    if (-not $argsText) { return '' }
    $tokens = @(Split-ArgLine $argsText)
    for ($i = 0; $i -lt $tokens.Count; $i++) {
        if ($tokens[$i] -ieq $name -and ($i + 1) -lt $tokens.Count) { return $tokens[$i + 1] }
    }
    return ''
}

# Read the old task first so its flags are carried over instead of silently dropped.
$old = Get-ScheduledTask -TaskName $OldTask -ErrorAction SilentlyContinue
$oldArgs = ''
if ($old) {
    $oldActions = @($old.Actions)
    if ($oldActions.Count -gt 0) { $oldArgs = (@($oldActions | ForEach-Object { $_.Arguments }) -join ' ').Trim() }
}
$oldRoot = Get-ArgValue $oldArgs '--root'
$oldManagerCmd = Get-ArgValue $oldArgs '--manager-cmd'
$oldTimeout = Get-ArgValue $oldArgs '--manager-timeout'
$oldVault = Get-ArgValue $oldArgs '--vault'

if (-not $PSBoundParameters.ContainsKey('Root') -and $oldRoot) { $Root = $oldRoot }
if (-not $PSBoundParameters.ContainsKey('ManagerCmd') -and -not $ManagerCmd -and $oldManagerCmd) { $ManagerCmd = $oldManagerCmd }
if (-not $PSBoundParameters.ContainsKey('ManagerTimeout') -and $oldTimeout) {
    $parsed = 0
    if ([int]::TryParse($oldTimeout, [ref]$parsed) -and $parsed -gt 0) { $ManagerTimeout = $parsed }
}
if (-not $PSBoundParameters.ContainsKey('Vault') -and -not $Vault -and $oldVault) { $Vault = $oldVault }

$orchestratorDir = Join-Path $Root 'orchestrator'
$loopScript = Join-Path $orchestratorDir 'orch_loop.py'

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
# every tick, so creating or removing the marker takes effect on the next tick with no restart.
$common = "--root `"$Root`" --idle-interval $([int]$IdleSeconds) --manager-timeout $ManagerTimeout"
if ($ManagerCmd) { $common += " --manager-cmd `"$($ManagerCmd -replace '"', '\"')`"" }
if ($Vault) { $common += " --vault `"$Vault`"" }

Write-Output "OLD $OldTask args: $oldArgs"
Write-Output "NEW loop args: $common"

# 1. Startup launcher for the self-looping process (replace last, keep old task intact on error).
# VBScript needs doubled quotes inside a string literal, so build an args variable from $common.
$vbsCommon = $common -replace '"', '""'
$vbs = @"
Set sh = CreateObject("WScript.Shell")
py = "$Python"
script = "$loopScript"
args = "$vbsCommon"
sh.Run """" & py & """ """ & script & """ " & args, 0, False
"@
$vbsBackup = $null
if (Test-Path $vbsPath) { $vbsBackup = Get-Content -Raw -Path $vbsPath }
$prevFallbackXml = $null
if (Get-ScheduledTask -TaskName $TaskFallback -ErrorAction SilentlyContinue) {
    $prevFallbackXml = Export-ScheduledTask -TaskName $TaskFallback
}
try {
    Set-Content -Path $vbsPath -Value $vbs -Encoding ASCII
    $rendered = (Get-Content -Raw -Path $vbsPath) -replace "`r`n", "`n"
    if ($rendered -notmatch '(?m)^args = ".*"\r?$' -or $rendered -notmatch 'sh\.Run """" & py') {
        throw "rendered autostart vbs failed the quote check"
    }
    Write-Output "OK wrote $vbsPath"

    # 2. Watchdog fallback: every minute, no-op while the loop heartbeat is fresh.
    $action = New-ScheduledTaskAction -Execute $Python -Argument "`"$loopScript`" --watchdog $common"
    $trigger = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(1)) -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 3650)
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
        -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 20) -Hidden
    $regArgs = @{
        TaskName = $TaskFallback; Action = $action; Trigger = $trigger; Settings = $settings
        Description = 'Fallback watchdog for the orchestrator loop: exits when the loop heartbeat is fresh, otherwise runs one tick and restarts the loop.'
        Force = $true
    }
    if ($old -and $old.Principal -and $old.Principal.UserId) {
        $regArgs.Principal = New-ScheduledTaskPrincipal -UserId $old.Principal.UserId `
            -LogonType $old.Principal.LogonType -RunLevel $old.Principal.RunLevel
        Write-Output "OK fallback principal carried over: user=$($old.Principal.UserId) logon=$($old.Principal.LogonType) runlevel=$($old.Principal.RunLevel)"
    } else {
        Write-Output 'NOTE no old task principal to carry over; fallback registered for the current user'
    }
    Register-ScheduledTask @regArgs | Out-Null
    Write-Output "OK registered $TaskFallback (every 1 minute, fallback only)"

    # 3. Prove the replacement exists before touching the old task.
    $t = Get-ScheduledTask -TaskName $TaskFallback
    Write-Output "STATE $TaskFallback=$($t.State)"
    $compile = & ($Python -replace 'pythonw\.exe$', 'python.exe') -c "import py_compile,sys; py_compile.compile(sys.argv[1], doraise=True); print('py ok')" $loopScript 2>&1
    Write-Output "CHECK orch_loop.py: $compile"
    if ($LASTEXITCODE -ne 0) { throw "orch_loop.py failed py_compile (exit $LASTEXITCODE): $compile" }
} catch {
    # Roll back the half-made replacement, restore any previous autostart/watchdog, and make sure
    # a trigger exists (re-enable the old tick if it was already disabled by an earlier run).
    if ($null -ne $vbsBackup) { Set-Content -Path $vbsPath -Value $vbsBackup -Encoding ASCII }
    else { Remove-Item -Force -ErrorAction SilentlyContinue $vbsPath }
    Unregister-ScheduledTask -TaskName $TaskFallback -Confirm:$false -ErrorAction SilentlyContinue
    if ($prevFallbackXml) {
        try { Register-ScheduledTask -TaskName $TaskFallback -Xml $prevFallbackXml -Force | Out-Null } catch { }
    }
    if ($old) {
        try {
            if ($old.State -eq 'Disabled') { Enable-ScheduledTask -TaskName $OldTask | Out-Null }
            Write-Output "ROLLBACK $OldTask is enabled as the working trigger"
        } catch { Write-Output "ROLLBACK could not re-enable $OldTask : $($_.Exception.Message)" }
    }
    Write-Output "ERROR $($_.Exception.Message); previous state restored"
    throw
}

# 4. Retire the once-a-minute tick last (keep the task, disabled, as a last-resort reference).
if ($old) {
    if ($old.State -ne 'Disabled') { Disable-ScheduledTask -TaskName $OldTask | Out-Null }
    Write-Output "OK disabled $OldTask (old 1-minute tick no longer runs)"
} else {
    Write-Output "NOTE $OldTask not found; nothing to disable"
}
Write-Output "DONE. Start it now with: wscript `"$vbsPath`""
