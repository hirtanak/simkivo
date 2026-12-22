"""Cluster registry: clusters.yaml (read-only, takes precedence) plus clusters added at run time,
stored in the database (by the dashboard, the API or a cloud provisioner).

Every part of the API shares one `Config` object; the registry edits its `clusters` dict in place,
so a change applies without a restart. A cluster with runs still queued or running cannot be
changed or removed, and SSH key paths must stay inside ~/.ssh or the data directory's `cloud/`
folder (a stored config cannot make the server read an arbitrary file as a key).
"""

from __future__ import annotations

import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from simkivo_scheduler.config import ClusterConfig, Config, SSHTransportConfig, TransportConfig
from sqlalchemy import JSON, DateTime, String, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, Database

log = logging.getLogger(__name__)
NAME = re.compile(r"^[a-z][a-z0-9-]{1,40}$")
# where commands run and which logins the server uses for it: only administrators change these
CONNECTION = ("transport", "provider", "cyclecloud", "parallelcluster")


def _now() -> datetime:
    return datetime.now(UTC)


class ClusterRecord(Base):
    __tablename__ = "clusters"

    name: Mapped[str] = mapped_column(String(100), primary_key=True)
    config: Mapped[dict] = mapped_column(JSON)
    # what a cloud provisioner made it from (provider, resource ids, ...); None = added by hand
    cloud: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ClusterRegistry:
    def __init__(self, db: Database, config: Config, data_dir: Path, runner: Any) -> None:
        self.db, self.config, self.runner = db, config, runner
        self.yaml_names = set(config.clusters)
        self.checks: dict[str, dict] = {}  # last readiness check of each cluster, for its card
        self.on_delete: Any = None  # (name) -> None, after a cluster is removed
        self.key_roots = [Path("~/.ssh").expanduser().resolve(), (data_dir / "cloud").resolve()]
        with db.session() as s:
            records = list(s.scalars(select(ClusterRecord)))
        for rec in records:
            if rec.name in self.yaml_names:
                log.warning("cluster %s is in clusters.yaml and in the database; using the YAML one",
                            rec.name)
                continue
            try:
                config.clusters[rec.name] = ClusterConfig.model_validate(rec.config)
            except ValidationError:
                log.exception("stored cluster %s is invalid; skipped", rec.name)

    def source(self, name: str) -> str:
        if name in self.yaml_names:
            return "yaml"
        if name in self.config.clusters:
            return "db"
        raise KeyError(f"cluster {name!r} not found")

    def changed_at(self) -> dict[str, str]:
        """When the clusters kept in the database were added or last changed."""
        with self.db.session() as s:
            return {n: t.replace(tzinfo=UTC).isoformat()
                    for n, t in s.execute(select(ClusterRecord.name, ClusterRecord.updated_at))}

    def note_check(self, name: str, items: list[Any]) -> None:
        self.checks[name] = {"at": _now().isoformat(), "fail": sum(i.status == "fail" for i in items),
                             "warn": sum(i.status == "warn" for i in items)}

    def record(self, name: str) -> ClusterRecord | None:
        with self.db.session() as s:
            return s.get(ClusterRecord, name)

    def _validate(self, cfg: dict) -> ClusterConfig:
        c = ClusterConfig.model_validate(cfg)
        self.check_paths(c.transport, *([c.cyclecloud.ssh] if c.cyclecloud and c.cyclecloud.ssh else []))
        return c

    def check_paths(self, *transports: TransportConfig) -> None:
        """Key and known_hosts files: only where SSH files belong."""
        for t in transports:
            if not isinstance(t, SSHTransportConfig):
                continue
            for label, path in (("key_file", t.key_file), ("known_hosts", t.known_hosts)):
                if path and not any(Path(path).expanduser().resolve().is_relative_to(root)
                                    for root in self.key_roots):
                    raise ValueError(f"{label} must be inside ~/.ssh or the data directory's cloud/ "
                                     f"folder (got {path})")

    def ensure_idle(self, name: str) -> None:
        if any(r.cluster == name for r in self.db.active()):
            raise ValueError(f"cluster {name!r} has runs queued or running; wait for them or "
                             "cancel them first")

    def add(self, name: str, cfg: dict, cloud: dict | None = None) -> ClusterConfig:
        if not NAME.match(name):
            raise ValueError("cluster names: lower-case letters, digits and '-', starting with a "
                             "letter, 2-41 characters")
        if name in self.config.clusters:
            raise ValueError(f"cluster {name!r} already exists")
        c = self._validate(cfg)
        with self.db.session() as s:
            s.add(ClusterRecord(name=name, config=c.model_dump(mode="json"), cloud=cloud))
            s.commit()
        self.config.clusters[name] = c
        return c

    def _check_manager_change(self, name: str, new: ClusterConfig) -> None:
        """What a cluster's manager, who is not an administrator, may not change."""
        old = self.config.clusters[name]
        if old.transport.type == "local":  # its setup lines and jobs run on this server
            raise PermissionError("this cluster runs on the Simkivo server itself; only administrators "
                                  "change its settings")
        changed = [f for f in CONNECTION if getattr(old, f) != getattr(new, f)]
        if changed:
            raise PermissionError(f"only administrators change a cluster's connection ({', '.join(changed)})")

    def update(self, name: str, cfg: dict, cloud: dict | None = None, *, admin: bool = True) -> ClusterConfig:
        if self.source(name) == "yaml":
            raise ValueError(f"cluster {name!r} comes from clusters.yaml; edit that file instead")
        self.ensure_idle(name)
        c = self._validate(cfg)
        if not admin:
            self._check_manager_change(name, c)
        with self.db.session() as s:
            rec = s.get(ClusterRecord, name)
            rec.config = c.model_dump(mode="json")
            if cloud is not None:
                rec.cloud = cloud
            s.commit()
        self.config.clusters[name] = c
        self.checks.pop(name, None)  # of the old settings
        self.runner.forget(name)  # the next use connects with the new settings
        return c

    def delete(self, name: str) -> None:
        if self.source(name) == "yaml":
            raise ValueError(f"cluster {name!r} comes from clusters.yaml; remove it there")
        self.ensure_idle(name)
        with self.db.session() as s:
            s.delete(s.get(ClusterRecord, name))
            s.commit()
        self.config.clusters.pop(name, None)
        self.checks.pop(name, None)
        self.runner.forget(name)
        if self.on_delete is not None:  # e.g. its access rules
            self.on_delete(name)
