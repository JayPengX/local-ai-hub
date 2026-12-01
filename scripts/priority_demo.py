"""Live check of arbiter scheduling (Phase A1 acceptance): a fake background client
floods the queue, then an interactive request arrives and must be served next.

    .venv\\Scripts\\python scripts\\priority_demo.py   (hub must be On)
"""

from __future__ import annotations

import asyncio
import time

import httpx

ARBITER = "http://127.0.0.1:8600"


async def call(c: httpx.AsyncClient, client: str, prio: str, tag: str, log: list, tokens: int):
    t0 = time.monotonic()
    r = await c.post(f"{ARBITER}/v1/chat/completions", timeout=600, headers={
        "X-Client": client, "X-Priority": prio}, json={
        "model": "default", "max_tokens": tokens, "reasoning_effort": "none",
        "messages": [{"role": "user",
                      "content": f"Write a {tokens // 2}-word story about a lighthouse. /no_think"}]})
    r.raise_for_status()
    log.append((tag, prio, round(time.monotonic() - t0, 1), int(r.headers.get("x-arbiter-queue-ms", 0))))


async def main() -> None:
    log: list = []
    async with httpx.AsyncClient() as c:
        bg = [asyncio.create_task(call(c, "fake-show", "background", f"bg{i}", log, 200)) for i in range(4)]
        await asyncio.sleep(0.5)
        chat = asyncio.create_task(call(c, "fake-chat", "interactive", "chat", log, 40))
        await asyncio.gather(chat, *bg)
    print(f"{'order':<6}{'request':<8}{'priority':<13}{'total s':>8}{'queued ms':>11}")
    for i, (tag, prio, secs, q) in enumerate(log, 1):
        print(f"{i:<6}{tag:<8}{prio:<13}{secs:>8}{q:>11}")
    pos = [t for t, *_ in log].index("chat") + 1
    print(f"\nInteractive request finished #{pos} of {len(log)} "
          f"({'PASS' if pos <= 2 else 'FAIL'}: it may only wait for the one request already running)")


if __name__ == "__main__":
    asyncio.run(main())
