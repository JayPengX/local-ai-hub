# Installs (or upgrades) Open WebUI into its own virtualenv: .venv-webui
# Usage: powershell -ExecutionPolicy Bypass -File chat\install.ps1 [-Upgrade]
param([switch]$Upgrade)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    throw "uv is not installed. Run scripts\setup.ps1 first (or: winget install astral-sh.uv)."
}
$venv = Join-Path $root '.venv-webui'
if (-not (Test-Path (Join-Path $venv 'Scripts\python.exe'))) {
    uv venv --python 3.12 $venv
}
$uvArgs = @('pip', 'install', '--python', (Join-Path $venv 'Scripts\python.exe'))
if ($Upgrade) { $uvArgs += '--upgrade' }
$uvArgs += 'open-webui'
& uv @uvArgs
if ($LASTEXITCODE -ne 0) { throw "Open WebUI install failed" }
& (Join-Path $venv 'Scripts\python.exe') -c "import importlib.metadata as m; print('open-webui', m.version('open-webui'))"
