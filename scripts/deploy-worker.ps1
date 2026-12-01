# Deploys the offline-page Worker on every public hostname of the hub (Phase A3).
#   powershell -ExecutionPolicy Bypass -File scripts\deploy-worker.ps1
# First run opens a browser for `wrangler login`.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root '.venv\Scripts\python.exe'

$routes = & $py -c @"
from hub.config import load
from hub.registry import load_all
c = load()
apps, _ = load_all(c.apps.manifests, c.resolve)
t = c.tunnel
hosts = [t.fqdn(t.chat_hostname), t.fqdn(t.dashboard_hostname)] + [t.fqdn(a.public_hostname) for a in apps if a.public_hostname]
print('routes = [')
for h in hosts:
    print(f'  {{ pattern = \"{h}/*\", zone_name = \"{t.domain}\" }},')
print(']')
"@
$worker = Join-Path $root 'infra\worker'
$template = Get-Content (Join-Path $worker 'wrangler.template.toml') -Raw
$template.Replace('# ROUTES_PLACEHOLDER', ($routes -join "`n")) | Set-Content (Join-Path $worker 'wrangler.toml') -Encoding utf8
Write-Host "Routes:`n$($routes -join "`n")"
Push-Location $worker
try {
    if (-not (Test-Path node_modules)) { npm install --no-fund --no-audit }
    npx wrangler whoami *> $null
    if ($LASTEXITCODE -ne 0) { npx wrangler login }
    npx wrangler deploy
} finally { Pop-Location }
