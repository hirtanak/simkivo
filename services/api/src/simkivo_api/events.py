"""In-process pub/sub for Server-Sent Events (one queue per connected browser)."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator, Callable

READERS_TTL_S = 5.0


class Broker:
    def __init__(self) -> None:
        self._subs: set[asyncio.Queue] = set()
        # study id -> users who may read it (set by the app); a run's events also reach them
        self.readers: Callable[[str], set[str]] | None = None
        self._readers: dict[str, tuple[float, set[str]]] = {}

    def _study_readers(self, study_id: str) -> set[str]:
        hit = self._readers.get(study_id)
        if hit is None or time.monotonic() - hit[0] > READERS_TTL_S:
            hit = (time.monotonic(), self.readers(study_id) if self.readers else set())
            self._readers[study_id] = hit
        return hit[1]

    def publish(self, event: dict) -> None:
        owner = event.get("owner") or (event.get("run") or {}).get("owner_id")
        study = event.get("study_id") or (event.get("run") or {}).get("study_id")
        data = json.dumps({k: v for k, v in event.items() if k not in ("owner", "study_id")}, default=str)
        for q in list(self._subs):
            sub_owner = getattr(q, "owner", None)
            # unowned events go nowhere; "*" = shared state (clusters, cloud servers) for everyone;
            # events of a study's runs also go to the users it is shared with
            if sub_owner is not None and owner not in (sub_owner, "*") and not (
                    study and sub_owner in self._study_readers(study)):
                continue
            if q.qsize() < 1000:  # drop for stalled clients instead of growing forever
                q.put_nowait(data)

    async def stream(self, owner: str | None = None, heartbeat: float = 15.0,
                     alive: Callable[[], bool] | None = None) -> AsyncIterator[str]:
        """Events for one user: each event carries its owner and others are dropped. The stream
        ends within `heartbeat` seconds once `alive` says no (signed out, disabled)."""
        q: asyncio.Queue = asyncio.Queue()
        q.owner = owner  # type: ignore[attr-defined]
        self._subs.add(q)
        checked = time.monotonic()
        try:
            yield "retry: 3000\n\n"
            while True:
                if alive is not None and time.monotonic() - checked >= heartbeat:
                    if not alive():
                        return
                    checked = time.monotonic()
                try:
                    data = await asyncio.wait_for(q.get(), heartbeat)
                    yield f"data: {data}\n\n"
                except TimeoutError:
                    yield ": keep-alive\n\n"
        finally:
            self._subs.discard(q)
