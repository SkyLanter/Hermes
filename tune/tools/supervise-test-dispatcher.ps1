# supervise-test-dispatcher.ps1 - F3-5: restart ONLY the TEST dispatcher if its heartbeat is stale.
# Test-only: matches processes whose command line contains hermes-tuning\test-dispatcher\dispatcher.py.
# Never touches the live device-router dispatcher, the workers or any other process.
# Does NOT install a scheduled task. Retard runs it (or schedules it) on the NUC.
#   -DryRun prints what it would do and exits without stopping or starting anything.
param(
    [switch]$DryRun,
    [int]$StaleSeconds = 90,
    [string]$Heartbeat = 'C:\AI\shared\hermes-tuning\test-dispatcher\dispatcher-heartbeat.json',
    [string]$TestDir = 'C:\AI\shared\hermes-tuning\test-dispatcher'
)
$ErrorActionPreference = 'Stop'
$now = [double]([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()) / 1000.0
$age = $null
$reason = ''
if (Test-Path -LiteralPath $Heartbeat) {
    try {
        $hb = Get-Content -LiteralPath $Heartbeat -Raw | ConvertFrom-Json
        if ($null -ne $hb.at) { $age = [math]::Round($now - [double]$hb.at, 1) }
        else { $reason = 'heartbeat has no at field' }
    } catch {
        $reason = 'heartbeat unreadable: ' + $_.Exception.Message
    }
} else {
    $reason = 'heartbeat missing'
}
$stale = ($null -eq $age) -or ($age -gt $StaleSeconds)
$procs = @(Get-CimInstance Win32_Process | Where-Object {
    $_.CommandLine -and ($_.CommandLine -match 'hermes-tuning\\test-dispatcher\\dispatcher\.py')
})
if (-not $stale) {
    "OK age=$age s <= $StaleSeconds s; test dispatcher pid(s): $(($procs | ForEach-Object { $_.ProcessId }) -join ',')"
    exit 0
}
$why = if ($reason) { $reason } else { "heartbeat age $age s > $StaleSeconds s" }
if ($DryRun) {
    "DRYRUN: test dispatcher heartbeat STALE ($why)"
    if ($procs.Count -eq 0) {
        "DRYRUN: no test dispatcher process matched 'hermes-tuning\test-dispatcher\dispatcher.py'; would start one: pythonw `"$TestDir\dispatcher.py`" (hidden, cwd $TestDir)"
    } else {
        foreach ($p in $procs) {
            "DRYRUN: would stop pid $($p.ProcessId): $($p.CommandLine)"
        }
        "DRYRUN: would start: pythonw `"$TestDir\dispatcher.py`" (hidden, cwd $TestDir)"
    }
    "DRYRUN: no process stopped and nothing started (remove -DryRun to act; Retard only)"
    exit 0
}
foreach ($p in $procs) {
    if ($p.CommandLine -match 'hermes-tuning\\test-dispatcher\\dispatcher\.py') {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        "stopped test dispatcher pid $($p.ProcessId)"
    }
}
Start-Sleep -Seconds 1
$pyw = 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe'
Start-Process $pyw -ArgumentList "`"$TestDir\dispatcher.py`"" -WorkingDirectory $TestDir -WindowStyle Hidden
"started test dispatcher: $TestDir\dispatcher.py"
