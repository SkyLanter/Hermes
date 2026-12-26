$tasks = Get-ScheduledTask | Where-Object { $_.TaskName -match 'Hermes' }
foreach ($t in $tasks) {
  try {
    $p = $t.Principal
    $old = $p.RunLevel
    $p.RunLevel = 'Highest'
    Set-ScheduledTask -TaskName $t.TaskName -TaskPath $t.TaskPath -Principal $p -ErrorAction Stop | Out-Null
    Write-Output ("OK " + $t.TaskName + " " + $old + " -> Highest")
  } catch {
    Write-Output ("FAIL " + $t.TaskName + ": " + $_.Exception.Message)
  }
}
