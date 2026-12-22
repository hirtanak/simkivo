"""Who may use and who may manage each cluster.

A cluster is open (every signed-in user may use it, the default) or restricted (only its members
and administrators see it). Members are users or groups with a role:

- user: sees the cluster, runs on it and opens its terminal.
- manager: also starts and stops it, deploys solvers, changes its settings and its members, but not
  its connection (host, login, provider): that decides where the server runs commands.

Administrators may do everything on every cluster; only they add clusters and run cloud servers.
A restricted cluster a user may not use looks like no cluster at all (not listed, "unknown
cluster"). Runs already queued keep running when someone loses access, and stay theirs to read.
The rules are stored by cluster name, so they also apply to clusters from clusters.yaml.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Boolean, DateTime, String, select
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, Database

ROLES = ("user", "manager")
RANK = {None: 0, "user": 1, "manager": 2, "admin": 3}


def _now() -> datetime:
    return datetime.now(UTC)


class ClusterAccessRecord(Base):
    __tablename__ = "cluster_access"

    cluster: Mapped[str] = mapped_column(String(100), primary_key=True)
    restricted: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ClusterMember(Base):
    __tablename__ = "cluster_members"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    cluster: Mapped[str] = mapped_column(String(100), index=True)
    principal_type: Mapped[str] = mapped_column(String(10))  # user | group
    principal: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(10))  # user | manager
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.principal_type, "principal": self.principal, "role": self.role}


class ClusterPolicy:
    def __init__(self, db: Database, is_admin: Callable[[str], bool],
                 groups_of: Callable[[str], set[str]]) -> None:
        self.db, self.is_admin, self.groups_of = db, is_admin, groups_of

    def _restricted(self, s, cluster: str) -> bool:
        rec = s.get(ClusterAccessRecord, cluster)
        return bool(rec and rec.restricted)

    def role(self, user: str, cluster: str) -> str | None:
        """admin | manager | user | None (may not use it)."""
        if self.is_admin(user):
            return "admin"
        groups = self.groups_of(user)
        with self.db.session() as s:
            roles = {m.role for m in s.scalars(select(ClusterMember).where(ClusterMember.cluster == cluster))
                     if (m.principal_type == "user" and m.principal == user)
                     or (m.principal_type == "group" and m.principal in groups)}
            restricted = self._restricted(s, cluster)
        if "manager" in roles:
            return "manager"
        return "user" if roles or not restricted else None

    def can_use(self, user: str, cluster: str) -> bool:
        return self.role(user, cluster) is not None

    def visible(self, user: str, names: Iterable[str]) -> list[str]:
        return [n for n in names if self.can_use(user, n)]

    def require(self, user: str, cluster: str, need: str = "user") -> str:
        """The user's role on the cluster if at least `need` (user | manager | admin).
        A cluster they may not use is KeyError (looks absent); too weak a role, PermissionError."""
        role = self.role(user, cluster)
        if role is None:
            raise KeyError(f"cluster {cluster!r} not found")
        if RANK[role] < RANK[need]:
            raise PermissionError(f"this needs {'an administrator' if need == 'admin' else 'a manager'} "
                                  f"of cluster {cluster!r}")
        return role

    def get(self, cluster: str) -> dict[str, Any]:
        with self.db.session() as s:
            members = [m.to_dict() for m in s.scalars(select(ClusterMember)
                                                      .where(ClusterMember.cluster == cluster)
                                                      .order_by(ClusterMember.created_at))]
            return {"restricted": self._restricted(s, cluster), "members": members}

    def set(self, user: str, cluster: str, restricted: bool, members: list[dict]) -> dict[str, Any]:
        """Replace the cluster's access rules (its managers and administrators)."""
        self.require(user, cluster, "manager")
        clean: dict[tuple[str, str], str] = {}
        for m in members:
            kind, who, role = m.get("type"), str(m.get("principal", "")).strip(), m.get("role")
            if kind not in ("user", "group") or not who or role not in ROLES:
                raise ValueError("each member needs type user|group, principal and role user|manager")
            clean[(kind, who)] = role
        if not self.is_admin(user):
            groups = self.groups_of(user)
            if not any(role == "manager" and (who == user if kind == "user" else who in groups)
                       for (kind, who), role in clean.items()):
                raise ValueError("you would no longer manage this cluster; keep yourself (or a "
                                 "group of yours) as a manager, or ask an administrator")
        with self.db.session() as s:
            rec = s.get(ClusterAccessRecord, cluster)
            if rec is None:
                s.add(ClusterAccessRecord(cluster=cluster, restricted=restricted, updated_by=user))
            else:
                rec.restricted, rec.updated_by = restricted, user
            for m in s.scalars(select(ClusterMember).where(ClusterMember.cluster == cluster)):
                s.delete(m)
            s.flush()
            for (kind, who), role in clean.items():
                s.add(ClusterMember(cluster=cluster, principal_type=kind, principal=who, role=role,
                                    created_by=user))
            s.commit()
        return self.get(cluster)

    def forget(self, cluster: str) -> None:
        """A removed cluster's rules go with it (a new cluster of the same name starts open)."""
        with self.db.session() as s:
            rec = s.get(ClusterAccessRecord, cluster)
            if rec is not None:
                s.delete(rec)
            for m in s.scalars(select(ClusterMember).where(ClusterMember.cluster == cluster)):
                s.delete(m)
            s.commit()
