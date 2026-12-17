
$ErrorActionPreference = 'Stop'
$cfg = 'C:\AI\device-router\config.json'
Copy-Item $cfg 'C:\AI\device-router\config.json.bak-20261216-scargate' -Force
$j = Get-Content $cfg -Raw | ConvertFrom-Json
"before scar gate = $($j.devices.scar.ram_gate_pct)"
$j.devices.scar.ram_gate_pct = 85
$j | ConvertTo-Json -Depth 6 | Set-Content $cfg -Encoding UTF8
$k = Get-Content $cfg -Raw | ConvertFrom-Json
"after nuc=$($k.devices.nuc.ram_gate_pct) scar=$($k.devices.scar.ram_gate_pct) acer=$($k.devices.acer.ram_gate_pct) enabled=$($k.enabled)"
Get-Item 'C:\AI\device-router\config.json.bak-20261216-scargate' | % { "backup $($_.FullName) $($_.Length) bytes" }
