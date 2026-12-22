"""Personal terminal accounts on clusters Simkivo created in a cloud: made and ended by Simkivo.

On such a cluster nobody hands out accounts, so Simkivo asks the cloud server for one per person
(CycleCloud's node users: no sudo, one UID on every node) and allows it on that cluster only.

`reconcile` is the other half: every permission a person was given on a cluster is a row in
terminal_node_grants, and the row goes only when the cloud server and the nodes have confirmed its
end. So access also ends after a restart, a stopped server, or a user deleted from the command line.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import delete, select

from .terminal_accounts import NodeGrant, NodeLogin, TerminalAccount, TerminalAccounts

log = logging.getLogger(__name__)

# accounts of the nodes' software (which a scheduler node may not show yet), and words with a
# meaning in the cloud server's query language
RESERVED = frozenset({
    "root", "admin", "administrator", "ubuntu", "almalinux", "rocky", "azureuser", "slurm", "munge",
    "pbsdata", "postgres", "cyclecloud", "cycle_server", "cycleadmin", "jetpack", "nobody", "user",
    "users", "group", "groups", "permissions", "parent", "self", "target", "my", "true", "false",
    "undefined", "error", "is", "isnt"})


def linux_name(login: str, taken: set[str]) -> str:
    """A Linux account name for a Simkivo login that nobody has yet: letters, digits and '_'."""
    base = re.sub(r"[^a-z0-9_]+", "_", login.split("@")[0].lower()).strip("_")[:24] or "user"
    if not base[0].isalpha():
        base = "u" + base
    name, n = base, 1
    while name in taken or name in RESERVED:
        n += 1
        name = f"{base}{n}"
    return name


class NodeLogins:
    def __init__(self, db: Any, accounts: TerminalAccounts, cloud: Any) -> None:
        self.db, self.accounts, self.cloud = db, accounts, cloud
        self._locks: dict[str, asyncio.Lock] = {}
        self._retry: dict[tuple[str, str], tuple[int, float]] = {}  # (failures, not before)

    def available(self, cluster: str) -> bool:
        return self.cloud is not None and self.cloud.node_accounts(cluster) is not None

    def _lock(self, server: str) -> asyncio.Lock:
        return self._locks.setdefault(server, asyncio.Lock())

    async def allow(self, user: str, cluster: str, local_names: Callable[[], Any]) -> str:
        """Give the person their account on the cluster; its name. `local_names` returns the
        account names a node has by itself."""
        remote = self.cloud.node_accounts(cluster)
        server = remote.server["name"]
        async with self._lock(server):
            name = self._name(server, user)
            if name is None:
                taken = await remote.names() | set(await local_names())
                with self.db.session() as s:
                    taken |= set(s.scalars(select(NodeLogin.linux_user).where(NodeLogin.server == server)))
                    taken.add((self.accounts.config.clusters[cluster].transport.user or "").lower())
                    name = linux_name(user, taken)
                    s.add(NodeLogin(server=server, linux_user=name, user_id=user))
                    s.commit()
            # recorded first: an interrupted attempt is then still ended later
            with self.db.session() as s:
                g = s.get(NodeGrant, (cluster, name))
                if g is None:
                    s.add(NodeGrant(cluster=cluster, linux_user=name, server=server))
                else:
                    g.ended = False
                s.commit()
            self.accounts.register(user, cluster, name)
            await remote.allow(name, self.accounts.public_key(user))
        return name

    def _name(self, server: str, user: str) -> str | None:
        with self.db.session() as s:
            return s.scalar(select(NodeLogin.linux_user).where(NodeLogin.server == server,
                                                               NodeLogin.user_id == user))

    def end(self, user: str, cluster: str) -> None:
        """The person gave their account on the cluster back; `reconcile` carries it out."""
        with self.db.session() as s:
            for g in s.scalars(select(NodeGrant).join(
                    NodeLogin, (NodeLogin.server == NodeGrant.server)
                    & (NodeLogin.linux_user == NodeGrant.linux_user))
                    .where(NodeGrant.cluster == cluster, NodeLogin.user_id == user)):
                g.ended = True
            s.commit()

    def forget_server(self, server: str) -> None:
        with self.db.session() as s:
            s.execute(delete(NodeGrant).where(NodeGrant.server == server))
            s.execute(delete(NodeLogin).where(NodeLogin.server == server))
            s.commit()

    # -- ending access -------------------------------------------------------------------

    def _to_end(self, keep: Callable[[str, str], bool]) -> list[tuple[str, str, str]]:
        """(server, cluster, account) of permissions whose reason is gone."""
        with self.db.session() as s:
            rows = [(g.server, g.cluster, g.linux_user, g.ended,
                     login.user_id if (login := s.get(NodeLogin, (g.server, g.linux_user))) else None)
                    for g in s.scalars(select(NodeGrant))]
        return [(server, cluster, name) for server, cluster, name, ended, user in rows
                if ended or user is None or not keep(user, cluster)]

    async def reconcile(self, keep: Callable[[str, str], bool]) -> None:
        for server, cluster, name in self._to_end(keep):
            await self._try((cluster, name), self._end(server, cluster, name, keep))
        with self.db.session() as s:
            granted = {(g.server, g.linux_user) for g in s.scalars(select(NodeGrant))}
            gone = [(x.server, x.linux_user) for x in s.scalars(select(NodeLogin).where(
                NodeLogin.user_id.is_(None), NodeLogin.retired.is_(False)))]
        for server, name in gone:
            if (server, name) not in granted:
                await self._try((server, name), self._retire(server, name))

    async def _try(self, key: tuple[str, str], work: Any) -> None:
        failures, not_before = self._retry.get(key, (0, 0.0))
        if time.monotonic() < not_before:
            work.close()
            return
        try:
            await work
            self._retry.pop(key, None)
        except Exception as e:  # noqa: BLE001 - e.g. the cloud server is stopped: tried again
            self._retry[key] = (failures + 1, time.monotonic() + min(60 * 2**failures, 600))
            log.warning("ending the node account %s (%s) failed, will retry: %s", key[1], key[0], str(e)[:300])

    async def _end(self, server: str, cluster: str, name: str, keep: Callable[[str, str], bool]) -> None:
        async with self._lock(server):
            if (server, cluster, name) not in self._to_end(keep):  # given again meanwhile
                return
            remote = self.cloud.node_accounts(cluster)
            if remote is not None:  # None: the cluster is gone, and its permissions with it
                await remote.end(name)
            with self.db.session() as s:
                s.execute(delete(NodeGrant).where(NodeGrant.cluster == cluster, NodeGrant.linux_user == name))
                s.execute(delete(TerminalAccount).where(TerminalAccount.cluster == cluster,
                                                        TerminalAccount.linux_user == name))
                s.commit()
        log.info("node account %s ended on %s", name, cluster)

    async def _retire(self, server: str, name: str) -> None:
        async with self._lock(server):
            remote = self.cloud.server_accounts(server)
            if remote is None:
                return
            await remote.retire(name)
            with self.db.session() as s:
                s.get(NodeLogin, (server, name)).retired = True
                s.commit()
        log.info("node account %s retired on %s", name, server)
