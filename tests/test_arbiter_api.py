"""HTTP layer of the arbiter against a mocked OpenAI-compatible model server."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from arbiter import API_VERSION
from arbiter.app import create_app
from arbiter.scheduler import LoadedModel
from arbiter.settings import ArbiterConfigFile


class FakeBackend:
    def __init__(self):
        self.loaded: list[LoadedModel] = []
        self.unloads: list[str] = []

    async def loaded_models(self):
        return list(self.loaded)

    async def unload(self, model):
        self.unloads.append(model)
        self.loaded = [m for m in self.loaded if m.name != model]

    async def healthy(self):
        return True


def upstream(seen: list[dict], delay: float = 0.0):
    async def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"object": "list",
                                             "data": [{"id": "qwen3:8b", "object": "model"}]})
        body = json.loads(request.content)
        seen.append({"path": request.url.path, "body": body})
        if delay:
            await asyncio.sleep(delay)
        if body.get("stream"):
            chunks = [
                b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n',
                b'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n',
                b"data: [DONE]\n\n",
            ]

            class Chunks(httpx.AsyncByteStream):
                async def __aiter__(self):
                    for ch in chunks:
                        yield ch

            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  stream=Chunks())
        return httpx.Response(200, json={
            "id": "x", "object": "chat.completion", "model": body["model"],
            "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"}}],
        })

    return httpx.MockTransport(handler)


def make_cfg(**arbiter) -> ArbiterConfigFile:
    data = {
        "arbiter": {"gpu_budget_mb": 6000, "aliases": {"default": "qwen3:8b",
                                                       "show": "qwen3:8b"}, **arbiter},
        "model_server": {"default_model": "qwen3:8b"},
    }
    return ArbiterConfigFile.model_validate(data)


@pytest.fixture
def seen():
    return []


@pytest.fixture
async def client(seen):
    app = create_app(make_cfg(), backend=FakeBackend(), upstream_transport=upstream(seen))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://arb") as c:
            c.app = app
            yield c


async def test_chat_passthrough_resolves_alias(client, seen):
    r = await client.post("/v1/chat/completions",
                          json={"model": "default", "messages": [{"role": "user", "content": "x"}]},
                          headers={"X-Client": "tester", "X-Priority": "background"})
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "hi"
    assert seen[0]["body"]["model"] == "qwen3:8b"
    assert r.headers["x-arbiter-version"] == API_VERSION
    assert r.headers["x-arbiter-client"] == "tester"
    assert r.headers["x-arbiter-priority"] == "background"


async def test_route_prefix_sets_client_and_priority(client):
    r = await client.post("/c/open-webui/interactive/v1/chat/completions",
                          json={"model": "qwen3:8b", "messages": []})
    assert r.headers["x-arbiter-client"] == "open-webui"
    assert r.headers["x-arbiter-priority"] == "interactive"


async def test_streaming_passthrough(client):
    async with client.stream("POST", "/v1/chat/completions",
                             json={"model": "qwen3:8b", "stream": True, "messages": []}) as r:
        body = b"".join([c async for c in r.aiter_raw()])
    assert b"[DONE]" in body
    st = (await client.get("/arbiter/status")).json()
    assert st["active"] == []  # slot released after the stream ended


async def test_bad_priority_is_400(client):
    r = await client.post("/v1/chat/completions", json={"model": "x"},
                          headers={"X-Priority": "urgent"})
    assert r.status_code == 400


async def test_models_lists_aliases(client):
    ids = [m["id"] for m in (await client.get("/v1/models")).json()["data"]]
    assert "qwen3:8b" in ids and "default" in ids and "show" in ids


async def test_unsupported_path(client):
    r = await client.post("/v1/images/generations", json={})
    assert r.status_code == 404


async def test_status_shape(client):
    st = (await client.get("/arbiter/status")).json()
    for key in ("api_version", "loaded_model", "budget_mb", "queue", "leases", "free_mb"):
        assert key in st
    assert st["budget_mb"] == 6000


async def test_lease_lifecycle(client):
    r = await client.post("/arbiter/lease", json={"client": "tts", "vram_mb": 1000,
                                                  "max_seconds": 60})
    assert r.status_code == 200
    lease = r.json()
    assert lease["status"] == "granted"
    st = (await client.get("/arbiter/status")).json()
    assert st["leases_mb"] == 1000
    r = await client.get(f"/arbiter/lease/{lease['id']}")
    assert r.json()["status"] == "granted"
    r = await client.delete(f"/arbiter/lease/{lease['id']}")
    assert r.json()["status"] == "released"
    assert (await client.get(f"/arbiter/lease/{lease['id']}")).status_code == 404


async def test_lease_too_big(client):
    r = await client.post("/arbiter/lease", json={"client": "x", "vram_mb": 999999})
    assert r.status_code == 413


async def test_interactive_overtakes_background_over_http(seen):
    app = create_app(make_cfg(), backend=FakeBackend(), upstream_transport=upstream(seen, 0.05))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://arb") as c:
            async def call(client_name, prio):
                return await c.post("/v1/chat/completions",
                                    json={"model": "qwen3:8b", "messages": [],
                                          "tag": client_name},
                                    headers={"X-Client": client_name, "X-Priority": prio})

            first = asyncio.create_task(call("bg0", "background"))
            await asyncio.sleep(0.01)
            bgs = [asyncio.create_task(call(f"bg{i}", "background")) for i in (1, 2)]
            await asyncio.sleep(0.01)
            chat = asyncio.create_task(call("chat", "interactive"))
            await asyncio.gather(first, chat, *bgs)
    order = [s["body"]["tag"] for s in seen]
    assert order[0] == "bg0"
    assert order[1] == "chat"


async def test_api_key_required_when_set(seen):
    app = create_app(make_cfg(api_key="s3cret"), backend=FakeBackend(),
                     upstream_transport=upstream(seen))
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://arb") as c:
            assert (await c.get("/arbiter/status")).status_code == 401
            assert (await c.get("/health")).status_code == 200
            r = await c.get("/arbiter/status", headers={"Authorization": "Bearer s3cret"})
            assert r.status_code == 200
