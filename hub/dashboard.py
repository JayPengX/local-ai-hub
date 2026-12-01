"""Hub dashboard: status, VRAM, queue, leases, registered apps with start/stop, logs."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse

from arbiter import API_VERSION

from .access import AccessVerifier, came_through_tunnel

if TYPE_CHECKING:
    from .supervisor import Hub

STATIC = Path(__file__).parent / "static"


def create_dashboard(hub: Hub) -> FastAPI:
    app = FastAPI(title="Local AI Hub", docs_url=None, redoc_url=None, openapi_url=None)
    verifier = AccessVerifier(hub.cfg.tunnel.access)

    @app.middleware("http")
    async def access_guard(request: Request, call_next):
        if verifier.enabled and came_through_tunnel(request.headers) and request.url.path != "/health":
            token = request.headers.get("cf-access-jwt-assertion") or request.cookies.get(
                "CF_Authorization")
            claims = await run_in_threadpool(verifier.verify, token)
            if claims is None:
                return JSONResponse({"error": "Cloudflare Access login required"}, status_code=403)
            request.state.user = claims.get("email")
        resp = await call_next(request)
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Frame-Options"] = "DENY"
        return resp

    @app.get("/health")
    async def health():
        return {"ok": True, "state": hub.state.value}

    @app.get("/")
    async def index():
        return FileResponse(STATIC / "index.html")

    @app.get("/manifest.webmanifest")
    async def manifest():
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/icon.svg")
    async def icon():
        return FileResponse(STATIC / "icon.svg", media_type="image/svg+xml")

    @app.get("/api/status")
    async def status(request: Request):
        st = await run_in_threadpool(hub.status)
        st["arbiter_api_version"] = API_VERSION
        st["user"] = getattr(request.state, "user", None)
        st["chat_url"] = st["public_urls"].get("chat") or (
            hub.cfg.chat.url if hub.cfg.chat.enabled else None)
        return st

    @app.post("/api/apps/{name}/start")
    async def start_app(name: str):
        try:
            return await run_in_threadpool(hub.start_app, name)
        except KeyError:
            raise HTTPException(404, f"no app {name}") from None
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from None

    @app.post("/api/apps/{name}/stop")
    async def stop_app(name: str):
        try:
            return await run_in_threadpool(hub.stop_app, name)
        except KeyError:
            raise HTTPException(404, f"no app {name}") from None

    @app.get("/api/logs/{service}", response_class=PlainTextResponse)
    async def logs(service: str, lines: int = 200):
        names = set(hub.services) | {"hub"}
        if service not in names:
            raise HTTPException(404, "unknown service")
        return await run_in_threadpool(hub.tail_log, service, max(10, min(lines, 2000)))

    return app
