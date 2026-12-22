"""Cloud servers and long-running operations.

A cloud server (an Azure CycleCloud VM, ...) is created by a provisioner from `simkivo_cloud`;
clusters created on it are added to the cluster registry. Creating or deleting takes minutes, so
each request starts an *operation*: it runs in the background, records every step in the database
and publishes it as an SSE event, and survives a page reload (not an API restart: interrupted
operations are marked so, and the provisioner's steps are safe to run again).
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
import traceback
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from simkivo_cloud import CloudError, CloudProvisioner, available, load
from simkivo_scheduler.check import deploy_solvers, run_test_job
from simkivo_scheduler.providers import ProviderError
from simkivo_scheduler.transport import TransportError
from sqlalchemy import JSON, DateTime, String, Text, select
from sqlalchemy.orm import Mapped, mapped_column

from .clusters import ClusterRegistry
from .db import Base, Database
from .events import Broker

log = logging.getLogger(__name__)
oplog = logging.getLogger("simkivo.cloud")  # cloud.jsonl: every operation, step and outcome


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(v: datetime | None) -> str | None:
    if v is None:
        return None
    return (v if v.tzinfo else v.replace(tzinfo=UTC)).isoformat()


class CloudServer(Base):
    __tablename__ = "cloud_servers"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40))  # provisioner, e.g. azure-cyclecloud
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    # provisioner's record (addresses, resource group, ...); never secrets
    record: Mapped[dict] = mapped_column(JSON, default=dict)
    # creating | ready | failed | deleting
    state: Mapped[str] = mapped_column(String(20), default="creating")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "kind": self.kind, "spec": self.spec, "record": self.record,
                "state": self.state, "created_at": _iso(self.created_at),
                "updated_at": _iso(self.updated_at)}


class Operation(Base):
    __tablename__ = "operations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    # create_server | delete_server | create_cluster | delete_cluster
    action: Mapped[str] = mapped_column(String(40))
    target: Mapped[str] = mapped_column(String(100))
    # running | succeeded | failed | interrupted
    state: Mapped[str] = mapped_column(String(20), default="running", index=True)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)

    def to_dict(self) -> dict[str, Any]:
        return {"id": self.id, "action": self.action, "target": self.target, "state": self.state,
                "steps": self.steps, "error": self.error, "created_at": _iso(self.created_at),
                "updated_at": _iso(self.updated_at)}


@dataclass
class NodeAccounts:
    """People's own accounts on one cloud server (`cloud`: on one of its clusters)."""

    prov: CloudProvisioner
    server: dict[str, Any]
    cloud: dict[str, Any] | None

    async def names(self) -> set[str]:
        return await self.prov.account_names(self.server)

    async def allow(self, user: str, public_key: str) -> None:
        await self.prov.allow_account(self.server, self.cloud, user, public_key)

    async def end(self, user: str) -> None:
        await self.prov.end_account(self.server, self.cloud, user)

    async def retire(self, user: str) -> None:
        await self.prov.retire_account(self.server, user)


class CloudService:
    def __init__(self, db: Database, registry: ClusterRegistry, broker: Broker, data_dir: Path,
                 loader=load) -> None:
        self.db, self.registry, self.broker = db, registry, broker
        self.workdir = data_dir / "cloud"
        self.workdir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self._load = loader
        self._tasks: dict[str, asyncio.Task] = {}
        self.autostop: Any = None  # set by the app: started clusters count as active
        self.on_cluster_created: Any = None  # (owner, cluster name), set by the app
        self.on_server_deleted: Any = None  # (server name), set by the app
        with db.session() as s:  # an API restart stops whatever was running
            for op in s.scalars(select(Operation).where(Operation.state == "running")):
                op.state, op.error = "interrupted", "the API restarted during this operation"
            s.commit()

    def provisioner(self, kind: str) -> CloudProvisioner:
        try:
            return self._load(kind, self.workdir)
        except CloudError as e:
            raise ValueError(str(e)) from e

    @staticmethod
    def kinds() -> list[str]:
        return available()

    # servers ----------------------------------------------------------------------------

    def servers(self) -> list[CloudServer]:
        with self.db.session() as s:
            return list(s.scalars(select(CloudServer).order_by(CloudServer.created_at)))

    def server(self, name: str) -> CloudServer:
        with self.db.session() as s:
            srv = s.get(CloudServer, name)
        if srv is None:
            raise KeyError(f"cloud server {name!r} not found")
        return srv

    def _set_server(self, name: str, **fields: Any) -> None:
        with self.db.session() as s:
            srv = s.get(CloudServer, name)
            for k, v in fields.items():
                setattr(srv, k, v)
            s.commit()
        self.broker.publish({"type": "cloud_server", "name": name, "owner": "*"})

    # operations -------------------------------------------------------------------------

    def operations(self, owner: str, limit: int = 50) -> list[Operation]:
        with self.db.session() as s:
            return list(s.scalars(select(Operation).where(Operation.owner_id == owner)
                                  .order_by(Operation.created_at.desc()).limit(limit)))

    def operation(self, owner: str, op_id: str) -> Operation:
        with self.db.session() as s:
            op = s.get(Operation, op_id)
        if op is None or op.owner_id != owner:
            raise KeyError(f"operation {op_id!r} not found")
        return op

    def _busy(self, target: str) -> None:
        with self.db.session() as s:
            if s.scalars(select(Operation).where(Operation.target == target,
                                                 Operation.state == "running")).first():
                raise ValueError(f"an operation on {target!r} is still running")

    def _start(self, owner: str, action: str, target: str, work) -> Operation:
        self._busy(target)
        with self.db.session() as s:
            op = Operation(owner_id=owner, action=action, target=target, steps=[])
            s.add(op)
            s.commit()
            s.refresh(op)
        op_id = op.id
        started = time.monotonic()
        ctx = {"operation_id": op_id, "action": action, "target": target, "owner": owner}
        oplog.info("operation %s %s started", action, target, extra={"event": "cloud.operation", **ctx,
                                                                     "state": "running"})

        async def progress(step: str, state: str, detail: str) -> None:
            oplog.info("%s %s: %s %s", action, target, step, state,
                       extra={"event": "cloud.step", **ctx, "step": step, "state": state,
                              "detail": detail[:2000]})
            with self.db.session() as s:
                o = s.get(Operation, op_id)
                steps = [dict(x) for x in o.steps]
                entry = next((x for x in steps if x["step"] == step), None)
                if entry is None:
                    entry = {"step": step, "started_at": _now().isoformat()}
                    steps.append(entry)
                entry.update(state=state, detail=detail)
                if state in ("done", "failed", "skipped"):
                    entry["finished_at"] = _now().isoformat()
                o.steps = steps
                s.commit()
                data = o.to_dict()
            self.broker.publish({"type": "operation", "operation": data, "owner": owner})

        def finish(state: str, error: str | None) -> None:
            oplog.log(logging.INFO if state == "succeeded" else logging.WARNING,
                      "operation %s %s %s", action, target, state,
                      extra={"event": "cloud.operation", **ctx, "state": state, "error": error,
                             "duration_ms": round((time.monotonic() - started) * 1000)})
            with self.db.session() as s:
                o = s.get(Operation, op_id)
                o.state, o.error = state, error
                s.commit()
                data = o.to_dict()
            self.broker.publish({"type": "operation", "operation": data, "owner": owner})

        async def runner() -> None:
            try:
                await work(progress)
            except asyncio.CancelledError:
                finish("interrupted", "cancelled")
                raise
            except Exception as e:  # noqa: BLE001 - shown to the user; details stay in the log
                log.error("operation %s (%s %s) failed:\n%s", op_id, action, target,
                          "".join(traceback.format_exception(e)))
                finish("failed", str(e) if isinstance(e, (CloudError, ValueError, TransportError,
                                              ProviderError, FileNotFoundError))
                       else f"{type(e).__name__}: see the API log")
            else:
                finish("succeeded", None)

        self._tasks[op_id] = asyncio.get_running_loop().create_task(runner())
        return op

    # actions ----------------------------------------------------------------------------

    def create_server(self, owner: str, kind: str, name: str, spec: dict,
                      clusters: list[dict] | None = None, runner: Any = None) -> Operation:
        """Create a server; `clusters` ({name, spec, deploy_solvers}) are created on it once it
        is ready, each as its own operation."""
        prov = self.provisioner(kind)
        if name in {s.name for s in self.servers()}:
            raise ValueError(f"cloud server {name!r} already exists")
        clusters = clusters or []
        for c in clusters:
            if c["name"] in self.registry.config.clusters:
                raise ValueError(f"cluster {c['name']!r} already exists")
        if len({c["name"] for c in clusters}) != len(clusters):
            raise ValueError("the clusters need different names")
        with self.db.session() as s:
            s.add(CloudServer(name=name, kind=kind, spec=spec, record={}, state="creating"))
            s.commit()

        async def work(progress):
            try:
                record = await prov.create_server(name, spec, progress)
            except BaseException:
                self._set_server(name, state="failed")
                raise
            self._set_server(name, record=record, state="ready")
            for c in clusters:
                self.create_cluster(owner, name, c["name"], c.get("spec") or {}, runner,
                                    c.get("deploy_solvers", True))
                await progress(f"cluster {c['name']}", "done", "started as its own operation")
        return self._start(owner, "create_server", name, work)

    def delete_server(self, owner: str, name: str) -> Operation:
        srv = self.server(name)
        if used := [n for n, rec in self._cloud_clusters() if rec.get("server") == name]:
            raise ValueError(f"delete the clusters on {name!r} first: {', '.join(used)}")
        prov = self.provisioner(srv.kind)

        async def work(progress):
            self._set_server(name, state="deleting")
            if srv.record.get("resource_group"):
                await prov.delete_server({**srv.record, "name": name}, progress)
            with self.db.session() as s:
                s.delete(s.get(CloudServer, name))
                s.commit()
            if self.on_server_deleted:
                self.on_server_deleted(name)
            self.broker.publish({"type": "cloud_server", "name": name, "owner": "*"})
        return self._start(owner, "delete_server", name, work)

    def _cloud_clusters(self) -> list[tuple[str, dict]]:
        out = []
        for n in list(self.registry.config.clusters):
            rec = self.registry.record(n)
            if rec is not None and rec.cloud:
                out.append((n, rec.cloud))
        return out

    def create_cluster(self, owner: str, server_name: str, name: str, spec: dict,
                       runner: Any = None, deploy: bool = True) -> Operation:
        srv = self.server(server_name)
        if srv.state != "ready":
            raise ValueError(f"cloud server {server_name!r} is {srv.state}")
        if name in self.registry.config.clusters:
            raise ValueError(f"cluster {name!r} already exists")
        prov = self.provisioner(srv.kind)

        async def work(progress):
            out = await prov.create_cluster({**srv.record, "name": server_name}, name, spec, progress)
            self.registry.add(name, out["config"], cloud=out["cloud"])
            if self.on_cluster_created:
                self.on_cluster_created(owner, name)
            self.broker.publish({"type": "cluster", "name": name, "owner": "*"})
            if deploy and runner is not None:
                try:
                    await self._deploy(name, runner.cluster(name), progress, opencourant=True)
                except Exception as e:  # the cluster is usable; deploy again later
                    log.warning("deploying solvers to %s failed", name, exc_info=True)
                    await progress("solvers", "failed", f"{str(e)[:300]} (use Deploy solvers "
                                   "on the cluster to try again)")
        return self._start(owner, "create_cluster", name, work)

    async def _deploy(self, name: str, cluster: Any, progress, opencourant: bool,
                      calculix: bool = False, su2: bool = False) -> None:
        source = Path(os.environ.get("SIMKIVO_SOLVERS_SRC", "solvers"))
        extra = [s for s, on in (("OpenCourant", opencourant), ("CalculiX", calculix), ("SU2", su2)) if on]
        await progress("solvers", "running", "copy the solver wrappers"
                       + (f" and install {' and '.join(extra)}" if extra else ""))
        lines: list[str] = []
        await deploy_solvers(cluster, source, opencourant=opencourant, log=lines.append, calculix=calculix,
                             su2=su2)
        if any("read-only" in ln for ln in lines):
            await progress("solvers", "skipped", lines[-1])
            return
        await progress("solvers", "done", self.registry.config.clusters[name].solvers_root
                       + (f" ({' and '.join(extra)} installed)" if extra else ""))

    def deploy_solvers(self, owner: str, name: str, runner: Any, opencourant: bool = True,
                       calculix: bool = False, su2: bool = False) -> Operation:
        """Copy the solver wrappers (and install OpenCourant / CalculiX) on any registered
        cluster; a stopped cloud cluster is started first."""
        cfg = self.registry.config.clusters.get(name)
        if cfg is None:
            raise KeyError(f"cluster {name!r} not found")

        async def work(progress):
            cluster = runner.cluster(name)
            if cfg.provider != "onprem":
                if self.autostop:
                    self.autostop.touch(name)
                await progress("start", "running", "make sure the cluster is up")
                await cluster.provider.ensure_ready()
                await progress("start", "done", "")
            await self._deploy(name, cluster, progress, opencourant, calculix, su2)
        return self._start(owner, "deploy_solvers", name, work)

    def test_job(self, owner: str, name: str, runner: Any, nodes: int | None = None) -> Operation:
        """Run a small job on the cluster's compute nodes; each finding is a step."""
        cfg = self.registry.config.clusters.get(name)
        if cfg is None:
            raise KeyError(f"cluster {name!r} not found")

        async def work(progress):
            if self.autostop and cfg.provider != "onprem":
                self.autostop.touch(name)
            await progress("test job", "running", "submit a job of at most 5 minutes")
            items = await run_test_job(runner.cluster(name), nodes)
            for i in items:
                await progress(i.name, "failed" if i.status == "fail" else
                               "skipped" if i.status == "warn" else "done", i.detail)
            if bad := [i for i in items if i.status == "fail"]:
                raise ValueError("; ".join(f"{i.name}: {i.detail}" for i in bad))
        return self._start(owner, "test_cluster", name, work)

    def delete_cluster(self, owner: str, name: str) -> Operation:
        rec = self.registry.record(name)
        if rec is None or not rec.cloud:
            raise ValueError(f"cluster {name!r} was not created by Simkivo in a cloud")
        self.registry.ensure_idle(name)
        srv = self.server(rec.cloud["server"])
        prov = self.provisioner(srv.kind)

        async def work(progress):
            await prov.delete_cluster({**srv.record, "name": srv.name}, rec.cloud, progress)
            self.registry.delete(name)
            self.broker.publish({"type": "cluster", "name": name, "owner": "*"})
        return self._start(owner, "delete_cluster", name, work)

    def server_power_op(self, owner: str, name: str, action: str, runner: Any) -> Operation:
        """Start or stop (deallocate) a cloud server. Stopping first stops its clusters: their
        nodes would otherwise keep running, unmanaged and billed."""
        srv = self.server(name)
        if srv.state != "ready":
            raise ValueError(f"cloud server {name!r} is {srv.state}")
        prov = self.provisioner(srv.kind)
        record = {**srv.record, "name": name}
        clusters = [n for n, rec in self._cloud_clusters() if rec.get("server") == name]
        if action == "stop":
            for n in clusters:
                self.registry.ensure_idle(n)

        async def work(progress):
            if action == "start":
                await prov.start_server(record, progress)
            else:
                for n in clusters:
                    await progress(f"stop {n}", "running", "remove its nodes")
                    try:
                        await runner.cluster(n).provider.stop()
                        await progress(f"stop {n}", "done", "")
                    except Exception as e:  # noqa: BLE001 - already stopped is fine
                        await progress(f"stop {n}", "skipped", str(e)[:200])
                await prov.stop_server(record, progress)
            self.broker.publish({"type": "cloud_server", "name": name, "owner": "*"})
        return self._start(owner, f"{action}_server", name, work)

    def build_image(self, owner: str, name: str) -> Operation:
        """Bake the node software into an image on the server's gallery; new clusters use it."""
        srv = self.server(name)
        if srv.state != "ready":
            raise ValueError(f"cloud server {name!r} is {srv.state}")
        prov = self.provisioner(srv.kind)

        async def work(progress):
            out = await prov.build_image({**srv.record, "name": name}, progress)
            self._set_server(name, record={**self.server(name).record, **out})
        return self._start(owner, "build_image", name, work)

    async def cluster_disks(self, cluster: str) -> list[dict]:
        """Disks a cloud cluster keeps (kept while stopped, attached again when it starts)."""
        rec = self.registry.record(cluster)
        if rec is None or not rec.cloud:
            return []
        srv = self.server(rec.cloud["server"])
        disks = await self.provisioner(srv.kind).cluster_disks({**srv.record, "name": srv.name},
                                                              rec.cloud["cluster_name"])
        return [{"name": d.get("name"), "size_gb": d.get("diskSizeGB"), "state": d.get("diskState"),
                 "sku": (d.get("sku") or {}).get("name")} for d in disks]

    async def trust_node(self, cluster: str, host: str) -> None:
        """Record a node's host key (read through the cluster's cloud server) before SSH to it."""
        rec = self.registry.record(cluster)
        if rec is None or not rec.cloud:
            return
        srv = self.server(rec.cloud["server"])
        kh = self.registry.config.clusters[cluster].transport.known_hosts
        if kh:
            await self.provisioner(srv.kind).trust_host({**srv.record, "name": srv.name}, host,
                                                        Path(kh).expanduser())

    def node_accounts(self, cluster: str) -> NodeAccounts | None:
        """People's own accounts on a cluster's nodes, if its cloud can make them."""
        rec = self.registry.record(cluster)
        if rec is None or not rec.cloud:
            return None
        return self.server_accounts(rec.cloud["server"], rec.cloud)

    def server_accounts(self, server: str, cloud: dict | None = None) -> NodeAccounts | None:
        try:
            srv = self.server(server)
            prov = self.provisioner(srv.kind)
        except (KeyError, ValueError):
            return None
        if not prov.node_accounts:
            return None
        return NodeAccounts(prov, {**srv.record, "name": srv.name}, cloud)

    async def node_problems(self, cluster: str) -> list[str]:
        """Nodes of a cloud cluster that fail to set up ([] for other clusters)."""
        rec = self.registry.record(cluster)
        if rec is None or not rec.cloud:
            return []
        srv = self.server(rec.cloud["server"])
        return await self.provisioner(srv.kind).node_problems({**srv.record, "name": srv.name},
                                                              rec.cloud)

    async def server_power(self, name: str) -> str:
        srv = self.server(name)
        return await self.provisioner(srv.kind).server_power({**srv.record, "name": name})

    def power(self, owner: str, name: str, action: str, runner: Any) -> Operation:
        """Start (and wait until ready) or stop a cloud cluster through its provider."""
        cfg = self.registry.config.clusters.get(name)
        if cfg is None:
            raise KeyError(f"cluster {name!r} not found")
        if cfg.provider == "onprem":
            raise ValueError(f"cluster {name!r} is on-premises: it is always up")
        if action == "stop":
            self.registry.ensure_idle(name)

        async def work(progress):
            if action == "start" and self.autostop:
                self.autostop.touch(name)
            provider = runner.cluster(name).provider
            await progress(action, "running", "this can take several minutes")
            await (provider.ensure_ready() if action == "start" else provider.stop())
            await progress(action, "done", "")
            self.broker.publish({"type": "cluster", "name": name, "owner": "*"})
        return self._start(owner, f"{action}_cluster", name, work)

    def spawn(self, coro) -> None:
        """Background work that must not outlive the API (e.g. warming a cache)."""
        t = asyncio.get_running_loop().create_task(coro)
        self._tasks[f"bg-{id(t)}"] = t
        t.add_done_callback(lambda _t: self._tasks.pop(f"bg-{id(_t)}", None))

    async def close(self) -> None:
        for t in self._tasks.values():
            t.cancel()
