"""Arbiter settings (the ``arbiter:`` and ``model_server:`` sections of config.yaml)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field

from .scheduler import SwapPolicy


class ModelServerSettings(BaseModel):
    kind: Literal["ollama", "openai"] = "ollama"
    exe: str = "ollama"
    host: str = "127.0.0.1"
    port: int = 11434
    models_dir: str | None = None
    default_model: str = "qwen3:8b"
    keep_alive: str = "30m"
    context_length: int = 8192
    env: dict[str, str] = Field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


class ArbiterSettings(BaseModel):
    host: str = "127.0.0.1"
    port: int = 8600
    max_concurrency: int = 1
    swap_policy: SwapPolicy = SwapPolicy.WARN
    default_priority: Literal["interactive", "normal", "background"] = "normal"
    default_client: str = "unknown"
    # VRAM the arbiter may hand out. "auto" = free VRAM at startup minus reserve.
    gpu_budget_mb: int | Literal["auto"] = "auto"
    gpu_reserve_mb: int = 400
    default_model_vram_mb: int = 5800
    queue_timeout_s: float = 300.0
    request_timeout_s: float = 900.0
    max_lease_seconds: float = 1800.0
    # model aliases clients may ask for, e.g. {"default": "qwen3:8b"}
    aliases: dict[str, str] = Field(default_factory=dict)
    # optional shared secret; when set, clients must send "Authorization: Bearer <key>"
    api_key: str | None = None

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"


class ArbiterConfigFile(BaseModel):
    model_config = {"extra": "ignore"}
    arbiter: ArbiterSettings = Field(default_factory=ArbiterSettings)
    model_server: ModelServerSettings = Field(default_factory=ModelServerSettings)


def load(path: str | Path | None) -> ArbiterConfigFile:
    if path and Path(path).exists():
        data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return ArbiterConfigFile.model_validate(data)
    return ArbiterConfigFile()
