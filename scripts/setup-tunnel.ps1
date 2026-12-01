# Creates the Cloudflare Tunnel and DNS records for the hub (Phase A3).
# Run once, after `cloudflared tunnel login` (opens a browser to pick your domain).
#   powershell -ExecutionPolicy Bypass -File scripts\setup-tunnel.ps1
# Reads domain / hostnames / tunnel name from config.yaml and the registered apps.
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$py = Join-Path $root '.venv\Scripts\python.exe'

$info = & $py -c @"
import json
from hub.config import load
from hub.registry import load_all
c = load()
apps, _ = load_all(c.apps.manifests, c.resolve)
t = c.tunnel
hosts = [t.fqdn(t.chat_hostname), t.fqdn(t.dashboard_hostname)] + [t.fqdn(a.public_hostname) for a in apps if a.public_hostname]
print(json.dumps({'tunnel': t.tunnel, 'exe': t.exe, 'cred': str(c.resolve(t.credentials_file)), 'domain': t.domain, 'hosts': hosts}))
"@ | ConvertFrom-Json

$cf = $info.exe
if (-not (Get-Command $cf -ErrorAction SilentlyContinue)) { $cf = 'C:\Program Files (x86)\cloudflared\cloudflared.exe' }
$certPath = Join-Path $env:USERPROFILE '.cloudflared\cert.pem'
if (-not (Test-Path $certPath)) {
    Write-Host "Not logged in to Cloudflare yet. A browser will open: pick $($info.domain) and authorize." -ForegroundColor Yellow
    & $cf tunnel login
}

$credDir = Split-Path -Parent $info.cred
New-Item -ItemType Directory -Force $credDir | Out-Null
$existing = & $cf tunnel list --output json | ConvertFrom-Json | Where-Object { $_.name -eq $info.tunnel }
if (-not $existing) {
    Write-Host "Creating tunnel '$($info.tunnel)'"
    & $cf tunnel create --credentials-file $info.cred $info.tunnel
} elseif (-not (Test-Path $info.cred)) {
    throw "Tunnel '$($info.tunnel)' exists but its credentials file is missing at $($info.cred). Delete the tunnel in the Cloudflare dashboard (or run: cloudflared tunnel delete $($info.tunnel)) and run this again."
} else { Write-Host "Tunnel '$($info.tunnel)' already exists" }

foreach ($h in $info.hosts) {
    Write-Host "DNS: $h -> tunnel $($info.tunnel)"
    & $cf tunnel route dns --overwrite-dns $info.tunnel $h
}
Write-Host "`nDone. Next: set tunnel.enabled: true in config.yaml, set up Cloudflare Access (infra\README.md step 3), then deploy the offline page (scripts\deploy-worker.ps1)." -ForegroundColor Green
