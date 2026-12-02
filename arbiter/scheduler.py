"""GPU scheduler: one model in VRAM, priority queue, GPU leases.

Pure asyncio and backend-agnostic so it can be unit-tested without a GPU.
The HTTP layer (``arbiter.app``) asks for an LLM slot or a lease; this module
decides who goes next.

Rules
-----
* Waiters (LLM requests and lease requests) are ordered by priority
  (interactive < normal < background) and then by arrival.
* At most ``max_concurrency`` LLM requests run at once, all on the same model.
* Serving a different model means *swapping*: wait until no LLM request is
  running, unload the old model, then load the new one. ``swap_policy``
  decides what happens when another client still has work for the loaded
  model: ``allow`` (swap), ``warn`` (swap and attach a warning) or ``block``
  (reject with :class:`SwapBlocked`).
* A lease reserves ``vram_mb`` of the GPU budget for non-LLM work. If the
  budget is short only because the LLM is loaded, the LLM is drained and
  unloaded to make room. Leases expire after ``max_seconds``.
* A waiter that can only proceed once the LLM is idle (a swap or an unload)
  sets a *drain*: lower-priority LLM requests are not admitted behind it, so
  they cannot starve it. Higher-priority ones still are.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from enum import Enum, IntEnum
from typing import Protocol

log = logging.getLogger("arbiter.scheduler")


class Priority(IntEnum):
    INTERACTIVE = 0
    NORMAL = 1
    BACKGROUND = 2

    @classmethod
    def parse(cls, value: str | None, default: Priority) -> Priority:
        if value is None or not str(value).strip():
            return default
        try:
            return cls[str(value).strip().upper()]
        except KeyError as exc:
            raise ValueError(
                f"unknown priority {value!r}; use interactive, normal or background"
            ) from exc

    @property
    def label(self) -> str:
        return self.name.lower()


class SwapPolicy(str, Enum):
    ALLOW = "allow"
    WARN = "warn"
    BLOCK = "block"


class SchedulerError(Exception):
    status_code = 503


class SwapBlocked(SchedulerError):
    status_code = 409


class LeaseTooLarge(SchedulerError):
    status_code = 413


class QueueTimeout(SchedulerError):
    status_code = 503


class LeaseNotFound(SchedulerError):
    status_code = 404


@dataclass
class LoadedModel:
    name: str
    vram_mb: int


class ModelBackend(Protocol):
    """What the scheduler needs from the model server."""

    async def loaded_models(self) -> list[LoadedModel]: ...

    async def unload(self, model: str) -> None: ...


_seq = itertools.count()


@dataclass(eq=False)
class Ticket:
    kind: str  # "llm" | "lease"
    client: str
    priority: Priority
    model: str | None = None
    vram_mb: int = 0
    lease: Lease | None = None
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    seq: int = field(default_factory=lambda: next(_seq))
    created: float = field(default_factory=time.monotonic)
    future: asyncio.Future | None = None
    # set on admission
    unload_first: str | None = None
    warnings: list[str] = field(default_factory=list)
    started: float | None = None

    @property
    def sort_key(self) -> tuple[int, int]:
        return (int(self.priority), self.seq)


@dataclass(eq=False)
class Lease:
    client: str
    vram_mb: int
    priority: Priority
    max_seconds: float
    id: str = field(default_factory=lambda: "lease_" + uuid.uuid4().hex[:12])
    status: str = "queued"  # queued | granted | released | expired | rejected
    created_at: float = field(default_factory=time.time)
    granted_at: float | None = None
    expires_at: float | None = None
    unloaded_model: str | None = None
    note: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "client": self.client,
            "vram_mb": self.vram_mb,
            "priority": self.priority.label,
            "max_seconds": self.max_seconds,
            "status": self.status,
            "created_at": self.created_at,
            "granted_at": self.granted_at,
            "expires_at": self.expires_at,
            "unloaded_model": self.unloaded_model,
            "note": self.note,
        }


@dataclass
class SchedulerConfig:
    max_concurrency: int = 1
    swap_policy: SwapPolicy = SwapPolicy.WARN
    budget_mb: int = 6000  # VRAM the arbiter may hand out (model + leases)
    default_model_vram_mb: int = 5500  # estimate before a model was ever measured
    queue_timeout_s: float = 300.0
    max_lease_seconds: float = 1800.0
    model_vram_mb: dict[str, int] = field(default_factory=dict)  # known footprints


class GpuScheduler:
    def __init__(self, backend: ModelBackend, config: SchedulerConfig) -> None:
        self.backend = backend
        self.cfg = config
        self.loaded_model: str | None = None
        self.loaded_vram_mb: int = 0
        self.model_vram: dict[str, int] = dict(config.model_vram_mb)
        self.waiting: list[Ticket] = []
        self.active: dict[str, Ticket] = {}
        self.leases: dict[str, Lease] = {}
        self._lease_tickets: dict[str, Ticket] = {}
        self._pending_unloads: list[str] = []
        self._served: Counter[str] = Counter()
        self._expiry_task: asyncio.Task | None = None
        self._unload_task: asyncio.Task | None = None
        self._unload_lock = asyncio.Lock()
        self.events: list[dict] = []  # small ring buffer for the dashboard

    # ------------------------------------------------------------------ util
    def _event(self, kind: str, **data) -> None:
        self.events.append({"t": time.time(), "kind": kind, **data})
        del self.events[:-200]
        log.info("%s %s", kind, data)

    def model_estimate(self, model: str) -> int:
        return self.model_vram.get(model, self.cfg.default_model_vram_mb)

    @property
    def leases_mb(self) -> int:
        return sum(l.vram_mb for l in self.leases.values() if l.status == "granted")

    def free_mb(self) -> int:
        used = self.leases_mb + (self.loaded_vram_mb if self.loaded_model else 0)
        return self.cfg.budget_mb - used

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._expiry_task is None:
            self._expiry_task = asyncio.create_task(self._expiry_loop())

    async def stop(self) -> None:
        if self._expiry_task:
            self._expiry_task.cancel()
            self._expiry_task = None
        for t in list(self.waiting):
            if t.future and not t.future.done():
                t.future.set_exception(SchedulerError("arbiter shutting down"))
        self.waiting.clear()

    async def sync_with_backend(self) -> None:
        """Refresh what is actually in VRAM (the model server may have evicted)."""
        if self.active:
            return
        try:
            models = await self.backend.loaded_models()
        except Exception as exc:  # backend down: keep our view
            log.debug("sync failed: %s", exc)
            return
        if self.active:
            return
        if models:
            m = models[0]
            self.loaded_model, self.loaded_vram_mb = m.name, m.vram_mb
            if m.vram_mb:
                self.model_vram[m.name] = m.vram_mb
        else:
            self.loaded_model, self.loaded_vram_mb = None, 0
        self._dispatch()

    async def _expiry_loop(self) -> None:
        while True:
            await asyncio.sleep(1.0)
            now = time.time()
            changed = False
            for lease in list(self.leases.values()):
                if lease.status == "granted" and lease.expires_at and now >= lease.expires_at:
                    lease.status = "expired"
                    self.leases.pop(lease.id, None)
                    self._event("lease_expired", id=lease.id, client=lease.client)
                    changed = True
            if changed:
                self._dispatch()

    # ------------------------------------------------------------ LLM slots
    async def acquire_llm(self, client: str, priority: Priority, model: str) -> Ticket:
        """Wait for a turn on the GPU. Always pair with :meth:`release_llm`."""
        ticket = Ticket(kind="llm", client=client, priority=priority, model=model)
        await self._wait(ticket)
        if ticket.unload_first:
            try:
                await self._unload(ticket.unload_first)
            except BaseException:
                self.release_llm(ticket)
                raise
        return ticket

    def release_llm(self, ticket: Ticket) -> None:
        if self.active.pop(ticket.id, None) is not None:
            self._served[ticket.client] += 1
            self._dispatch()

    @asynccontextmanager
    async def llm_slot(
        self, client: str, priority: Priority, model: str
    ) -> AsyncIterator[Ticket]:
        ticket = await self.acquire_llm(client, priority, model)
        try:
            yield ticket
        finally:
            self.release_llm(ticket)

    def note_model_footprint(self, model: str, vram_mb: int) -> None:
        if vram_mb > 0:
            self.model_vram[model] = vram_mb
            if self.loaded_model == model:
                self.loaded_vram_mb = vram_mb

    # --------------------------------------------------------------- leases
    async def request_lease(
        self,
        client: str,
        vram_mb: int,
        priority: Priority,
        max_seconds: float,
        wait_s: float = 0.0,
    ) -> Lease:
        if vram_mb <= 0:
            raise SchedulerError("vram_mb must be positive")
        if vram_mb > self.cfg.budget_mb:
            raise LeaseTooLarge(
                f"lease of {vram_mb} MB exceeds the GPU budget of {self.cfg.budget_mb} MB"
            )
        max_seconds = max(1.0, min(float(max_seconds), self.cfg.max_lease_seconds))
        lease = Lease(client=client, vram_mb=vram_mb, priority=priority, max_seconds=max_seconds)
        ticket = Ticket(kind="lease", client=client, priority=priority, vram_mb=vram_mb, lease=lease)
        loop = asyncio.get_running_loop()
        ticket.future = loop.create_future()
        self.leases[lease.id] = lease
        self._lease_tickets[lease.id] = ticket
        self.waiting.append(ticket)
        self._event("lease_requested", id=lease.id, client=client, vram_mb=vram_mb)
        self._dispatch()
        if wait_s > 0 and lease.status == "queued":
            try:
                await asyncio.wait_for(asyncio.shield(ticket.future), timeout=wait_s)
            except TimeoutError:
                pass
        return lease

    async def wait_lease(self, lease_id: str, wait_s: float) -> Lease:
        lease = self.get_lease(lease_id)
        ticket = self._lease_tickets.get(lease_id)
        if lease.status == "queued" and ticket and ticket.future and wait_s > 0:
            try:
                await asyncio.wait_for(asyncio.shield(ticket.future), timeout=wait_s)
            except TimeoutError:
                pass
        return lease

    def get_lease(self, lease_id: str) -> Lease:
        lease = self.leases.get(lease_id)
        if lease is None:
            raise LeaseNotFound(f"no lease {lease_id}")
        return lease

    def release_lease(self, lease_id: str) -> Lease:
        lease = self.get_lease(lease_id)
        ticket = self._lease_tickets.pop(lease_id, None)
        if ticket and ticket in self.waiting:
            self.waiting.remove(ticket)
            if ticket.future and not ticket.future.done():
                ticket.future.cancel()
        lease.status = "released"
        self.leases.pop(lease_id, None)
        self._event("lease_released", id=lease_id, client=lease.client)
        self._dispatch()
        return lease

    # ------------------------------------------------------------- internals
    async def _wait(self, ticket: Ticket) -> None:
        loop = asyncio.get_running_loop()
        ticket.future = loop.create_future()
        self.waiting.append(ticket)
        self._dispatch()
        try:
            await asyncio.wait_for(asyncio.shield(ticket.future), timeout=self.cfg.queue_timeout_s)
        except TimeoutError:
            self._abandon(ticket)
            raise QueueTimeout(
                f"waited {self.cfg.queue_timeout_s:.0f}s for the GPU; try again later"
            ) from None
        except asyncio.CancelledError:
            self._abandon(ticket)
            raise
        except SchedulerError:
            self._abandon(ticket)
            raise

    def _abandon(self, ticket: Ticket) -> None:
        if ticket in self.waiting:
            self.waiting.remove(ticket)
        elif ticket.id in self.active:
            # admitted just as we gave up
            self.active.pop(ticket.id, None)
        self._dispatch()

    def _holds_work(self, exclude: Ticket) -> list[str]:
        """Clients (other than the requester) with work for the loaded model."""
        holders = set()
        for t in itertools.chain(self.active.values(), self.waiting):
            if t is exclude or t.kind != "llm":
                continue
            if t.model == self.loaded_model and t.client != exclude.client:
                holders.add(t.client)
        return sorted(holders)

    def _dispatch(self) -> None:
        """Admit every waiter that can run now, in priority order."""
        drain = False  # a higher-priority waiter needs the LLM idle
        for ticket in sorted(self.waiting, key=lambda t: t.sort_key):
            if ticket.future is None or ticket.future.done():
                self.waiting.remove(ticket)
                continue
            if ticket.kind == "llm":
                if drain:
                    continue
                decision = self._admit_llm(ticket)
            else:
                decision = self._admit_lease(ticket)
            if decision == "admit":
                self.waiting.remove(ticket)
                if ticket.kind == "llm":
                    ticket.started = time.monotonic()
                    self.active[ticket.id] = ticket
                ticket.future.set_result(True)
            elif decision == "drain":
                drain = True
            elif isinstance(decision, SchedulerError):
                self.waiting.remove(ticket)
                ticket.future.set_exception(decision)
                if ticket.lease:
                    ticket.lease.status = "rejected"
                    ticket.lease.note = str(decision)
                    self.leases.pop(ticket.lease.id, None)
        if self._pending_unloads and (self._unload_task is None or self._unload_task.done()):
            self._unload_task = asyncio.ensure_future(self._drain_unloads())

    def _admit_llm(self, t: Ticket):
        assert t.model is not None
        if len(self.active) >= self.cfg.max_concurrency:
            return "wait"
        need = self.model_estimate(t.model)
        if self.loaded_model == t.model:
            return "admit"
        if self.loaded_model is None:
            # only leases can make a model wait; a model bigger than the whole budget still runs
            # (the model server spills layers to the CPU) instead of queueing forever
            if self.leases_mb and need > self.cfg.budget_mb - self.leases_mb:
                return "wait"  # leases hold the GPU; wait for them
            self.loaded_model, self.loaded_vram_mb = t.model, need
            self._event("model_load", model=t.model, client=t.client)
            return "admit"
        # a swap is needed
        if self.active:
            return "drain"
        holders = self._holds_work(t)
        if holders and self.cfg.swap_policy == SwapPolicy.BLOCK:
            return SwapBlocked(
                f"model {self.loaded_model!r} is in use by {', '.join(holders)}; "
                f"swap to {t.model!r} is blocked by policy"
            )
        if self.leases_mb and need > self.cfg.budget_mb - self.leases_mb:
            return "wait"
        if holders and self.cfg.swap_policy == SwapPolicy.WARN:
            t.warnings.append(
                f"swapped {self.loaded_model} -> {t.model} while {', '.join(holders)} had work queued"
            )
        t.unload_first = self.loaded_model
        self._event("model_swap", old=self.loaded_model, new=t.model, client=t.client,
                    holders=holders)
        self.loaded_model, self.loaded_vram_mb = t.model, need
        return "admit"

    def _admit_lease(self, t: Ticket):
        lease = t.lease
        assert lease is not None
        free = self.free_mb()
        if t.vram_mb <= free:
            self._grant(lease)
            return "admit"
        if self.loaded_model and t.vram_mb <= free + self.loaded_vram_mb:
            if self.active:
                return "drain"
            old = self.loaded_model
            lease.unloaded_model = old
            self.loaded_model, self.loaded_vram_mb = None, 0
            self._pending_unloads.append(old)
            self._event("model_unload_for_lease", model=old, lease=lease.id)
            self._grant(lease)
            return "admit"
        return "wait"

    def _grant(self, lease: Lease) -> None:
        now = time.time()
        lease.status = "granted"
        lease.granted_at = now
        lease.expires_at = now + lease.max_seconds
        self._lease_tickets.pop(lease.id, None)
        self._event("lease_granted", id=lease.id, client=lease.client, vram_mb=lease.vram_mb)

    async def _drain_unloads(self) -> None:
        while self._pending_unloads:
            model = self._pending_unloads.pop(0)
            await self._unload(model)

    async def _unload(self, model: str) -> None:
        async with self._unload_lock:
            try:
                await self.backend.unload(model)
                self._event("model_unloaded", model=model)
            except Exception as exc:
                log.warning("unload of %s failed: %s", model, exc)

    # ---------------------------------------------------------------- status
    def status(self) -> dict:
        queue: dict[str, dict[str, int]] = defaultdict(lambda: Counter())  # type: ignore[arg-type]
        for t in self.waiting:
            queue[t.client][f"queued_{t.kind}"] += 1
        for t in self.active.values():
            queue[t.client]["active_llm"] += 1
        now = time.monotonic()
        return {
            "loaded_model": self.loaded_model,
            "budget_mb": self.cfg.budget_mb,
            "model_vram_mb": self.loaded_vram_mb if self.loaded_model else 0,
            "leases_mb": self.leases_mb,
            "free_mb": self.free_mb(),
            "swap_policy": self.cfg.swap_policy.value,
            "max_concurrency": self.cfg.max_concurrency,
            "queue_depth": len(self.waiting),
            "queue": {c: dict(v) for c, v in queue.items()},
            "active": [
                {
                    "client": t.client,
                    "priority": t.priority.label,
                    "model": t.model,
                    "running_s": round(now - (t.started or now), 1),
                }
                for t in self.active.values()
            ],
            "waiting": [
                {
                    "kind": t.kind,
                    "client": t.client,
                    "priority": t.priority.label,
                    "model": t.model,
                    "vram_mb": t.vram_mb or None,
                    "waiting_s": round(now - t.created, 1),
                }
                for t in sorted(self.waiting, key=lambda t: t.sort_key)
            ],
            "leases": [l.as_dict() for l in self.leases.values()],
            "served": dict(self._served),
        }
