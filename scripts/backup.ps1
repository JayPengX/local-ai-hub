# Back up the hub's data (Open WebUI chats/users/settings, hub state, secrets) to a zip.
#   powershell -ExecutionPolicy Bypass -File scripts\backup.ps1 [-Destination "$env:OneDrive\Backups\local-ai-hub"] [-Keep 10]
# Turn the hub Off first for a fully consistent copy of the chat database.
param(
    [string]$Destination = (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'local-ai-hub-backups'),
    [int]$Keep = 10
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$data = Join-Path $root 'data'
if (-not (Test-Path $data)) { throw "No data folder at $data" }
if (Get-Process -Name 'open-webui' -ErrorAction SilentlyContinue) {
    Write-Warning "Open WebUI is running; turn the hub Off for a consistent backup."
}
New-Item -ItemType Directory -Force $Destination | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$zip = Join-Path $Destination "local-ai-hub-$stamp.zip"
$staging = Join-Path $env:TEMP "local-ai-hub-backup-$stamp"
# Skip caches and logs: they can be regenerated.
robocopy $data $staging /E /XD hf-cache logs cache /NFL /NDL /NJH /NJS /NP | Out-Null
Compress-Archive -Path (Join-Path $staging '*') -DestinationPath $zip
Remove-Item -Recurse -Force $staging
Write-Host "Backup written: $zip"
Get-ChildItem $Destination -Filter 'local-ai-hub-*.zip' | Sort-Object LastWriteTime -Descending |
    Select-Object -Skip $Keep | Remove-Item -Force
