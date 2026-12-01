"""Generate the cloudflared ingress config from the hub config and registered apps.

Only the chat UI, the dashboard and registered apps are routed. The model
server and the arbiter are never exposed.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from .config import HubConfig
from .registry import AppManifest

FORBIDDEN_PORTS_NOTE = "model server and arbiter ports are never routed through the tunnel"


def ingress_rules(cfg: HubConfig, apps: list[AppManifest]) -> list[dict]:
    t = cfg.tunnel
    forbidden = {cfg.model_server.port, cfg.arbiter.port}
    rules = []
    if cfg.chat.enabled:
        rules.append({"hostname": t.fqdn(t.chat_hostname), "service": cfg.chat.url})
    rules.append({"hostname": t.fqdn(t.dashboard_hostname), "service": cfg.dashboard.url})
    for app in apps:
        if app.public_hostname:
            rules.append({"hostname": t.fqdn(app.public_hostname),
                          "service": app.local_url.rstrip("/")})
    for r in rules:
        port = int(r["service"].rsplit(":", 1)[-1].split("/")[0])
        if port in forbidden:
            raise ValueError(f"refusing to route {r['hostname']}: {FORBIDDEN_PORTS_NOTE}")
    rules.append({"service": "http_status:404"})
    return rules


def write_config(cfg: HubConfig, apps: list[AppManifest]) -> Path:
    t = cfg.tunnel
    out = cfg.data_dir / "cloudflared" / "config.yml"
    out.parent.mkdir(parents=True, exist_ok=True)
    doc = {
        "tunnel": t.tunnel,
        "credentials-file": str(cfg.resolve(t.credentials_file)),
        "metrics": t.metrics,
        "no-autoupdate": True,
        "ingress": ingress_rules(cfg, apps),
    }
    out.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    return out


def public_urls(cfg: HubConfig, apps: list[AppManifest]) -> dict[str, str]:
    t = cfg.tunnel
    if not t.enabled:
        return {}
    urls = {"chat": f"https://{t.fqdn(t.chat_hostname)}",
            "dashboard": f"https://{t.fqdn(t.dashboard_hostname)}"}
    for app in apps:
        if app.public_hostname:
            urls[app.name] = f"https://{t.fqdn(app.public_hostname)}"
    return urls
