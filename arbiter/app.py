"""FastAPI app: OpenAI-compatible pass-through + scheduling + status + leases."""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from . import API_VERSION
from .backend import NullBackend, OllamaBackend
from .gpu import gpu_info
from .scheduler import (
    GpuScheduler,
    ModelBackend,
    Priority,
    SchedulerConfig,
    SchedulerError,
)
from .settings import ArbiterConfigFile

log = logging.getLogger("arbiter")

SCHEDULED_PATHS = ("chat/completions", "completions", "embeddings")
HOP_HEADERS = {"content-length", "transfer-encoding", "connection", "content-encoding", "keep-alive"}


def _err(status: int, message: str, kind: str = "arbiter_error", headers: dict | None = None):
    return JSONResponse(
        {"error": {"message": message, "type": kind, "code": status}},
        status_code=status,
        headers=headers,
    )


class LeaseRequest(BaseModel):
    client: str
    vram_mb: int = Field(gt=0)
    priority: str = "background"
    max_seconds: float = Field(default=300, gt=0)
    wait_s: float = Field(default=0, ge=0, le=600)


class PreloadRequest(BaseModel):
    model: str | None = None


def compute_budget(cfg: ArbiterConfigFile, loaded_vram_mb: int = 0) -> int:
    a = cfg.arbiter
    if isinstance(a.gpu_budget_mb, int):
        return a.gpu_budget_mb
    info = gpu_info()
    if info is None:
        return 6000
    # free VRAM right now, plus whatever our own model already occupies
    return max(1000, info.free_mb + loaded_vram_mb - a.gpu_reserve_mb)


def create_app(
    cfg: ArbiterConfigFile,
    backend: ModelBackend | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
    sync_interval_s: float = 10.0,
) -> FastAPI:
    a, ms = cfg.arbiter, cfg.model_server
    if backend is None:
        backend = OllamaBackend(ms.url) if ms.kind == "ollama" else NullBackend()
    sched_cfg = SchedulerConfig(
        max_concurrency=a.max_concurrency,
        swap_policy=a.swap_policy,
        budget_mb=6000,
        default_model_vram_mb=a.default_model_vram_mb,
        queue_timeout_s=a.queue_timeout_s,
        max_lease_seconds=a.max_lease_seconds,
    )
    scheduler = GpuScheduler(backend, sched_cfg)
    default_priority = Priority.parse(a.default_priority, Priority.NORMAL)
    started_at = time.time()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.upstream = httpx.AsyncClient(
            base_url=ms.url,
            timeout=httpx.Timeout(a.request_timeout_s, connect=10.0),
            transport=upstream_transport,
        )
        loaded = 0
        try:
            models = await backend.loaded_models()
            if models:
                scheduler.loaded_model, scheduler.loaded_vram_mb = models[0].name, models[0].vram_mb
                loaded = models[0].vram_mb
        except Exception:
            pass
        try:  # first guess for models never loaded yet: file size + room for the context
            sizes = await backend.model_sizes() if hasattr(backend, "model_sizes") else {}
            for name, mb in sizes.items():
                if mb:
                    scheduler.model_vram.setdefault(name, int(mb * 1.15) + 300)
        except Exception:
            pass
        sched_cfg.budget_mb = compute_budget(cfg, loaded)
        log.info("GPU budget for the arbiter: %s MB", sched_cfg.budget_mb)
        scheduler.start()
        stop = asyncio.Event()

        async def sync_loop():
            while not stop.is_set():
                await scheduler.sync_with_backend()
                try:
                    await asyncio.wait_for(stop.wait(), timeout=sync_interval_s)
                except TimeoutError:
                    pass

        syncer = asyncio.create_task(sync_loop())
        try:
            yield
        finally:
            stop.set()
            syncer.cancel()
            await scheduler.stop()
            await app.state.upstream.aclose()

    app = FastAPI(title="GPU Arbiter", version=API_VERSION, lifespan=lifespan)
    app.state.scheduler = scheduler
    app.state.cfg = cfg

    @app.middleware("http")
    async def version_and_auth(request: Request, call_next):
        if a.api_key and request.url.path not in ("/health",):
            auth = request.headers.get("authorization", "")
            if auth != f"Bearer {a.api_key}":
                resp = _err(401, "missing or wrong arbiter API key", "auth_error")
                resp.headers["X-Arbiter-Version"] = API_VERSION
                return resp
        resp = await call_next(request)
        resp.headers["X-Arbiter-Version"] = API_VERSION
        return resp

    # --------------------------------------------------------------- helpers
    def resolve_model(name: str | None) -> str:
        name = name or "default"
        if name == "default" and "default" not in a.aliases:
            return ms.default_model
        return a.aliases.get(name, name)

    async def proxy_llm(request: Request, path: str, client: str, priority: Priority):
        try:
            body = await request.json()
        except Exception:
            return _err(400, "request body must be JSON", "invalid_request_error")
        if not isinstance(body, dict):
            return _err(400, "request body must be a JSON object", "invalid_request_error")
        model = resolve_model(body.get("model"))
        body["model"] = model
        stream = bool(body.get("stream"))
        t0 = time.monotonic()
        try:
            ticket = await scheduler.acquire_llm(client, priority, model)
        except SchedulerError as exc:
            headers = {"Retry-After": "15"} if exc.status_code == 503 else None
            return _err(exc.status_code, str(exc), type(exc).__name__, headers)
        waited_ms = int((time.monotonic() - t0) * 1000)
        meta = {
            "X-Arbiter-Client": client,
            "X-Arbiter-Priority": priority.label,
            "X-Arbiter-Model": model,
            "X-Arbiter-Queue-Ms": str(waited_ms),
        }
        if ticket.warnings:
            meta["X-Arbiter-Warning"] = "; ".join(ticket.warnings)
        upstream: httpx.AsyncClient = request.app.state.upstream
        released = False

        def release():
            nonlocal released
            if not released:
                released = True
                scheduler.release_llm(ticket)

        try:
            req = upstream.build_request("POST", f"/v1/{path}", json=body)
            r = await upstream.send(req, stream=stream)
        except httpx.HTTPError as exc:
            release()
            return _err(502, f"model server unreachable: {exc}", "upstream_error", meta)
        headers = {k: v for k, v in r.headers.items() if k.lower() not in HOP_HEADERS}
        headers.update(meta)
        if not stream:
            release()
            return Response(r.content, status_code=r.status_code, headers=headers)

        async def body_iter():
            try:
                async for chunk in r.aiter_raw():
                    yield chunk
            finally:
                await r.aclose()
                release()

        return StreamingResponse(body_iter(), status_code=r.status_code, headers=headers)

    def client_and_priority(request: Request, client: str | None, priority: str | None):
        client = client or request.headers.get("x-client") or a.default_client
        prio = Priority.parse(priority or request.headers.get("x-priority"), default_priority)
        return client, prio

    # ---------------------------------------------------------------- routes
    @app.get("/health")
    async def health():
        return {"ok": True, "version": API_VERSION}

    async def list_models(request: Request):
        upstream: httpx.AsyncClient = request.app.state.upstream
        try:
            r = await upstream.get("/v1/models")
            data = r.json()
        except Exception as exc:
            return _err(502, f"model server unreachable: {exc}", "upstream_error")
        models = data.get("data", []) if isinstance(data, dict) else []
        known = {m.get("id") for m in models}
        for alias, target in a.aliases.items():
            if alias not in known:
                models.append({"id": alias, "object": "model", "owned_by": f"alias:{target}"})
        return {"object": "list", "data": models}

    @app.get("/v1/models")
    async def models_plain(request: Request):
        return await list_models(request)

    @app.get("/c/{client}/{priority}/v1/models")
    async def models_routed(request: Request, client: str, priority: str):
        return await list_models(request)

    @app.post("/v1/{path:path}")
    async def llm_plain(request: Request, path: str):
        if path not in SCHEDULED_PATHS:
            return _err(404, f"/v1/{path} is not supported by the arbiter", "not_found")
        try:
            client, prio = client_and_priority(request, None, None)
        except ValueError as exc:
            return _err(400, str(exc), "invalid_request_error")
        return await proxy_llm(request, path, client, prio)

    @app.post("/c/{client}/{priority}/v1/{path:path}")
    async def llm_routed(request: Request, client: str, priority: str, path: str):
        """Same as /v1/... but client and priority come from the URL.

        Lets apps that cannot set headers (e.g. Open WebUI) be tagged by route.
        """
        if path not in SCHEDULED_PATHS:
            return _err(404, f"/v1/{path} is not supported by the arbiter", "not_found")
        try:
            client, prio = client_and_priority(request, client, priority)
        except ValueError as exc:
            return _err(400, str(exc), "invalid_request_error")
        return await proxy_llm(request, path, client, prio)

    @app.get("/arbiter/status")
    async def status():
        info = gpu_info()
        healthy = await backend.healthy() if hasattr(backend, "healthy") else None
        return {
            "api_version": API_VERSION,
            "uptime_s": round(time.time() - started_at),
            "model_server": {"kind": ms.kind, "url": ms.url, "healthy": healthy,
                             "default_model": ms.default_model},
            "gpu": info.as_dict() if info else None,
            **scheduler.status(),
            "recent_events": scheduler.events[-20:],
        }

    @app.post("/arbiter/lease")
    async def lease_create(req: LeaseRequest):
        try:
            prio = Priority.parse(req.priority, Priority.BACKGROUND)
            lease = await scheduler.request_lease(
                req.client, req.vram_mb, prio, req.max_seconds, wait_s=req.wait_s
            )
        except ValueError as exc:
            return _err(400, str(exc), "invalid_request_error")
        except SchedulerError as exc:
            return _err(exc.status_code, str(exc), type(exc).__name__)
        return JSONResponse(lease.as_dict(), status_code=200 if lease.status == "granted" else 202)

    @app.get("/arbiter/lease/{lease_id}")
    async def lease_get(lease_id: str, wait_s: float = 0):
        try:
            lease = await scheduler.wait_lease(lease_id, min(max(wait_s, 0), 600))
        except SchedulerError as exc:
            return _err(exc.status_code, str(exc), type(exc).__name__)
        return JSONResponse(lease.as_dict(), status_code=200 if lease.status == "granted" else 202)

    @app.delete("/arbiter/lease/{lease_id}")
    async def lease_delete(lease_id: str):
        try:
            return scheduler.release_lease(lease_id).as_dict()
        except SchedulerError as exc:
            return _err(exc.status_code, str(exc), type(exc).__name__)

    @app.post("/arbiter/preload")
    async def preload(req: PreloadRequest):
        """Load a model now (used by the hub at switch-on so the first chat is fast)."""
        model = resolve_model(req.model)
        if not hasattr(backend, "preload"):
            return {"ok": False, "reason": "backend cannot preload"}
        try:
            ticket = await scheduler.acquire_llm("hub", Priority.NORMAL, model)
        except SchedulerError as exc:
            return _err(exc.status_code, str(exc), type(exc).__name__)
        try:
            await backend.preload(model, ms.keep_alive)
        except Exception as exc:
            return _err(502, f"preload failed: {exc}", "upstream_error")
        finally:
            scheduler.release_llm(ticket)
        await scheduler.sync_with_backend()
        return {"ok": True, "model": model, "vram_mb": scheduler.loaded_vram_mb}

    @app.post("/arbiter/unload")
    async def unload_all():
        """Unload every model (used by the hub at switch-off)."""
        if scheduler.active:
            return _err(409, "requests are still running", "busy")
        models = []
        try:
            models = [m.name for m in await backend.loaded_models()]
            for m in models:
                await backend.unload(m)
        except Exception as exc:
            return _err(502, f"unload failed: {exc}", "upstream_error")
        scheduler.loaded_model, scheduler.loaded_vram_mb = None, 0
        return {"ok": True, "unloaded": models}

    return app
