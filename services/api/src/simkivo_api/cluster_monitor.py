"""Cluster monitor: what each cluster can take now, read every `every_s` seconds.

For each cluster: whether it answers, its nodes (usable or not), total and free CPUs, the jobs
waiting in its queue (anyone's), Simkivo's own active runs there, and the solver packages
installed (read every `solvers_every_s`). Changes (a cluster stops answering or answers again,
usable nodes come or go, solvers are installed) are kept in the cluster_events table and published
on the event stream. Reading a cluster never affects its runs: the monitor only informs.

Cloud clusters (CycleCloud, ParallelCluster) are read only while the provider reports them running,
so that the monitor neither keeps them awake nor reports a stopped cluster as down.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete

from .db import ClusterEvent, Database
from .events import Broker

log = logging.getLogger(__name__)

READ_TIMEOUT_S = 30.0
RETENTION_DAYS = 30


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass
class ClusterState:
    name: str
    checked_at: str | None = None
    # ok | partial (some nodes unusable) | down (none) | unreachable | unknown (cannot be read) |
    # stopped | stopping | starting (cloud clusters, from the provider)
    status: str = "unknown"
    error: str | None = None
    nodes_total: int | None = None
    nodes_up: int | None = None
    cpus_total: float | None = None
    cpus_free: float | None = None
    free_ranks: list[int] = field(default_factory=list)  # per usable node, largest first
    pending_jobs: int | None = None
    simkivo_active: int = 0
    solvers: list[str] | None = None
    solvers_checked_at: str | None = None
    complete: bool = True
    note: str = ""
    nodes: list[dict] = field(default_factory=list)
    since: str | None = None  # when `status` last changed

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ClusterMonitor:
    def __init__(self, db: Database, config: Any, runner: Any, broker: Broker,
                 autostop: Any = None, every_s: float = 60.0, solvers_every_s: float = 600.0) -> None:
        self.db, self.config, self.runner, self.broker = db, config, runner, broker
        self.autostop = autostop
        self.every_s, self.solvers_every_s = every_s, solvers_every_s
        self.states: dict[str, ClusterState] = {}
        self._solvers_at: dict[str, float] = {}
        self._task: asyncio.Task | None = None
        self._locks: dict[str, asyncio.Lock] = {}

    # --- reading -------------------------------------------------------------------------

    def _per_rank(self, name: str) -> float:
        k = self.config.clusters[name].kubernetes
        return k.cpus_per_rank if k is not None else 1.0

    def _active(self, name: str) -> int:
        return sum(1 for r in self.db.active() if r.cluster == name)

    def _provider_state(self, name: str) -> str | None:
        """'stopped' | 'stopping' | 'starting' for a cloud cluster that cannot run jobs now, else None."""
        cfg = self.config.clusters[name]
        if cfg.provider == "onprem" or self.autostop is None:
            return None
        state = str((self.autostop.status(name) or {}).get("state") or "").upper()
        return state.lower() if state in ("STOPPED", "STOPPING", "STARTING") else None

    async def refresh(self, name: str, solvers: bool | None = None) -> ClusterState:
        """Read one cluster now (and its solvers when due or asked)."""
        lock = self._locks.setdefault(name, asyncio.Lock())
        async with lock:
            old = self.states.get(name) or ClusterState(name)
            new = ClusterState(name, checked_at=_now().isoformat(), simkivo_active=self._active(name),
                               solvers=old.solvers, solvers_checked_at=old.solvers_checked_at, since=old.since)
            cfg = self.config.clusters[name]
            if provider := self._provider_state(name):
                new.status = provider
            else:
                cluster = self.runner.cluster(name)
                try:
                    cap = await asyncio.wait_for(cluster.capacity(), READ_TIMEOUT_S)
                    per_node = cfg.max_tasks_per_node
                    new.nodes_total, new.nodes_up = len(cap.nodes), cap.nodes_up
                    new.cpus_total, new.cpus_free = cap.cpus_total, cap.cpus_free
                    new.free_ranks = cap.free_ranks(self._per_rank(name), per_node)
                    new.pending_jobs, new.complete, new.note = cap.pending_jobs, cap.complete, cap.note
                    new.nodes = [n.model_dump() for n in cap.nodes]
                    # a node tainted against our pods (a control plane) never takes jobs: not a missing node
                    expected = sum(1 for n in cap.nodes if n.state != "tainted")
                    new.status = "down" if not cap.nodes_up else "partial" if cap.nodes_up < expected else "ok"
                except NotImplementedError as e:
                    new.status, new.error = "unknown", str(e)
                except Exception as e:  # noqa: BLE001 - recorded; the cluster's runs go on
                    new.status, new.error = "unreachable", f"{type(e).__name__}: {e}"[:300]
                due = solvers if solvers is not None else \
                    time.monotonic() - self._solvers_at.get(name, float("-inf")) > self.solvers_every_s
                if due and new.status in ("ok", "partial", "down"):
                    try:
                        new.solvers = await asyncio.wait_for(cluster.installed_solvers(), READ_TIMEOUT_S)
                        new.solvers_checked_at = new.checked_at
                        self._solvers_at[name] = time.monotonic()
                    except Exception:
                        log.warning("cluster %s: could not list solvers", name, exc_info=True)
            for kind, detail in changes(old, new):
                self._event(name, kind, detail)
            if new.status != old.status:
                new.since = new.checked_at
            self.states[name] = new
            self.broker.publish({"type": "cluster_state", "cluster": name, "state": new.to_dict()})
            return new

    def _event(self, name: str, kind: str, detail: dict) -> None:
        log.info("cluster %s: %s %s", name, kind, detail)
        with self.db.session() as s:
            s.add(ClusterEvent(cluster=name, kind=kind, detail=detail))
            s.commit()

    def events(self, name: str | None = None, limit: int = 100) -> list[dict]:
        from sqlalchemy import select
        with self.db.session() as s:
            q = select(ClusterEvent).order_by(ClusterEvent.id.desc()).limit(limit)
            if name:
                q = q.where(ClusterEvent.cluster == name)
            return [e.to_dict() for e in s.scalars(q)]

    def state(self, name: str) -> ClusterState:
        st = self.states.get(name) or ClusterState(name)
        st.simkivo_active = self._active(name)
        return st

    # --- loop ----------------------------------------------------------------------------

    def start(self) -> None:
        if self._task is None:
            self._task = asyncio.create_task(self._loop(), name="cluster-monitor")

    async def _loop(self) -> None:
        while True:
            names = list(self.config.clusters)
            await asyncio.gather(*(self._safe(n) for n in names))
            for gone in set(self.states) - set(names):  # removed on the Clusters page
                self.states.pop(gone, None)
            try:  # runs placed by "auto" that wait too long, with the readings just taken
                for m in await self.runner.move_waiting():
                    self._event(m["from"], "moved", {"run_id": m["run_id"], "to": m["to"]})
            except Exception:
                log.warning("moving waiting runs failed", exc_info=True)
            self._prune()
            await asyncio.sleep(self.every_s)

    async def _safe(self, name: str) -> None:
        try:
            await self.refresh(name)
        except Exception:
            log.warning("cluster %s: monitor failed", name, exc_info=True)

    def _prune(self) -> None:
        with self.db.session() as s:
            s.execute(delete(ClusterEvent).where(ClusterEvent.ts < _now() - timedelta(days=RETENTION_DAYS)))
            s.commit()

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None


def changes(old: ClusterState, new: ClusterState) -> list[tuple[str, dict]]:
    """Events between two readings: the first reading of a cluster records its state."""
    out = []
    if old.checked_at is None:
        out.append(("first_reading", {"status": new.status, "nodes_up": new.nodes_up, "cpus_total": new.cpus_total,
                                      "error": new.error}))
        return out
    if new.status != old.status:
        out.append(("status", {"from": old.status, "to": new.status, "error": new.error}))
    elif new.nodes_up != old.nodes_up and None not in (new.nodes_up, old.nodes_up):
        out.append(("nodes", {"from": old.nodes_up, "to": new.nodes_up, "of": new.nodes_total}))
    if new.solvers is not None and old.solvers is not None and new.solvers != old.solvers:
        out.append(("solvers", {"added": sorted(set(new.solvers) - set(old.solvers)),
                                "removed": sorted(set(old.solvers) - set(new.solvers))}))
    return out

