"""Model-server backends (Ollama today; anything with the same two calls works)."""

from __future__ import annotations

import logging

import httpx

from .scheduler import LoadedModel

log = logging.getLogger("arbiter.backend")


class OllamaBackend:
    """Talks to Ollama's native API for load state and unloading.

    Chat/completions traffic is proxied separately through Ollama's
    OpenAI-compatible ``/v1`` endpoints by :mod:`arbiter.app`.
    """

    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self._client = httpx.AsyncClient(base_url=self.base_url, timeout=30.0, transport=transport)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def loaded_models(self) -> list[LoadedModel]:
        r = await self._client.get("/api/ps")
        r.raise_for_status()
        out = []
        for m in r.json().get("models", []) or []:
            vram = int(m.get("size_vram") or 0) // (1024 * 1024)
            out.append(LoadedModel(name=m.get("name") or m.get("model"), vram_mb=vram))
        return out

    async def model_sizes(self) -> dict[str, int]:
        """Installed models and their file size in MB (a good first guess of their VRAM)."""
        r = await self._client.get("/api/tags")
        r.raise_for_status()
        return {m["name"]: int(m.get("size") or 0) // (1024 * 1024) for m in r.json().get("models", []) or []}

    async def unload(self, model: str) -> None:
        r = await self._client.post(
            "/api/generate", json={"model": model, "keep_alive": 0}, timeout=60.0
        )
        if r.status_code >= 400:
            log.warning("unload %s -> HTTP %s %s", model, r.status_code, r.text[:200])

    async def unload_all(self) -> None:
        for m in await self.loaded_models():
            await self.unload(m.name)

    async def preload(self, model: str, keep_alive: str | int | None = None) -> None:
        body: dict = {"model": model}
        if keep_alive is not None:
            body["keep_alive"] = keep_alive
        r = await self._client.post("/api/generate", json=body, timeout=600.0)
        r.raise_for_status()

    async def healthy(self) -> bool:
        try:
            r = await self._client.get("/api/version", timeout=3.0)
            return r.status_code == 200
        except httpx.HTTPError:
            return False


class NullBackend:
    """For a generic OpenAI-compatible server with no load/unload API."""

    async def loaded_models(self) -> list[LoadedModel]:
        return []

    async def unload(self, model: str) -> None:
        return None
