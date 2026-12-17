# slack-watch.ps1 - makes the parallel Hermes jobs visible in Slack #retard-hermes (Boss, Dec 14 2026 11:53 PM PT).
# Watches games + marketing-dec14 status/logs; posts as Hermes's Slack bot. Token read from C:\hermes\home\.env at runtime, never printed/logged.
# Stop: create C:\hermes\home\jobs\slack\STOP
$ErrorActionPreference = 'Continue'
$J = 'C:\hermes\home\jobs'; $S = "$J\slack"; $CH = 'C0CQTK01328'
New-Item -ItemType Directory -Force -Path $S | Out-Null
$LOG = "$S\watch.log"
function Log($m) { Add-Content $LOG ("{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $m) }
$dup = Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.CommandLine -match 'slack-watch\.ps1' }
if ($dup) { exit 0 }
function Get-Tok { foreach ($l in Get-Content 'C:\hermes\home\.env') { if ($l -match '^\s*SLACK_BOT_TOKEN\s*=\s*"?([^"\s]+)"?') { return $Matches[1] } } ; return $null }
function Scrub($t) {
  if (-not $t) { return '' }
  $t = $t -replace 'xox[a-zA-Z]-[A-Za-z0-9-]+', '[redacted]'
  $t = $t -replace '(sk|pk|rk|ghp|gho|github_pat|vcp|AKIA)[-_A-Za-z0-9]{12,}', '[redacted]'
  $t = $t -replace '[A-Za-z0-9+/_=-]{32,}', '[redacted]'
  $t = $t -replace '(?im)^.*(password|passwd|api[_ -]?key|secret|token|\bpin\b|vault_pin|bearer|authorization).*$', '[line redacted]'
  if ($t.Length -gt 2800) { $t = $t.Substring(0, 2800) + ' ...' }
  return $t
}
function Post($text, $thread) {
  $tok = Get-Tok; if (-not $tok) { Log 'no bot token in .env'; return $null }
  $b = @{ channel = $CH; text = (Scrub $text); unfurl_links = $false }
  if ($thread) { $b.thread_ts = $thread }
  try {
    $r = Invoke-RestMethod -Uri 'https://slack.com/api/chat.postMessage' -Method Post -Headers @{ Authorization = ('Bearer ' + $tok) } -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes(($b | ConvertTo-Json -Compress)))
    if ($r.ok) { return $r.ts } else { Log ('post failed: ' + $r.error); return $null }
  } catch { Log ('post error: ' + $_.Exception.Message); return $null }
}
$Q = @(
  @{ n = 'games'; dir = "$J\games"; icon = ':video_game:' },
  @{ n = 'marketing'; dir = "$J\marketing-dec14"; icon = ':mega:' }
)
$stFile = "$S\state.json"
$st = @{}
if (Test-Path $stFile) { (Get-Content $stFile -Raw | ConvertFrom-Json).PSObject.Properties | ForEach-Object { $st[$_.Name] = @{ ts = $_.Value.ts; q = $_.Value.q; last = [datetime]$_.Value.last; fin = [bool]$_.Value.fin } } }
$held = @{}
function Save { $o = @{}; foreach ($k in $st.Keys) { $o[$k] = @{ ts = $st[$k].ts; q = $st[$k].q; last = $st[$k].last.ToString('s'); fin = $st[$k].fin } }; ($o | ConvertTo-Json -Depth 4) | Set-Content $stFile }
function Pretty($job) { $p = $job -split '-', 2; if ($p.Count -lt 2) { return $job }; $p[0] + ' ' + ((Get-Culture).TextInfo.ToTitleCase($p[1].Replace('-', ' '))) }
function ResPath($q, $job) { if ($q.n -eq 'games') { return $q.dir + '\' + ($job -replace '^G\d+-', '') + '.result.md' } else { return $q.dir + '\' + $job + '.result.md' } }
function Tail($p, $n) { if (Test-Path $p) { return ((Get-Content $p -Tail $n -ErrorAction SilentlyContinue) -join "\n").Replace('\n', [Environment]::NewLine) } ; return '' }
$NL = [Environment]::NewLine
Log "watcher started pid=$PID"
while (-not (Test-Path "$S\STOP")) {
  foreach ($q in $Q) {
    $status = (Get-Content "$($q.dir)\status.txt" -ErrorAction SilentlyContinue) -join ' '
    $running = @(); if ($status -match 'running=\[([^\]]*)\]') { $running = @($Matches[1] -split ',' | Where-Object { $_ }) }
    $maxv = ''; if ($status -match 'max=(\d+)') { $maxv = $Matches[1] }
    foreach ($job in $running) {
      if (-not $st.ContainsKey($job)) {
        $ts = Post ("$($q.icon) *$(Pretty $job)* running ($($q.n) queue, $($running.Count)/$maxv running). Updates in this thread every ~12 min.") $null
        if ($ts) { $st[$job] = @{ ts = $ts; q = $q.n; last = (Get-Date); fin = $false }; Save; Log "thread $job" }
      } elseif (-not $st[$job].fin -and ((Get-Date) - $st[$job].last).TotalMinutes -ge 12) {
        $slug = $job -replace '^G\d+-', ''
        $files = ''
        if ($q.n -eq 'games' -and (Test-Path "$($q.dir)\out\$slug")) { $fl = @(Get-ChildItem "$($q.dir)\out\$slug" -Recurse -File -ErrorAction SilentlyContinue); $files = "$($fl.Count) files in out\$($slug): " + (($fl | Select-Object -First 12 | ForEach-Object Name) -join ', ') }
        elseif ($q.n -eq 'marketing') { $fl = @(Get-ChildItem $q.dir -Recurse -File -ErrorAction SilentlyContinue | Where-Object { $_.LastWriteTime -gt (Get-Date).AddMinutes(-15) -and $_.Name -notmatch 'status|runner\.log|prompt' }); $files = "recently written: " + (($fl | Select-Object -First 12 | ForEach-Object Name) -join ', ') }
        $mins = ''
        $lt = Tail "$($q.dir)\$job.log" 5
        $txt = "Progress: still working. $files"; if ($lt) { $txt += $NL + 'Log tail:' + $NL + $lt }
        [void](Post $txt $st[$job].ts); $st[$job].last = (Get-Date); Save
      }
    }
    foreach ($job in @($st.Keys)) {
      $e = $st[$job]
      if ($e.q -ne $q.n -or $e.fin -or ($running -contains $job)) { continue }
      if (-not (Test-Path "$($q.dir)\$job.done")) { continue }
      $done = Get-Content "$($q.dir)\$job.done" -Raw
      $res = ResPath $q $job
      $ok = ($done -match 'exit=0') -and ($done -notmatch 'attempts=')
      $txt = ''
      if ($ok) { $txt = ':white_check_mark: Finished.' } else { $txt = ':x: FAILED (' + $done.Trim() + ')' }
      if (Test-Path $res) { $txt += $NL + 'Result summary:' + $NL + ((Get-Content $res -TotalCount 15) -join $NL) }
      if (-not $ok) { $et = Tail "$($q.dir)\$job.err.log" 8; if ($et) { $txt += $NL + 'Error tail:' + $NL + $et } }
      if ($q.n -eq 'games') {
        $slug = $job -replace '^G\d+-', ''
        $rep = Get-ChildItem "$($q.dir)\out\$slug" -Recurse -Filter report.json -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($rep) { $p = (Get-Content $rep.FullName -Raw | ConvertFrom-Json).pass; $txt += $NL + 'Headless QA: ' + ($(if ($p) { 'PASS' } else { 'FAIL' })) }
        if (Test-Path "$($q.dir)\out\$slug\index.html") { $txt += $NL + "Play locally: $($q.dir)\out\$slug\index.html" }
      }
      [void](Post $txt $e.ts); $e.fin = $true; Save; Log "final $job"
    }
    if ($status -match '\| (RAM [^|]*|subs paused[^|]*)$') {
      $why = $Matches[1]
      $pending = @(Get-ChildItem "$($q.dir)\briefs" -File -ErrorAction SilentlyContinue | Where-Object { $_.Extension -ne '.meta' -and -not (Test-Path "$($q.dir)\$($_.BaseName).done") -and ($running -notcontains $_.BaseName) })
      if ($pending.Count -gt 0 -and ((-not $held.ContainsKey($q.n)) -or ((Get-Date) - $held[$q.n]).TotalMinutes -ge 30)) {
        $last = $running | Where-Object { $st.ContainsKey($_) } | Select-Object -Last 1
        $th = $null; if ($last) { $th = $st[$last].ts }
        [void](Post (":hourglass: $($q.n) queue: $($pending.Count) job(s) waiting to start - held back ($why).") $th)
        $held[$q.n] = Get-Date
      }
    }
  }
  Start-Sleep -Seconds 60
}
Log 'STOP file, exiting'
