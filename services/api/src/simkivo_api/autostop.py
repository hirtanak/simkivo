"""Idle stop for cloud clusters: a cluster with `auto_stop_idle_minutes` is stopped (its nodes
deallocated by the provider) after that long without a Simkivo run queued or running on it. Before
it stops, its scheduler is asked too: people may have submitted jobs of their own in a terminal.

The cluster's state is read from the provider at most every `recheck_s` (an SSH round trip to the
CycleCloud VM), and also kept for the Clusters page, which warns about clusters left running.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from simkivo_scheduler.providers import ClusterState
from sqlalchemy import func, select

from .db import Database, Run
from .events import Broker

log = logging.getLogger(__name__)


@dataclass
class Seen:
    state: str
    at: datetime
    detail: str = ""


class AutoStop:
    def __init__(self, db: Database, config: Any, runner: Any, broker: Broker,
                 every_s: float = 60, recheck_s: float = 600, max_queue_failures: int = 10) -> None:
        self.db, self.config, self.runner, self.broker = db, config, runner, broker
        self.every_s, self.recheck_s = every_s, recheck_s
        self.seen: dict[str, Seen] = {}
        # manual starts and registrations count as activity (a new cluster has no runs yet)
        self.touched: dict[str, datetime] = {}
        # a scheduler that never answers must not keep nodes running (and billed) for ever
        self.max_queue_failures = max_queue_failures
        self._queue_failures: dict[str, int] = {}
        self._task: asyncio.Task | None = None

    def touch(self, name: str) -> None:
        self.touched[name] = datetime.now(UTC)

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._loop())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()

    def last_activity(self, name: str) -> datetime | None:
        """Latest of: a run starting or ending on the cluster, its registration, a manual start."""
        from .clusters import ClusterRecord

        with self.db.session() as s:
            run = s.scalar(select(func.max(func.coalesce(Run.finished_at, Run.updated_at)))
                           .where(Run.cluster == name))
            rec = s.get(ClusterRecord, name)
        times = [t if t is None or t.tzinfo else t.replace(tzinfo=UTC)
                 for t in (run, rec.created_at if rec else None, self.touched.get(name))]
        times = [t for t in times if t is not None]
        return max(times) if times else None

    def status(self, name: str) -> dict[str, Any] | None:
        """For the Clusters page: provider state as last seen, idle minutes, minutes to stop."""
        cfg = self.config.clusters.get(name)
        if cfg is None or cfg.provider == "onprem":
            return None
        seen = self.seen.get(name)
        busy = any(r.cluster == name for r in self.db.active())
        last = self.last_activity(name)
        now = datetime.now(UTC)
        idle = None if busy or last is None else round((now - last).total_seconds() / 60)
        stop_in = None
        if cfg.auto_stop_idle_minutes and idle is not None:
            stop_in = max(cfg.auto_stop_idle_minutes - idle, 0)
        return {"state": seen.state if seen else "UNKNOWN",
                "checked_at": seen.at.isoformat() if seen else None, "busy": busy,
                "idle_minutes": idle, "auto_stop_idle_minutes": cfg.auto_stop_idle_minutes,
                "stops_in_minutes": stop_in}

    async def _has_jobs(self, name: str) -> bool:
        """Does anyone have a job on the cluster? True while its scheduler does not answer, for the
        first `max_queue_failures` checks."""
        try:
            n = await asyncio.wait_for(self.runner.cluster(name).adapter.jobs_in_queue(), 60)
        except Exception as e:  # noqa: BLE001 - asked again at the next check
            failures = self._queue_failures[name] = self._queue_failures.get(name, 0) + 1
            log.warning("idle stop of %s: could not read its queue (%s of %s): %s", name, failures,
                        self.max_queue_failures, str(e)[:200])
            return failures < self.max_queue_failures
        self._queue_failures.pop(name, None)
        if n:
            log.info("cluster %s has %s jobs in its queue: not stopping it", name, n)
            self.touch(name)
        return n > 0

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self.every_s)
            try:
                await self.tick()
            except Exception:
                log.exception("auto-stop check failed")

    async def tick(self) -> None:
        now = datetime.now(UTC)
        active = {r.cluster for r in self.db.active()}
        for name, cfg in list(self.config.clusters.items()):
            if cfg.provider == "onprem":
                continue
            seen = self.seen.get(name)
            due_check = seen is None or (now - seen.at).total_seconds() >= self.recheck_s
            limit = cfg.auto_stop_idle_minutes
            last = self.last_activity(name)
            idle_long = (limit is not None and name not in active and
                         (last is None or (now - last).total_seconds() >= limit * 60))
            if not (due_check or idle_long and (seen is None or seen.state == ClusterState.READY)):
                continue
            try:
                state = await self.runner.cluster(name).provider.state()
            except Exception as e:  # noqa: BLE001 - unreachable cloud: report, retry later
                self.seen[name] = Seen("UNKNOWN", now, str(e)[:200])
                continue
            self.seen[name] = Seen(str(state), now)
            if idle_long and state == ClusterState.READY and not await self._has_jobs(name):
                self._queue_failures.pop(name, None)
                log.info("cluster %s idle for %s min: stopping", name, limit)
                try:
                    await self.runner.cluster(name).provider.stop()
                    self.seen[name] = Seen(str(ClusterState.STOPPING), now, "idle stop")
                    self.broker.publish({"type": "cluster", "name": name, "owner": "*",
                                         "event": f"stopped after {limit} idle minutes"})
                except Exception as e:  # noqa: BLE001
                    log.warning("idle stop of %s failed: %s", name, e)
