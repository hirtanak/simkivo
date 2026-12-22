"""Browser terminals as each person's own Linux account.

A cluster's terminals open either as its shared account (the default) or, once an administrator
switches the cluster to personal accounts, as the account each person registered for it.

On a site's own cluster its administrators own those accounts and Simkivo creates none; on a cluster
Simkivo created in a cloud it makes them (node_logins.py). Simkivo makes one SSH key pair
per person (private half in var/terminal/keys/, owner-only, never returned by the API). The person
adds the public half to their own `authorized_keys`, and a connection test confirms the account.
Because every person has a key of their own, naming somebody else's account opens nothing.

Runs stay with the shared account. Opening a terminal in a run's directory lets its owner read it
(a POSIX ACL); they cannot change what Simkivo collects.
"""

from __future__ import annotations

import os
import re
import shlex
import threading
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import asyncssh
from simkivo_scheduler.adapters.base import shell_path
from simkivo_scheduler.config import SSHTransportConfig
from sqlalchemy import Boolean, DateTime, Integer, String, delete, select, update
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base, Database

# a leading letter: setfacl would read a number as a user id
LINUX_USER = re.compile(r"[A-Za-z_][A-Za-z0-9_.@-]{0,63}")


def _now() -> datetime:
    return datetime.now(UTC)


class TerminalAccount(Base):
    __tablename__ = "terminal_accounts"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    cluster: Mapped[str] = mapped_column(String(100), primary_key=True)
    linux_user: Mapped[str] = mapped_column(String(64))
    uid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TerminalKey(Base):
    __tablename__ = "terminal_keys"

    user_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    key_id: Mapped[str] = mapped_column(String(32))  # file name of the private key
    public_key: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TerminalCluster(Base):
    __tablename__ = "terminal_clusters"

    cluster: Mapped[str] = mapped_column(String(100), primary_key=True)
    personal: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_by: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class NodeLogin(Base):
    """A person's account on a cloud server's nodes, made by Simkivo. The row stays when the person
    is deleted (user_id None), so that nobody else ever gets the name, its UID and its home."""

    __tablename__ = "terminal_node_users"

    server: Mapped[str] = mapped_column(String(64), primary_key=True)
    linux_user: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    retired: Mapped[bool] = mapped_column(Boolean, default=False)  # the server dropped its key
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class NodeGrant(Base):
    """That account may (or might still) log in to one cluster's nodes."""

    __tablename__ = "terminal_node_grants"

    cluster: Mapped[str] = mapped_column(String(100), primary_key=True)
    linux_user: Mapped[str] = mapped_column(String(64), primary_key=True)
    server: Mapped[str] = mapped_column(String(64))
    ended: Mapped[bool] = mapped_column(Boolean, default=False)  # to be ended
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


def forget_user(session: Any, user: str) -> None:
    """A deleted user's accounts and key: a later user of the same name must not inherit them."""
    session.execute(delete(TerminalAccount).where(TerminalAccount.user_id == user))
    session.execute(delete(TerminalKey).where(TerminalKey.user_id == user))
    # the running API then ends these accounts on the clusters
    session.execute(update(NodeLogin).where(NodeLogin.user_id == user).values(user_id=None))


def grant_read_command(linux_user: str, workdir: str, workdir_root: str) -> str:
    """Shell command, run by the shared account: let `linux_user` read one job directory.

    The way there gets search permission only (names cannot be listed), and job directories that
    everyone could read (made by earlier versions) are closed first, as that permission would open them.
    Exit status: 0 done, 3 no setfacl, 4 the directory is gone, else the file system refused."""
    u, d = shlex.quote(linux_user), shlex.quote(workdir)
    return (f"u={u}; d={d}; "
            "command -v setfacl >/dev/null || exit 3; [ -d \"$d\" ] || exit 4; "
            f"find {shell_path(workdir_root)}/ -mindepth 1 -maxdepth 1 -type d -user \"$(id -un)\" "
            "-perm /007 -exec setfacl -m g::---,o::--- {} + || exit 5; "
            'setfacl -R -P -m "u:$u:rX" "$d" || exit 5; '
            'find "$d" -type d -exec setfacl -d -m "u:$u:rX" {} + || exit 5; '
            'p=$(dirname "$d"); while [ "$p" != / ] && [ -O "$p" ]; do '
            'setfacl -m "u:$u:--x" "$p" || exit 5; p=$(dirname "$p"); done')


class TerminalAccounts:
    def __init__(self, db: Database, config: Any, data_dir: Path) -> None:
        self.db, self.config = db, config
        self.keys = data_dir / "terminal" / "keys"
        self._lock = threading.Lock()
        self._purge_keys()

    # -- how a cluster's terminals open --------------------------------------------------

    def personal(self, cluster: str) -> bool:
        with self.db.session() as s:
            rec = s.get(TerminalCluster, cluster)
            return bool(rec and rec.personal)

    def set_personal(self, by: str, cluster: str, personal: bool) -> None:
        with self.db.session() as s:
            rec = s.get(TerminalCluster, cluster)
            if rec is None:
                s.add(TerminalCluster(cluster=cluster, personal=personal, updated_by=by))
            else:
                rec.personal, rec.updated_by = personal, by
            s.commit()

    def forget_cluster(self, cluster: str) -> None:
        with self.db.session() as s:
            s.execute(delete(TerminalAccount).where(TerminalAccount.cluster == cluster))
            s.execute(delete(TerminalCluster).where(TerminalCluster.cluster == cluster))
            s.execute(delete(NodeGrant).where(NodeGrant.cluster == cluster))
            s.commit()

    # -- a person's accounts -------------------------------------------------------------

    def get(self, user: str, cluster: str) -> TerminalAccount | None:
        with self.db.session() as s:
            return s.get(TerminalAccount, (user, cluster))

    def register(self, user: str, cluster: str, linux_user: str) -> TerminalAccount:
        """Name the person's account on the cluster; it opens after a successful test."""
        if not LINUX_USER.fullmatch(linux_user):
            raise ValueError("account names: letters, digits, '_', '.', '@' and '-', starting with a letter")
        if linux_user in ("root", self.config.clusters[cluster].transport.user):
            raise ValueError(f"{linux_user!r} is not a personal account; enter your own login on this cluster")
        self.public_key(user)
        with self.db.session() as s:
            acc = s.get(TerminalAccount, (user, cluster))
            if acc is None:
                acc = TerminalAccount(user_id=user, cluster=cluster, linux_user=linux_user)
                s.add(acc)
            elif acc.linux_user != linux_user:
                acc.linux_user, acc.uid, acc.verified_at = linux_user, None, None
            s.commit()
        return acc

    def verified(self, user: str, cluster: str, linux_user: str, uid: int) -> None:
        """The test logged in as `linux_user`: terminals may open with it from now on."""
        with self.db.session() as s:
            other = s.scalar(select(TerminalAccount).where(
                TerminalAccount.cluster == cluster, TerminalAccount.linux_user == linux_user,
                TerminalAccount.user_id != user, TerminalAccount.verified_at.is_not(None)))
            if other is not None:
                raise ValueError(f"{linux_user!r} is already in use by another Simkivo user")
            acc = s.get(TerminalAccount, (user, cluster))
            if acc is None or acc.linux_user != linux_user:
                raise ValueError("the account was changed during the test; test it again")
            acc.uid, acc.verified_at = uid, _now()
            s.commit()

    def remove(self, user: str, cluster: str) -> bool:
        with self.db.session() as s:
            n = s.execute(delete(TerminalAccount).where(TerminalAccount.user_id == user,
                                                        TerminalAccount.cluster == cluster)).rowcount
            s.commit()
        return bool(n)

    def transport(self, user: str, cluster: str) -> SSHTransportConfig | None:
        """The cluster's login host as the person's registered account, with their own key."""
        acc = self.get(user, cluster)
        shared = self.config.clusters[cluster].transport
        if acc is None or acc.linux_user == shared.user:  # the shared account may have changed since
            return None
        return shared.model_copy(update={"user": acc.linux_user, "key_file": str(self._key_file(user))})

    # -- keys ----------------------------------------------------------------------------

    def _key_file(self, user: str) -> Path:
        with self.db.session() as s:
            rec = s.get(TerminalKey, user)
        if rec is None:
            raise KeyError(f"no terminal key for {user!r}")
        return self.keys / rec.key_id

    def public_key(self, user: str) -> str:
        """The person's public key (made on first use)."""
        with self._lock, self.db.session() as s:
            rec = s.get(TerminalKey, user)
            if rec is not None and (self.keys / rec.key_id).is_file():
                return rec.public_key
            # no key yet, or its file was lost (a restored database): make one
            key = asyncssh.generate_private_key("ssh-ed25519")
            public = key.export_public_key().decode().strip()
            key_id = uuid.uuid4().hex
            self.keys.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.keys.mkdir(exist_ok=True, mode=0o700)
            fd = os.open(self.keys / key_id, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(key.export_private_key())
            if rec is None:
                s.add(TerminalKey(user_id=user, key_id=key_id, public_key=public))
            else:
                rec.key_id, rec.public_key, rec.created_at = key_id, public, _now()
                for acc in s.scalars(select(TerminalAccount).where(TerminalAccount.user_id == user)):
                    acc.verified_at = None
            s.commit()
            return public

    def authorized_keys_line(self, user: str) -> str:
        """For the person's ~/.ssh/authorized_keys: a terminal only, no forwarding."""
        return f"restrict,pty {self.public_key(user)} simkivo-terminal"

    def _purge_keys(self) -> None:
        """Delete the private keys of deleted users."""
        if not self.keys.is_dir():
            return
        with self.db.session() as s:
            known = set(s.scalars(select(TerminalKey.key_id)))
        for f in self.keys.iterdir():
            if f.name not in known:
                f.unlink()
