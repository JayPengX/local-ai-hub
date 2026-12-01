# One-command setup on a fresh Windows PC.
#   powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 [-Model qwen3:8b] [-ModelsDir D:\AI\ollama\models] [-NoAutostart]
#
# Installs: Git, Python 3.12, uv, Ollama, cloudflared, gitleaks, Node.js (via winget)
# Creates:  .venv (hub), .venv-webui (Open WebUI), config.yaml (from the example)
# Downloads the default model, removes Ollama's own autostart (the hub controls it),
# installs the gitleaks pre-commit hook and registers the tray app at login.
param(
    [string]$Model = "",
    [string]$ModelsDir = "",
    [switch]$NoAutostart,
    [switch]$SkipWinget
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

function Refresh-Path {
    $env:Path = [Environment]::GetEnvironmentVariable('Path', 'Machine') + ';' + [Environment]::GetEnvironmentVariable('Path', 'User')
}
function Step($msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }

if (-not $SkipWinget) {
    Step "Installing tools with winget"
    $pkgs = 'Git.Git', 'Python.Python.3.12', 'astral-sh.uv', 'Ollama.Ollama', 'Cloudflare.cloudflared', 'Gitleaks.Gitleaks', 'OpenJS.NodeJS.LTS'
    foreach ($id in $pkgs) {
        winget list -e --id $id --accept-source-agreements *> $null
        if ($LASTEXITCODE -eq 0) { Write-Host "  $id already installed"; continue }
        winget install -e --id $id --silent --accept-package-agreements --accept-source-agreements --disable-interactivity
    }
    Refresh-Path
}

Step "Creating config.yaml"
if (-not (Test-Path config.yaml)) {
    Copy-Item config.example.yaml config.yaml
    Write-Host "  created config.yaml: edit domain, models_dir and default_model as needed"
} else { Write-Host "  config.yaml exists, leaving it alone" }

Step "Python environment for the hub (.venv)"
if (-not (Test-Path .venv\Scripts\python.exe)) { uv venv --python 3.12 .venv }
uv pip install --python .venv\Scripts\python.exe -e ".[tray,dev]"

Step "Open WebUI (.venv-webui)"
& powershell -ExecutionPolicy Bypass -File chat\install.ps1

Step "Ollama"
$startup = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\Startup\Ollama.lnk'
if (Test-Path $startup) { Remove-Item $startup; Write-Host "  removed Ollama's own autostart (the hub starts it)" }
Get-Process 'ollama app' -ErrorAction SilentlyContinue | Stop-Process -Force
$cfg = .venv\Scripts\python.exe -c "from hub.config import load; c=load(); print(c.model_server.default_model); print(c.resolve(c.model_server.models_dir) if c.model_server.models_dir else '')"
$cfgModel, $cfgDir = $cfg[0], $cfg[1]
if (-not $Model) { $Model = $cfgModel }
if (-not $ModelsDir) { $ModelsDir = $cfgDir }
$ollama = (Get-Command ollama -ErrorAction SilentlyContinue).Source
if (-not $ollama) { $ollama = Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe' }
if ($ModelsDir) { New-Item -ItemType Directory -Force $ModelsDir | Out-Null; $env:OLLAMA_MODELS = $ModelsDir }
$env:OLLAMA_HOST = '127.0.0.1:11434'
$server = $null
try { Invoke-RestMethod http://127.0.0.1:11434/api/version -TimeoutSec 2 | Out-Null } catch {
    $server = Start-Process $ollama -ArgumentList 'serve' -WindowStyle Hidden -PassThru
    Start-Sleep -Seconds 4
}
Write-Host "  pulling $Model into $ModelsDir"
& $ollama pull $Model
if ($server) { Stop-Process -Id $server.Id -Force -ErrorAction SilentlyContinue; Get-Process ollama -ErrorAction SilentlyContinue | Stop-Process -Force }

Step "Git hooks (gitleaks secret scan before every commit)"
if (Test-Path .git) { git config core.hooksPath .githooks; Write-Host "  hooks path set to .githooks" }

if (-not $NoAutostart) {
    Step "Tray app autostart at login"
    .venv\Scripts\python.exe -c "from pathlib import Path; from tray import autostart; autostart.enable(Path('config.yaml').resolve()); print('  registered:', autostart.command(Path('config.yaml').resolve()))"
}

Step "Checking config"
.venv\Scripts\python.exe -m hub check

Write-Host "`nDone. Start the tray app now with:" -ForegroundColor Green
Write-Host "  .venv\Scripts\pythonw.exe -m tray"
Write-Host "Then left-click the tray icon to turn the hub On, and open http://127.0.0.1:8080 to create the admin account."
