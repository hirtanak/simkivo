"""In-process pub/sub for Server-Sent Events (one queue per connected browser)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator


class Broker:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()

    def publish(self, event: dict) -> None:
        owner = event.get("owner") or (event.get("run") or {}).get("owner_id")
        data = json.dumps({k: v for k, v in event.items() if k != "owner"}, default=str)
        for q in list(self._subs):
            sub_owner = getattr(q, "owner", None)
            # unowned events go nowhere; "*" = shared state (clusters, cloud servers) for everyone
            if sub_owner is not None and owner not in (sub_owner, "*"):
                continue
            if q.qsize() < 1000:  # drop for stalled clients instead of growing forever
                q.put_nowait(data)

    async def stream(self, owner: str | None = None, heartbeat: float = 15.0) -> AsyncIterator[str]:
        """Events for one user: each event carries its owner and others are dropped."""
        q: asyncio.Queue = asyncio.Queue()
        q.owner = owner  # type: ignore[attr-defined]
        self._subs.add(q)
        try:
            yield "retry: 3000\n\n"
            while True:
                try:
                    data = await asyncio.wait_for(q.get(), heartbeat)
                    yield f"data: {data}\n\n"
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            self._subs.discard(q)
