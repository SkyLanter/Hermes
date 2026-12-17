# parallel-runner.ps1 - parallel Hermes job runner (Dec 14 2026, Boss 11:27-11:30 PM PT rule: Retard directs Hermes, headless jobs run IN PARALLEL).
# Usage: powershell -NoProfile -ExecutionPolicy Bypass -File parallel-runner.ps1 -Name games|marketing   (see LOCK-PROTOCOL.txt)
# Rescans the briefs folder every 30 s (new briefs are picked up without a restart). Reads <queue>\concurrency.txt and
# jobs\ram-limit.txt on every tick (change them any time, no restart). Never kills a running job except on its own timeout.
# Stop: create <queue>\STOP (no new jobs start; running jobs finish; the runner exits when none are left).
param([Parameter(Mandatory=$true)][ValidateSet('games','marketing')][string]$Name)
$ErrorActionPreference = 'Continue'
$J = 'C:\hermes\home\jobs'
$env:HERMES_HOME = 'C:\hermes\home'
$NL = [Environment]::NewLine
if ($Name -eq 'games') { $Dir = "$J\games"; $Filter = 'G*.md'; $TimeoutMin = 240; $PerJobCwd = $true; $DefaultMax = 10 }
else { $Dir = "$J\marketing-dec14"; $Filter = 'H*.txt'; $TimeoutMin = 90; $PerJobCwd = $false; $DefaultMax = 3 }
$BriefDir = "$Dir\briefs"
$LockDir = "$J\locks"
$GuiLock = "$J\gui.lock"
$BrowserMax = 3
$OC_USAGE = 'C:\hermes\home\plugins\cost-footer\usage-opencode.json'
$RR = 'C:\hermes\home\plugins\refusal-router'
$RLOG = "$Dir\runner.log"; $STATUS = "$Dir\status.txt"
New-Item -ItemType Directory -Force -Path $LockDir, "$Dir\prompts", "$Dir\work" | Out-Null

function Log($m) { try { Add-Content -Path $RLOG -Value ("{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) } catch {} }
function SetStatus($m) { try { Set-Content -Path $STATUS -Value ("{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) } catch {} }
function NowEpoch { [double][DateTimeOffset]::UtcNow.ToUnixTimeSeconds() }
function Read-Int($path, $def) { try { if (Test-Path $path) { $t = (Get-Content $path -Raw).Trim(); $n = 0; if ([int]::TryParse($t, [ref]$n) -and $n -ge 0) { return $n } } } catch {} ; return $def }
function Read-Json($p) { try { if (Test-Path $p) { return (Get-Content $p -Raw | ConvertFrom-Json) } } catch {} ; return $null }
function Get-RamUsedPct {
  try {
    $os = Get-CimInstance Win32_OperatingSystem
    $av = (Get-CimInstance Win32_PerfFormattedData_PerfOS_Memory).AvailableMBytes
    return [math]::Round(100 * (1 - ($av / ($os.TotalVisibleMemorySize / 1024))), 1)
  } catch { return 0 }
}
function Get-ChatProcs {
  Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -and (($_.Name -eq 'hermes.exe' -and $_.CommandLine -match '\schat(\s|$)') -or ($_.CommandLine -match 'hermes(\.exe)?"?\s+chat\s')) }
}
function Get-ResultPath($job) { if ($Name -eq 'games') { return "$Dir\" + ($job -replace '^G\d+-', '') + ".result.md" } else { return "$Dir\$job.result.md" } }
function Add-Lesson($job, $text) {
  try {
    if ($Name -ne 'games') { return }
    $lf = "$Dir\GAME-QUALITY-LESSONS.md"
    if (-not (Test-Path $lf)) { return }
    Add-Content -Path $lf -Value ("- {0} [runner] {1} - {2}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm'), $job, $text) -Encoding UTF8
  } catch {}
}
function Get-JobMeta($file) {
  $m = @{ gui = $false; site = $null; browser = $false }
  $txt = ''
  $side = $file.FullName + '.meta'
  if (Test-Path $side) { $txt = Get-Content $side -Raw }
  $hit = [regex]::Match($txt, '(?im)RUNNER-META:(.*)$')
  if ($hit.Success) {
    $kv = $hit.Groups[1].Value
    if ($kv -match 'gui=1') { $m.gui = $true }
    if ($kv -match 'browser=1') { $m.browser = $true }
    $sm = [regex]::Match($kv, 'site=([A-Za-z0-9_-]+)'); if ($sm.Success) { $m.site = $sm.Groups[1].Value.ToLower(); $m.browser = $true }
  }
  return $m
}
function Lock-Alive($path) {
  if (-not (Test-Path $path)) { return $false }
  $o = Get-Content $path -ErrorAction SilentlyContinue
  $pl = $o | Where-Object { $_ -match '^pid=(\d+)' } | Select-Object -First 1
  if ($pl -match '^pid=(\d+)') { if (Get-Process -Id ([int]$Matches[1]) -ErrorAction SilentlyContinue) { return $true } }
  return $false
}
function Try-Lock($path, $job) {
  if (Test-Path $path) { if (Lock-Alive $path) { return $false } else { Remove-Item $path -Force -ErrorAction SilentlyContinue } }
  try {
    $fs = [System.IO.File]::Open($path, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write, [System.IO.FileShare]::None)
    $b = [Text.Encoding]::UTF8.GetBytes("pid=$PID" + $NL + "job=$job" + $NL + "queue=$Name" + $NL)
    $fs.Write($b, 0, $b.Length); $fs.Close(); return $true
  } catch { return $false }
}
function Release-Lock($path, $job) { try { if ((Test-Path $path) -and ((Get-Content $path) -contains "job=$job")) { Remove-Item $path -Force } } catch {} }
function Count-BrowserLocks { @(Get-ChildItem $LockDir -Filter 'site-*.lock' -ErrorAction SilentlyContinue | Where-Object { Lock-Alive $_.FullName }).Count }

function Test-LimitFile($n) {
  $o = Read-Json "$RR\limit-state-$n.json"; if (-not $o) { return $false }
  $now = NowEpoch
  foreach ($k in @('until', 'limited_until', 'reset', 'resets_at')) { if ($o.PSObject.Properties[$k] -and [double]$o.$k -gt $now) { return $true } }
  return $false
}
function Get-SubsDecision {
  $now = NowEpoch; $why = @(); $ocLimited = $false; $goatLimited = $false; $ocPaceHigh = $false
  $oc = Read-Json $OC_USAGE
  if ($oc -and ($now - [double]$oc.at) -lt 1800) {
    $o5 = [double]$oc.fiveHour.percent; $ow = [double]$oc.weekly.percent; $om = [double]$oc.monthly.percent
    $why += "OC 5h $o5% wk $ow% mo $om%"
    if ($o5 -ge 90 -or $ow -ge 97 -or $om -ge 97) { $ocLimited = $true }
    try {
      $wkReset = [DateTimeOffset]::Parse($oc.weekly.resetsAt).ToUnixTimeSeconds()
      $elapsed = 1 - (($wkReset - $now) / 604800.0); if ($elapsed -lt 0) { $elapsed = 0 }
      if ($ow -gt ($elapsed * 100 + 25)) { $ocPaceHigh = $true; $why += 'OC weekly ahead of pace' }
    } catch {}
  } else { $why += 'OC cache stale (router still fails over on real limits)' }
  if (Test-LimitFile 'opencode_go') { $ocLimited = $true; $why += 'OC limit-state active' }
  if (Test-LimitFile 'commandcode') { $goatLimited = $true; $why += 'GOAT limit-state active' }
  $g = Read-Json "$RR\usage-state-commandcode.json"
  if ($g -and $g.real) {
    foreach ($wn in @('fiveHour', 'weekly')) {
      $x = $g.real.$wn
      if ($x -and [double]$x.reset -gt $now) {
        $lim = if ($wn -eq 'fiveHour') { 0.9 } else { 0.95 }
        if ($x.exceeded -or ([double]$x.used -ge $lim * [double]$x.cap)) { $goatLimited = $true; $why += "GOAT $wn near cap" }
      }
    }
  }
  $ok = -not ($ocLimited -and $goatLimited)
  if ($ok -and $ocPaceHigh -and $goatLimited) { $ok = $false }
  return @{ ok = $ok; why = ($why -join '; ') }
}

# single instance per queue
$dup = Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match 'parallel-runner\.ps1' -and $_.CommandLine -match "-Name\s+$Name(\s|$)" }
if ($dup) { Log "another $Name runner is active, exiting"; exit 0 }
Log "parallel runner started pid=$PID queue=$Name"

$running = @{}
$notBefore = @{}
$fails = New-Object System.Collections.ArrayList
$lastStart = [datetime]::MinValue

# adopt hermes chat jobs of this queue that are already running (started by an earlier runner)
foreach ($f in @(Get-ChildItem $BriefDir -Filter $Filter -ErrorAction SilentlyContinue)) {
  $job = $f.BaseName
  $hit = Get-ChatProcs | Where-Object { $_.CommandLine -match [regex]::Escape($job) } | Select-Object -First 1
  if ($hit -and -not (Test-Path "$Dir\$job.done")) {
    $p = Get-Process -Id $hit.ProcessId -ErrorAction SilentlyContinue
    if ($p) {
      $meta = Get-JobMeta $f
      if ($meta.gui) { [void](Try-Lock $GuiLock $job) }
      if ($meta.site) { [void](Try-Lock "$LockDir\site-$($meta.site).lock" $job) }
      $running[$job] = @{ Proc = $p; Start = $p.StartTime; Meta = $meta; Adopted = $true }
      Log "ADOPTED running job $job (pid $($hit.ProcessId))"
    }
  }
}

while ($true) {
  $stop = Test-Path "$Dir\STOP"
  # ---- reap / timeouts ----
  foreach ($job in @($running.Keys)) {
    $r = $running[$job]; $p = $r.Proc; $exited = $false
    try { $p.Refresh(); $exited = $p.HasExited } catch { $exited = $true }
    if (-not $exited) {
      if (((Get-Date) - $r.Start).TotalMinutes -gt $TimeoutMin) { Log "TIMEOUT $job after $TimeoutMin min, killing its process tree"; & taskkill /PID $p.Id /T /F | Out-Null }
      continue
    }
    $code = $null; try { $code = $p.ExitCode } catch {}
    $secs = [int]((Get-Date) - $r.Start).TotalSeconds
    $res = Get-ResultPath $job
    $killed = ($null -ne $code -and $code -lt 0)
    $bad = ($null -ne $code -and $code -ne 0) -or ($secs -lt 120)
    if ($bad) {
      if (-not $killed) { [void]$fails.Add((Get-Date)) }
      $att = Read-Int "$Dir\$job.attempts" 0; $att++; Set-Content "$Dir\$job.attempts" $att
      if ($att -lt 2 -and -not (Test-Path $res)) { $notBefore[$job] = (Get-Date).AddMinutes(10); Log "FAIL $job exit=$code after $($secs)s (attempt $att), will retry in 10 min"; $tag = 'FAIL' }
      else { Set-Content "$Dir\$job.done" ("exit=$code attempts=$att " + (Get-Date -Format s)); Log "FAIL-FINAL $job exit=$code after $($secs)s"; $tag = 'FAIL-FINAL' }
      if ($killed) { Add-Lesson $job "$tag exit=$code after $($secs)s (attempt $att, killed) - process killed mid-run; never kill hermes chat/runner workers while jobs are active, lower concurrency.txt instead" }
      elseif ($secs -lt 120) { Add-Lesson $job "$tag exit=$code after $($secs)s (attempt $att) - exited before 2 min; read $job.log/.err.log for startup/router error before retry" }
      else { Add-Lesson $job "$tag exit=$code after $($secs)s (attempt $att) - failed mid-run; read $job.log tail and fix the root cause before retry" }
    } else { Set-Content "$Dir\$job.done" ("exit=$code " + (Get-Date -Format s)); Log "END $job exit=$code after $($secs)s"; if (Test-Path $res) { Add-Lesson $job "END exit=0 after $($secs)s - pass; keep R1-R9 QA gates (see result file for the concrete lesson)" } }
    if (-not (Test-Path $res) -and (Test-Path "$Dir\$job.done")) { Set-Content $res ("# $job" + $NL + "Hermes exited (" + $code + ") without writing this report. See $job.log."); Add-Lesson $job "no result report written (exit=$code) - rule: every job must write its result file before exiting; stub created by runner" }
    if ($r.Meta.gui) { Release-Lock $GuiLock $job }
    if ($r.Meta.site) { Release-Lock "$LockDir\site-$($r.Meta.site).lock" $job }
    $running.Remove($job)
  }
  # ---- limits ----
  $cfgMax = Read-Int "$Dir\concurrency.txt" $DefaultMax
  $ramLimit = Read-Int "$J\ram-limit.txt" 85
  $recent = @($fails | Where-Object { ((Get-Date) - $_).TotalMinutes -lt 30 })
  $effMax = [math]::Max(1, $cfgMax - $recent.Count)
  if ($cfgMax -eq 0) { $effMax = 0 }
  $ram = Get-RamUsedPct
  $why = ''
  $started = $false
  if ($stop) { $why = 'STOP file present' }
  elseif ($running.Count -ge $effMax) { $why = "at max ($($running.Count)/$effMax)" }
  elseif ($running.Count -ge 1 -and $ram -ge $ramLimit) { $why = "RAM $ram% >= $ramLimit%" }
  elseif (((Get-Date) - $lastStart).TotalSeconds -lt 60) { $why = 'spacing (60 s between starts)' }
  else {
    $d = Get-SubsDecision
    if (-not $d.ok) { $why = "subs paused: $($d.why)" }
    else {
      $cands = @(Get-ChildItem $BriefDir -Filter $Filter -ErrorAction SilentlyContinue | Sort-Object Name | Where-Object { -not (Test-Path "$Dir\$($_.BaseName).done") -and -not $running.ContainsKey($_.BaseName) -and ((-not $notBefore.ContainsKey($_.BaseName)) -or $notBefore[$_.BaseName] -lt (Get-Date)) })
      if ($cands.Count -eq 0) { $why = 'no pending briefs (rescanning every 30 s)' }
      $focusRunning = @($running.Keys | Where-Object { $_ -match '^G10[5-8]-' }).Count -gt 0
      if (-not $focusRunning -and $cands.Count -gt 0) {
        $fhit = @($cands | Where-Object { $_.BaseName -match '^G10[5-8]-' } | Select-Object -First 1)
        if ($fhit.Count -gt 0) {
          $rest = @($cands | Where-Object { $_.BaseName -ne $fhit[0].BaseName })
          $cands = @($fhit[0]) + $rest
        }
      }
      foreach ($f in $cands) {
        $job = $f.BaseName; $meta = Get-JobMeta $f
        if ($meta.gui -and -not (Try-Lock $GuiLock $job)) { continue }
        if ($meta.site) {
          if ((Count-BrowserLocks) -ge $BrowserMax) { if ($meta.gui) { Release-Lock $GuiLock $job }; continue }
          if (-not (Try-Lock "$LockDir\site-$($meta.site).lock" $job)) { if ($meta.gui) { Release-Lock $GuiLock $job }; continue }
        }
        $num = 0; $nm = [regex]::Match($job, '^[A-Za-z]+(\d+)'); if ($nm.Success) { $num = [int]$nm.Groups[1].Value }
        $res = Get-ResultPath $job
        $cwd = if ($PerJobCwd) { "$Dir\work\$job" } else { $Dir }
        New-Item -ItemType Directory -Force -Path $cwd | Out-Null
        if ($Name -eq 'games') {
          $port = 8940 + $num
          $prompt = "FIRST read C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md and obey every rule (R1-R9). Every QA pass must check against those rules. When finished, append ONE lesson line to C:\hermes\home\jobs\games\GAME-QUALITY-LESSONS.md (what went wrong and the rule that prevents it; or 'clean, keep gate <Rn>')." + $NL + "Read $($f.FullName) and fully execute it. Work only inside C:\hermes\home\jobs\games\. Do not deploy or publish anything. When finished, write the report to $res as the brief says." + $NL + $NL + "PARALLEL-RUN RULES (other Hermes jobs run at the same time as you): (1) For local serving use port $port only (not 8941). (2) Do NOT use the Hermes browser tool, any GUI, mouse or desktop clicking, and do not start the Hermes gateway. For QA run the headless checker: C:\hermes\home\tools\node-26.12.1-win32-x64\node.exe C:\hermes\home\jobs\games\kit\qa-headless.js <your build folder> (it serves the folder itself, plays desktop, tablet and mobile with ?bot=1, saves screenshots and qa\report.json, and lists console errors); read the screenshots with your image tools. (3) Stay inside your own folder out\<slug>\ and your result file; never touch other jobs' folders."
        } else {
          $prompt = "Read $($f.FullName) and fully execute it. Work only inside C:\hermes\home\jobs\marketing-dec14\. When finished, write a short report (what you created, file paths, checks run, anything unfinished) to $res." + $NL + $NL + "PARALLEL-RUN RULES: other Hermes jobs run at the same time as you. Write only the files your brief names, never touch other briefs' outputs, do not use the Hermes browser tool or any GUI unless your brief says so, and do not start other hermes jobs."
          if ($meta.site) { $prompt += " If your brief needs a browser, use your own headless browser with its own profile folder C:\hermes\home\jobs\browser-profiles\$job (never the shared profile), only on the site '$($meta.site)', never type passwords, card or ID details, and if the site has no saved login skip it and say so in the report." }
        }
        $pf = "$Dir\prompts\$job.prompt.txt"
        [System.IO.File]::WriteAllText($pf, $prompt, (New-Object System.Text.UTF8Encoding($false)))
        $p = Start-Process -FilePath 'hermes.exe' -ArgumentList @('chat', '-Q', '--query-file', ('"' + $pf + '"')) -WorkingDirectory $cwd -RedirectStandardOutput "$Dir\$job.log" -RedirectStandardError "$Dir\$job.err.log" -WindowStyle Hidden -PassThru
        $null = $p.Handle
        $running[$job] = @{ Proc = $p; Start = (Get-Date); Meta = $meta; Adopted = $false }
        $lastStart = Get-Date; $started = $true
        Log "START $job pid=$($p.Id) (running $($running.Count)/$effMax, RAM $ram%, $($d.why))"
        break
      }
      if (-not $started -and $why -eq '') { $why = 'pending briefs blocked by gui/site locks or browser cap' }
    }
  }
  SetStatus ("running=[{0}] max={1} (cfg {2}, fails30m {3}) RAM={4}% limit={5}% | {6}" -f (($running.Keys | Sort-Object) -join ','), $effMax, $cfgMax, $recent.Count, $ram, $ramLimit, $why)
  if ($stop -and $running.Count -eq 0) { Log 'STOP file and no running jobs, exiting'; exit 0 }
  Start-Sleep -Seconds 30
}
