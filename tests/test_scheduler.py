"""Scheduling rules of the GPU arbiter, with a fake model server."""

from __future__ import annotations

import asyncio

import pytest

from arbiter.scheduler import (
    GpuScheduler,
    LeaseTooLarge,
    LoadedModel,
    Priority,
    QueueTimeout,
    SchedulerConfig,
    SwapBlocked,
    SwapPolicy,
)

I, N, B = Priority.INTERACTIVE, Priority.NORMAL, Priority.BACKGROUND


class FakeBackend:
    def __init__(self):
        self.loaded: list[LoadedModel] = []
        self.unloads: list[str] = []

    async def loaded_models(self):
        return list(self.loaded)

    async def unload(self, model):
        self.unloads.append(model)
        self.loaded = [m for m in self.loaded if m.name != model]


def make(**kw) -> tuple[GpuScheduler, FakeBackend]:
    be = FakeBackend()
    cfg = SchedulerConfig(budget_mb=6000, default_model_vram_mb=5000, queue_timeout_s=5, **kw)
    return GpuScheduler(be, cfg), be


async def settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def test_interactive_jumps_queue():
    s, _ = make()
    order: list[str] = []
    gate = asyncio.Event()

    async def job(name, prio):
        async with s.llm_slot(name, prio, "m1"):
            order.append(name)
            await gate.wait()

    first = asyncio.create_task(job("bg-running", B))
    await settle()
    tasks = [
        asyncio.create_task(job("bg-1", B)),
        asyncio.create_task(job("normal-1", N)),
        asyncio.create_task(job("chat", I)),
        asyncio.create_task(job("bg-2", B)),
    ]
    await settle()
    assert order == ["bg-running"]
    gate.set()
    await asyncio.gather(first, *tasks)
    assert order == ["bg-running", "chat", "normal-1", "bg-1", "bg-2"]


async def test_concurrency_limit_respected():
    s, _ = make(max_concurrency=2)
    running = 0
    peak = 0

    async def job():
        nonlocal running, peak
        async with s.llm_slot("x", N, "m1"):
            running += 1
            peak = max(peak, running)
            await asyncio.sleep(0.01)
            running -= 1

    await asyncio.gather(*(job() for _ in range(6)))
    assert peak == 2


async def test_swap_waits_for_idle_and_unloads_old_model():
    s, be = make()
    gate = asyncio.Event()
    events = []

    async def hold():
        async with s.llm_slot("show", B, "m1"):
            events.append("m1-start")
            await gate.wait()
            events.append("m1-end")

    async def other():
        async with s.llm_slot("chat", I, "m2") as t:
            events.append("m2-start")
            return t

    h = asyncio.create_task(hold())
    await settle()
    o = asyncio.create_task(other())
    await settle()
    assert events == ["m1-start"]  # swap must wait for m1 to finish
    gate.set()
    await h
    t = await o
    assert events == ["m1-start", "m1-end", "m2-start"]
    assert be.unloads == ["m1"]
    assert s.loaded_model == "m2"
    assert t.warnings == []  # nobody else had work for m1 any more


async def test_swap_drain_blocks_lower_priority_same_model():
    """A waiting swap must not be starved by a stream of background m1 jobs."""
    s, _ = make()
    gate = asyncio.Event()
    order = []

    async def job(name, prio, model, wait=False):
        async with s.llm_slot(name, prio, model):
            order.append(name)
            if wait:
                await gate.wait()

    a = asyncio.create_task(job("bg-a", B, "m1", wait=True))
    await settle()
    swap = asyncio.create_task(job("chat-m2", I, "m2"))
    await settle()
    later = asyncio.create_task(job("bg-b", B, "m1"))
    await settle()
    gate.set()
    await asyncio.gather(a, swap, later)
    assert order == ["bg-a", "chat-m2", "bg-b"]


@pytest.mark.parametrize("policy", [SwapPolicy.ALLOW, SwapPolicy.WARN, SwapPolicy.BLOCK])
async def test_swap_policy(policy):
    """Chat asks for m2 while the show still has m1 work queued."""
    s, _ = make(swap_policy=policy)
    gate = asyncio.Event()

    async def show_job():
        async with s.llm_slot("show", B, "m1"):
            await gate.wait()

    running = asyncio.create_task(show_job())
    await settle()
    queued = asyncio.create_task(show_job())

    async def chat():
        async with s.llm_slot("chat", I, "m2") as t:
            return t

    sw = asyncio.create_task(chat())
    await settle()
    gate.set()
    if policy == SwapPolicy.BLOCK:
        with pytest.raises(SwapBlocked):
            await sw
    else:
        t = await sw
        assert bool(t.warnings) == (policy == SwapPolicy.WARN)
    await asyncio.gather(running, queued)


async def test_lease_granted_when_room():
    s, _ = make()
    lease = await s.request_lease("tts", 800, B, 60)
    assert lease.status == "granted"
    assert s.free_mb() == 6000 - 800
    s.release_lease(lease.id)
    assert s.free_mb() == 6000


async def test_lease_unloads_idle_llm():
    s, be = make()
    s.loaded_model, s.loaded_vram_mb = "m1", 5000
    be.loaded = [LoadedModel("m1", 5000)]
    lease = await s.request_lease("images", 4000, B, 60)
    await settle()
    assert lease.status == "granted"
    assert lease.unloaded_model == "m1"
    assert s.loaded_model is None
    assert be.unloads == ["m1"]


async def test_lease_waits_for_running_llm_then_blocks_new_llm():
    s, _ = make()
    gate = asyncio.Event()
    order = []

    async def llm(name, prio):
        async with s.llm_slot(name, prio, "m1"):
            order.append(name)
            await gate.wait()

    first = asyncio.create_task(llm("bg-a", B))
    await settle()
    lease = await s.request_lease("images", 4000, N, 60)
    assert lease.status == "queued"
    second = asyncio.create_task(llm("bg-b", B))  # lower priority than the lease
    await settle()
    gate.set()
    await first
    await settle()
    assert lease.status == "granted"
    assert order == ["bg-a"]  # bg-b must wait: the lease holds most of the GPU
    s.release_lease(lease.id)
    await second
    assert order == ["bg-a", "bg-b"]


async def test_interactive_llm_still_preferred_over_waiting_lease():
    s, _ = make()
    gate = asyncio.Event()
    order = []

    async def llm(name, prio):
        async with s.llm_slot(name, prio, "m1"):
            order.append(name)
            await gate.wait()

    first = asyncio.create_task(llm("bg-a", B))
    await settle()
    lease = await s.request_lease("images", 4000, B, 60)
    chat = asyncio.create_task(llm("chat", I))
    await settle()
    gate.set()
    await asyncio.gather(first, chat)
    assert order == ["bg-a", "chat"]
    await settle()
    assert lease.status == "granted"


async def test_lease_too_large_rejected():
    s, _ = make()
    with pytest.raises(LeaseTooLarge):
        await s.request_lease("x", 99999, B, 60)


async def test_lease_expires():
    s, _ = make(max_lease_seconds=1)
    s.start()
    lease = await s.request_lease("tts", 500, B, 1)
    assert lease.status == "granted"
    await asyncio.sleep(1.3)
    assert lease.status == "expired"
    assert s.leases_mb == 0
    await s.stop()


async def test_queued_lease_can_be_cancelled():
    s, _ = make()
    big = await s.request_lease("a", 5000, B, 60)
    queued = await s.request_lease("b", 5000, B, 60)
    assert big.status == "granted" and queued.status == "queued"
    s.release_lease(queued.id)
    assert queued.status == "released"
    assert s.status()["queue_depth"] == 0


async def test_queue_timeout():
    s, _ = make()
    s.cfg.queue_timeout_s = 0.05
    gate = asyncio.Event()

    async def hog():
        async with s.llm_slot("a", B, "m1"):
            await gate.wait()

    h = asyncio.create_task(hog())
    await settle()
    with pytest.raises(QueueTimeout):
        async with s.llm_slot("b", B, "m1"):
            pass
    assert s.status()["queue_depth"] == 0
    gate.set()
    await h


async def test_status_reports_queue_per_client():
    s, _ = make()
    gate = asyncio.Event()

    async def job(c):
        async with s.llm_slot(c, B, "m1"):
            await gate.wait()

    tasks = [asyncio.create_task(job(c)) for c in ("show", "show", "bot")]
    await settle()
    st = s.status()
    assert st["queue"]["show"] == {"active_llm": 1, "queued_llm": 1}
    assert st["queue"]["bot"] == {"queued_llm": 1}
    gate.set()
    await asyncio.gather(*tasks)


def test_priority_parse():
    assert Priority.parse("Interactive", N) is I
    assert Priority.parse(None, N) is N
    with pytest.raises(ValueError):
        Priority.parse("urgent", N)


async def test_model_bigger_than_budget_still_runs_without_leases():
    # other apps took most of the VRAM at start: the model must still run (spilling to CPU)
    # rather than queue until it times out
    s, _ = make()
    s.cfg.budget_mb = 3000
    async with s.llm_slot("chat", I, "big-model"):
        assert s.loaded_model == "big-model"


async def test_model_bigger_than_room_waits_while_a_lease_holds_the_gpu():
    s, _ = make()
    lease = await s.request_lease("art", 4000, B, max_seconds=60)
    await s.wait_lease(lease.id, 1)
    t = asyncio.create_task(s.acquire_llm("chat", I, "m1"))
    await settle()
    assert not t.done()
    s.release_lease(lease.id)
    ticket = await asyncio.wait_for(t, 1)
    s.release_llm(ticket)
