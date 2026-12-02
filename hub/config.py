"""Hub configuration (config.yaml). See config.example.yaml for every option."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from arbiter.settings import ArbiterSettings, ModelServerSettings

REPO_ROOT = Path(__file__).resolve().parents[1]


class HubSettings(BaseModel):
    data_dir: str = "data"
    keep_awake_while_on: bool = True
    start_timeout_s: float = 240.0
    stop_timeout_s: float = 45.0
    preload_default_model: bool = True
    watchdog_interval_s: float = 15.0
    # VRAM (MB) above the pre-On baseline still counted as "freed" after Off
    vram_free_tolerance_mb: int = 300
    # localhost port the tray listens on so shortcuts can say "turn on and open X"
    control_port: int = 8602


class ChatSettings(BaseModel):
    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = 8080
    # executable of the Open WebUI install (created by chat/install.ps1)
    exe: str = ".venv-webui/Scripts/open-webui.exe"
    client_name: str = "open-webui"
    priority: Literal["interactive", "normal", "background"] = "interactive"
    env: dict[str, str] = Field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


class DashboardSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8601

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


class AccessSettings(BaseModel):
    """Cloudflare Access JWT check for requests that arrive through the tunnel."""

    team_domain: str | None = None  # e.g. "myteam.cloudflareaccess.com"
    audiences: list[str] = Field(default_factory=list)  # Access application AUD tags


class TunnelSettings(BaseModel):
    enabled: bool = False
    exe: str = "cloudflared"
    tunnel: str = "local-ai-hub"  # tunnel name or UUID
    credentials_file: str = "data/cloudflared/tunnel.json"
    domain: str = "example.com"
    chat_hostname: str = "ai"
    dashboard_hostname: str = "hub"
    metrics: str = "127.0.0.1:20241"
    access: AccessSettings = Field(default_factory=AccessSettings)

    def fqdn(self, sub: str) -> str:
        return f"{sub}.{self.domain}"


class AppsSettings(BaseModel):
    manifests: list[str] = Field(default_factory=list)


class HubConfig(BaseModel):
    model_config = {"extra": "ignore"}

    hub: HubSettings = Field(default_factory=HubSettings)
    model_server: ModelServerSettings = Field(default_factory=ModelServerSettings)
    arbiter: ArbiterSettings = Field(default_factory=ArbiterSettings)
    chat: ChatSettings = Field(default_factory=ChatSettings)
    dashboard: DashboardSettings = Field(default_factory=DashboardSettings)
    tunnel: TunnelSettings = Field(default_factory=TunnelSettings)
    apps: AppsSettings = Field(default_factory=AppsSettings)

    # filled by load()
    path: Path | None = None

    @property
    def root(self) -> Path:
        return self.path.parent if self.path else REPO_ROOT

    def resolve(self, p: str | Path) -> Path:
        p = Path(p)
        return p if p.is_absolute() else (self.root / p)

    @property
    def data_dir(self) -> Path:
        return self.resolve(self.hub.data_dir)

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"


def load(path: str | Path | None = None) -> HubConfig:
    path = Path(path) if path else REPO_ROOT / "config.yaml"
    data = {}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    cfg = HubConfig.model_validate(data)
    cfg.path = path.resolve()
    return cfg
