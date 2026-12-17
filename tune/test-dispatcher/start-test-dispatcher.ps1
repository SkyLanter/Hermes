# start-test-dispatcher.ps1 - start the TEST worker + TEST dispatcher by hand (no service, no autostart).
# Test queue: C:\AI\shared\jobs-tune\queue . Jobs run only in profile hermes-tune on the NUC.
$TD = 'C:\AI\shared\hermes-tuning\test-dispatcher'
$pyw = 'C:\Users\skyla\AppData\Local\Programs\Python\Python314\pythonw.exe'
$procs = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'hermes-tuning\\test-dispatcher' }
if (-not ($procs | Where-Object { $_.CommandLine -match 'worker\.py' })) { Start-Process $pyw -ArgumentList "`"$TD\worker.py`"" -WorkingDirectory $TD -WindowStyle Hidden; 'test worker started' } else { 'test worker already running' }
Start-Sleep 3
if (-not ($procs | Where-Object { $_.CommandLine -match 'dispatcher\.py' })) { Start-Process $pyw -ArgumentList "`"$TD\dispatcher.py`"" -WorkingDirectory $TD -WindowStyle Hidden; 'test dispatcher started' } else { 'test dispatcher already running' }