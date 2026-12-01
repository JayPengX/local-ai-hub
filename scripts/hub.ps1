# Start/stop helpers.
#   scripts\hub.ps1 tray     # start the tray app (normal way to use the hub)
#   scripts\hub.ps1 run      # run the hub in this console; Ctrl+C turns it Off
#   scripts\hub.ps1 status   # print arbiter status (hub must be On)
#   scripts\hub.ps1 check    # validate config.yaml and app manifests
param([Parameter(Mandatory)][ValidateSet('tray', 'run', 'status', 'check')][string]$Command)
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
switch ($Command) {
    'tray' { Start-Process (Join-Path $root '.venv\Scripts\pythonw.exe') -ArgumentList '-m', 'tray' -WorkingDirectory $root }
    'run' { & .venv\Scripts\python.exe -m hub run }
    'status' {
        try { Invoke-RestMethod http://127.0.0.1:8600/arbiter/status | ConvertTo-Json -Depth 6 }
        catch { Write-Host "Hub is off (arbiter not reachable)." }
    }
    'check' { & .venv\Scripts\python.exe -m hub check }
}
