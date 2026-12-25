"""Where runs go: Simkivo's own core limit per cluster, and choosing a cluster for `auto`.

Admission: a cluster with `max_simkivo_cores` takes at most that many of Simkivo's ranks at once.
Ranks in use are counted from the database (so they survive a restart): every submitted run that
has not ended, except the elements of a job array beyond its parallel limit. A run that does not
fit waits in Simkivo (state QUEUED) until earlier runs end, oldest first; a job array is submitted
with as many parallel elements as fit (at least one).

Placement: `auto` (every cluster the user may use) or `auto:a,b` (only those) chooses, among the
clusters that may run the product (the user may use it, its solver is there, the ranks fit and it
answers), the one with the earliest expected finish: the wait until the ranks are free plus the run
time. The run time is the median of earlier completed runs of the product on that cluster, else on
any cluster. The choice and its reasons are kept in the run's `placement`.
"""

from __future__ import annotations

import asyncio
import statistics
from collections.abc import Callable
from typing import Any

from simkivo_scheduler.models import Resources
from sqlalchemy import select

from .db import Database, Run
from .products import PRODUCTS

AUTO = "auto"
# states before a job exists: counted through the admission's own reservations
NOT_SUBMITTED = {"building", "submitting", "QUEUED"}
USABLE = {"ok", "partial"}


def is_auto(cluster: str | None) -> bool:
    return bool(cluster) and (cluster == AUTO or cluster.startswith(AUTO + ":"))


def requested(cluster: str) -> list[str] | None:
    """`auto:a,b` -> [a, b]; `auto` -> None (all)."""
    _, _, names = cluster.partition(":")
    return [n.strip() for n in names.split(",") if n.strip()] or None


def ranks_in_use(db: Database, cluster: str) -> int:
    """Simkivo's ranks on the cluster: submitted runs that have not ended, each job array counted
    up to its parallel limit."""
    total, arrays = 0, {}  # job id -> [active elements, ranks each, parallel limit]
    for r in db.active():
        if r.cluster != cluster or r.state in NOT_SUBMITTED:
            continue
        arr = (r.build_info or {}).get("array")
        if arr:
            a = arrays.setdefault(arr["job"], [0, r.ntasks, arr.get("parallel")])
            a[0] += 1
        else:
            total += r.ntasks
    return total + sum(min(n, par or n) * ntasks for n, ntasks, par in arrays.values())


class Admission:
    """Simkivo's core limit per cluster: runs over it wait (QUEUED) in the order they came."""

    def __init__(self, db: Database, config: Any) -> None:
        self.db, self.config = db, config
        self._changed = asyncio.Event()
        self._waiting: dict[str, list[str]] = {}  # cluster -> run ids waiting, oldest first
        self._reserved: dict[str, int] = {}  # cluster -> ranks admitted but not yet submitted

    def limit(self, cluster: str) -> int | None:
        return self.config.clusters[cluster].max_simkivo_cores

    def used(self, cluster: str) -> int:
        return ranks_in_use(self.db, cluster) + self._reserved.get(cluster, 0)

    def free(self, cluster: str) -> int | None:
        lim = self.limit(cluster)
        return None if lim is None else max(0, lim - self.used(cluster))

    def notify(self) -> None:
        """A run ended or was cancelled: waiting runs look again."""
        self._changed.set()

    async def acquire(self, cluster: str, run_ids: list[str], ntasks: int,
                      set_state: Callable[..., Any], cancelled: Callable[[str], bool]) -> int:
        """Wait until the cluster has room under its limit; return how many of the runs may run at
        once (all of them without a limit). The ranks stay reserved until release()."""
        lim = self.limit(cluster)
        if lim is None:
            return len(run_ids)
        if ntasks > lim:
            raise ValueError(f"{ntasks} ranks exceed Simkivo's limit on {cluster} ({lim} cores, max_simkivo_cores)")
        queue = self._waiting.setdefault(cluster, [])
        key = run_ids[0]
        queue.append(key)
        noted = False
        try:
            while True:
                if all(cancelled(r) for r in run_ids):
                    return 0
                free = lim - self.used(cluster)
                if queue[0] == key and free >= ntasks:
                    n = min(len(run_ids), free // ntasks)
                    self._reserved[cluster] = self._reserved.get(cluster, 0) + n * ntasks
                    if noted:
                        for r in run_ids:
                            if not cancelled(r):
                                set_state(r, state="submitting", notice=None)
                    return n
                ahead = queue.index(key)
                note = (f"waiting for Simkivo's limit on {cluster}: {self.used(cluster)} of {lim} cores in use"
                        + (f", {ahead} run{'s' if ahead > 1 else ''} ahead" if ahead else ""))[:500]
                for r in run_ids:
                    if not cancelled(r):
                        set_state(r, state="QUEUED", notice=note)
                noted = True
                self._changed.clear()
                try:
                    await asyncio.wait_for(self._changed.wait(), 15.0)
                except TimeoutError:
                    pass
        finally:
            queue.remove(key)
            self._changed.set()  # the next one in line looks

    def release(self, cluster: str, ranks: int) -> None:
        """The reserved ranks were submitted (now counted from the database) or not used."""
        if cluster in self._reserved:
            self._reserved[cluster] = max(0, self._reserved[cluster] - ranks)
        self._changed.set()


class Placer:
    """Chooses a cluster for `auto` from the cluster monitor's readings."""

    def __init__(self, runner: Any, monitor: Any = None) -> None:
        self.runner, self.monitor = runner, monitor

    def candidates(self, owner: str, product: str, ntasks: int, only: list[str] | None) -> tuple[list[str], dict]:
        config, out, why = self.runner.config, [], {}
        solver = PRODUCTS[product].solver
        for name in only or list(config.clusters):
            cfg = config.clusters.get(name)
            if cfg is None:
                why[name] = "no such cluster"
                continue
            if self.runner.may_use is not None and not self.runner.may_use(owner, name):
                why[name] = "not yours to use"
                continue
            if cfg.solvers is not None and solver not in cfg.solvers:
                why[name] = f"no {solver}"
                continue
            try:
                self.runner.check_ranks(name, ntasks)
            except ValueError as e:
                why[name] = str(e)
                continue
            if cfg.max_simkivo_cores is not None and ntasks > cfg.max_simkivo_cores:
                why[name] = f"{ntasks} ranks > Simkivo's limit {cfg.max_simkivo_cores}"
                continue
            st = self.monitor.state(name) if self.monitor else None
            if st is not None and st.checked_at is not None:
                if st.status not in USABLE and st.status != "unknown":
                    why[name] = f"cluster {st.status}"
                    continue
                if st.solvers is not None and solver != "openfoam" and not any(
                        s.split("-")[0] == solver for s in st.solvers):
                    why[name] = f"{solver} not installed"
                    continue
            out.append(name)
        return out, why

    def runtime_s(self, owner: str, product: str, cluster: str) -> float | None:
        """Median wall time of the product's latest completed runs on the cluster (anyone's: only
        the time is used), else on any cluster."""
        with self.runner.db.session() as s:
            rows = s.execute(select(Run.cluster, Run.kpis).where(Run.product == product, Run.state == "COMPLETED")
                             .order_by(Run.created_at.desc()).limit(500)).all()
        walls = [(c, k["_usage"]["wall_s"]) for c, k in rows
                 if isinstance((k or {}).get("_usage"), dict) and k["_usage"].get("wall_s")]
        here = [w for c, w in walls if c == cluster]
        return statistics.median(here) if here else statistics.median(w for _, w in walls) if walls else None

    def choose(self, owner: str, product: str, ntasks: int, cluster: str, count: int = 1) -> tuple[str, dict]:
        """(cluster, placement record). ValueError when no cluster may run it."""
        names, why = self.candidates(owner, product, ntasks, requested(cluster))
        if not names:
            raise ValueError("no cluster can run this now: " + "; ".join(f"{k}: {v}" for k, v in why.items()))
        per = {}
        for name in names:
            cfg = self.runner.config.clusters[name]
            st = self.monitor.state(name) if self.monitor else None
            k = cfg.kubernetes
            per_rank = k.cpus_per_rank if k is not None else 1.0
            free_nodes = st is not None and st.checked_at is not None and st.status in USABLE and _fits(
                st.free_ranks, ntasks, cfg.max_tasks_per_node)
            admit = self.runner.admission.free(name)
            fits_now = free_nodes and (admit is None or admit >= ntasks)
            run = self.runtime_s(owner, product, name)
            # parallel slots: how many of the runs can go at once (node ranks and Simkivo's limit)
            slots = max(1, min(sum(r // ntasks for r in (st.free_ranks if st else [])) or 1,
                               (admit // ntasks) if admit is not None else 10**6))
            waves = -(-count // slots)
            wait = 0.0 if fits_now else (run or 3600.0)  # one run's time until ranks are free
            per[name] = {"fits_now": bool(fits_now), "free_ranks": st.free_ranks if st else None,
                         "simkivo_free": admit, "runtime_s": run, "slots": slots,
                         "expected_s": None if run is None else round(wait + waves * run, 1),
                         "status": st.status if st else None, "cpus_per_rank": per_rank}
        known = [n for n in names if per[n]["expected_s"] is not None]
        if known:
            best = min(known, key=lambda n: (per[n]["expected_s"], -int(per[n]["fits_now"])))
        else:  # no run time anywhere yet: a cluster that can start now, the most free ranks first
            best = max(names, key=lambda n: (per[n]["fits_now"], sum(per[n]["free_ranks"] or [0])))
        return best, {"requested": cluster, "chosen": best, "candidates": per, "excluded": why}


def _fits(free_ranks: list[int], ntasks: int, per_node: int | None) -> bool:
    if not free_ranks:
        return False
    spread = Resources.spread(ntasks, per_node)
    each = spread.ntasks_per_node
    return sum(f >= each for f in free_ranks) >= spread.nodes

