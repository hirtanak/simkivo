"""Browser terminal: an SSH shell on a cloud cluster's scheduler (or a running job's first
compute node), carried over a WebSocket.

The terminal hands its user the cluster's shared SSH identity (on CycleCloud the admin user,
who can sudo), so it is off unless SIMKIVO_TERMINAL=on, and only the logins listed in
SIMKIVO_TERMINAL_USERS may open one. A session starts with a one-time ticket (a POST that needs
the CSRF header, 30 s), then the WebSocket checks the session cookie, the ticket and the Origin.
Every session is recorded: who, where, when, how it ended (table terminal_sessions) and,
unless SIMKIVO_TERMINAL_RECORD_DAYS=0, the input and output as an asciicast v2 file under
var/terminal/ (owner-only, deleted after that many days).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import secrets
import shlex
import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from simkivo_scheduler import JobState
from simkivo_scheduler.config import SSHTransportConfig
from simkivo_scheduler.transport import SSHTransport, TransportError
from sqlalchemy import DateTime, Integer, String, select
from sqlalchemy.orm import Mapped, mapped_column
from starlette.websockets import WebSocket, WebSocketDisconnect

from .db import Base, Database

log = logging.getLogger(__name__)

TICKET_S = 30
TOKEN_CHECK_S = 30  # how often an open terminal re-checks that its login is still valid


def _now() -> datetime:
    return datetime.now(UTC)


class TerminalSession(Base):
    __tablename__ = "terminal_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    owner_id: Mapped[str] = mapped_column(String(64), index=True)
    cluster: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    node: Mapped[str] = mapped_column(String(100))  # "scheduler" or a compute node's name
    host: Mapped[str] = mapped_column(String(100))
    client_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(100), nullable=True)
    bytes_in: Mapped[int] = mapped_column(Integer, default=0)
    bytes_out: Mapped[int] = mapped_column(Integer, default=0)
    recording: Mapped[str | None] = mapped_column(String(200), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        def iso(v):
            return None if v is None else (v if v.tzinfo else v.replace(tzinfo=UTC)).isoformat()
        return {"id": self.id, "owner_id": self.owner_id, "cluster": self.cluster,
                "run_id": self.run_id, "node": self.node, "host": self.host,
                "client_ip": self.client_ip, "started_at": iso(self.started_at),
                "ended_at": iso(self.ended_at), "end_reason": self.end_reason,
                "bytes_in": self.bytes_in, "bytes_out": self.bytes_out,
                "recorded": bool(self.recording)}


@dataclass
class Settings:
    enabled: bool = False
    users: frozenset[str] = frozenset()
    idle_s: float = 30 * 60
    max_s: float = 8 * 3600
    per_user: int = 3
    total: int = 10
    record_days: int = 30
    scope: str = "cloud"  # cloud: clusters Simkivo created in a cloud; all: any SSH cluster

    @classmethod
    def from_env(cls, env: dict[str, str] | None = None) -> Settings:
        e = os.environ if env is None else env
        return cls(
            enabled=e.get("SIMKIVO_TERMINAL", "off").lower() in ("on", "1", "true", "yes"),
            users=frozenset(u.strip() for u in e.get("SIMKIVO_TERMINAL_USERS", "").split(",")
                            if u.strip()),
            idle_s=float(e.get("SIMKIVO_TERMINAL_IDLE_MIN", "30")) * 60,
            max_s=float(e.get("SIMKIVO_TERMINAL_MAX_HOURS", "8")) * 3600,
            record_days=int(e.get("SIMKIVO_TERMINAL_RECORD_DAYS", "30")),
            scope=e.get("SIMKIVO_TERMINAL_SCOPE", "cloud"))


class TerminalError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Target:
    user: str
    cluster: str
    run_id: str | None
    node: str  # "scheduler" or the compute node's host name
    transport: SSHTransportConfig
    command: str | None  # None = login shell
    title: str
    expires: float = field(default_factory=lambda: time.monotonic() + TICKET_S)


class Recorder:
    """asciicast v2: a JSON header line, then [seconds, "o"|"i"|"r", data] per event."""

    def __init__(self, path: Path, cols: int, rows: int, title: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        self.f = os.fdopen(fd, "w", encoding="utf-8")
        self.t0 = time.monotonic()
        self.f.write(json.dumps({"version": 2, "width": cols, "height": rows,
                                 "timestamp": int(time.time()), "title": title}) + "\n")

    def event(self, kind: str, data: bytes | str) -> None:
        text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
        self.f.write(json.dumps([round(time.monotonic() - self.t0, 4), kind, text]) + "\n")

    def close(self) -> None:
        self.f.close()


class TerminalService:
    def __init__(self, db: Database, config, registry, runner, auth, data_dir: Path,
                 cloud=None, autostop=None, settings: Settings | None = None,
                 shell_factory=None) -> None:
        self.db, self.config, self.registry, self.runner = db, config, registry, runner
        self.auth, self.cloud, self.autostop = auth, cloud, autostop
        self.settings = settings or Settings.from_env()
        # (user, cluster) -> may the user use it (set by the app; None = everyone may)
        self.may_use: Any = None
        self.dir = data_dir / "terminal"
        self._tickets: dict[str, Target] = {}
        self._open: dict[str, tuple[str, str]] = {}  # session id -> (user, cluster)
        self._tasks: set[asyncio.Task] = set()
        # (transport config) -> SSHTransport; replaced in tests
        self._shell_factory = shell_factory or self._ssh
        with db.session() as s:  # an API restart ends whatever was open
            for t in s.scalars(select(TerminalSession).where(TerminalSession.ended_at.is_(None))):
                t.ended_at, t.end_reason = _now(), "the API restarted"
            s.commit()
        self.purge()

    # -- permission ----------------------------------------------------------------------

    def allowed(self, user: str) -> bool:
        return self.settings.enabled and user in self.settings.users

    def _may_use(self, user: str, cluster: str) -> bool:
        return self.may_use is None or self.may_use(user, cluster)

    def eligible(self, name: str) -> bool:
        cfg = self.config.clusters.get(name)
        if cfg is None or cfg.transport.type != "ssh":
            return False
        if self.settings.scope == "all":
            return True
        rec = self.registry.record(name)
        return cfg.provider == "cyclecloud" and rec is not None and bool(rec.cloud)

    def info(self, user: str) -> dict[str, Any]:
        ok = self.allowed(user)
        return {"enabled": ok,
                "clusters": [n for n in self.config.clusters
                             if self.eligible(n) and self._may_use(user, n)] if ok else [],
                # Kubernetes nodes are not for logins; their runs offer the submission host only
                "no_compute": [n for n, c in self.config.clusters.items() if c.scheduler == "kubernetes"],
                "record_days": self.settings.record_days,
                "idle_minutes": self.settings.idle_s / 60, "max_hours": self.settings.max_s / 3600,
                "open": sum(1 for u, _ in self._open.values() if u == user)}

    def open_counts(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for _, c in self._open.values():
            out[c] = out.get(c, 0) + 1
        return out

    # -- tickets -------------------------------------------------------------------------

    async def ticket(self, user: str, cluster: str, run_id: str | None = None,
                     node: str = "scheduler") -> dict[str, Any]:
        if not self.allowed(user):
            raise TerminalError(403, "the terminal is not enabled for this login")
        if not self.eligible(cluster) or not self._may_use(user, cluster):
            raise TerminalError(404, f"no terminal for cluster {cluster!r}")
        self._limits(user)
        cfg = self.config.clusters[cluster]
        if cfg.provider != "onprem":
            await self._ensure_up(cluster)
        target = cfg.transport
        command, title = None, cluster
        if run_id:
            run = self.runner.db.get(run_id) if run_id else None
            if run is None or run.owner_id != user or run.cluster != cluster:
                raise TerminalError(404, "run not found")
            title = f"{cluster} · {run.label or run.id}"
            if run.workdir:
                wd = shlex.quote(run.workdir)
                command = (f"cd {wd} 2>/dev/null || echo 'simkivo: the job directory "
                           f"{run.workdir} is gone; starting in your home directory'; "
                           'exec "${SHELL:-/bin/bash}" -l')
            if node == "compute":
                if run.state != JobState.RUNNING.value or not run.job_id:
                    raise TerminalError(409, "the run is not running: its compute nodes are gone")
                if cfg.scheduler == "kubernetes":
                    raise TerminalError(422, "compute nodes of a Kubernetes cluster have no login")
                target, node = await self._compute_node(cluster, run.job_id)
                title += f" · {node}"
        elif node != "scheduler":
            raise TerminalError(422, "a compute node needs a running run")
        token = secrets.token_urlsafe(32)
        self._expire()
        self._tickets[token] = Target(user, cluster, run_id, node, target, command, title)
        return {"ticket": token, "title": title, "node": node, "host": target.host,
                "user": target.user}

    def _expire(self) -> None:
        now = time.monotonic()
        for k in [k for k, t in self._tickets.items() if t.expires < now]:
            del self._tickets[k]

    def _limits(self, user: str) -> None:
        mine = sum(1 for u, _ in self._open.values() if u == user)
        if mine >= self.settings.per_user:
            raise TerminalError(429, f"you already have {mine} terminals open "
                                     f"(limit {self.settings.per_user})")
        if len(self._open) >= self.settings.total:
            raise TerminalError(429, f"{len(self._open)} terminals are open on this server "
                                     f"(limit {self.settings.total})")

    async def _ensure_up(self, cluster: str) -> None:
        try:
            state = (await self.runner.cluster(cluster).provider.detail()).get("state")
        except Exception as e:  # e.g. the CycleCloud VM is stopped
            raise TerminalError(409, str(e)[:300]) from e
        if state not in ("READY", "UNKNOWN", None):
            raise TerminalError(409, f"{cluster} is not running ({state}): start it on the "
                                     "Clusters page first")

    async def _compute_node(self, cluster: str, job_id: str) -> tuple[SSHTransportConfig, str]:
        c = self.runner.cluster(cluster)
        name = await c.adapter.head_node(job_id)
        if not name:
            raise TerminalError(409, "the job has no compute node yet")
        r = await c.transport.run(f"getent hosts {shlex.quote(name)} | awk '{{print $1}}' | head -1",
                                  check=False)
        ip = r.stdout.strip()
        if not ip:
            raise TerminalError(409, f"could not resolve the compute node {name}")
        sched = self.config.clusters[cluster].transport
        if self.cloud is not None:
            await self.cloud.trust_node(cluster, ip)
        return sched.model_copy(update={"host": ip}), name

    # -- the WebSocket -------------------------------------------------------------------

    @staticmethod
    def _ssh(t: SSHTransportConfig) -> SSHTransport:
        return SSHTransport(host=t.host, user=t.user, port=t.port, key_file=t.key_file,
                            jump_host=t.jump_host, known_hosts=t.known_hosts,
                            strict_host_key=t.strict_host_key)

    async def serve(self, ws: WebSocket, cookie_name: str) -> None:
        token = ws.cookies.get(cookie_name)
        user = self.auth.verify(token)
        origin, host = ws.headers.get("origin", ""), ws.headers.get("host", "")
        ticket = self._tickets.pop(ws.query_params.get("ticket", ""), None)
        if (user is None or ticket is None or ticket.user != user or ticket.expires < time.monotonic()
                or not origin or urlsplit(origin).netloc != host):
            await ws.close(code=4403, reason="not allowed")
            return
        try:
            self._limits(user)
        except TerminalError as e:
            await ws.close(code=4429, reason=str(e)[:120])
            return
        await ws.accept()
        cols, rows = 80, 24
        with contextlib.suppress(Exception):  # the first message may carry the size
            first = json.loads(await asyncio.wait_for(ws.receive_text(), 2))
            if first.get("type") == "resize":
                cols, rows = int(first["cols"]), int(first["rows"])

        with self.db.session() as s:
            rec = TerminalSession(owner_id=user, cluster=ticket.cluster, run_id=ticket.run_id,
                                  node=ticket.node, host=ticket.transport.host,
                                  client_ip=ws.headers.get("x-forwarded-for")
                                  or (ws.client.host if ws.client else None))
            s.add(rec)
            s.commit()
            sid = rec.id
        self._open[sid] = (user, ticket.cluster)
        log.info("terminal %s opened: %s on %s (%s, run %s)", sid, user, ticket.cluster,
                 ticket.node, ticket.run_id)
        recorder = None
        if self.settings.record_days > 0:
            path = self.dir / f"{sid}.cast"
            recorder = Recorder(path, cols, rows, f"{user}@{ticket.title}")
            with self.db.session() as s:
                s.get(TerminalSession, sid).recording = path.name
                s.commit()

        reason, stats = "closed", {"in": 0, "out": 0}
        shell = None
        try:
            await ws.send_text(json.dumps({"type": "status", "state": "connecting",
                                           "detail": f"{ticket.transport.user}@{ticket.transport.host}"
                                           + (f" via {ticket.transport.jump_host.rpartition('@')[2]}"
                                              if ticket.transport.jump_host else "")}))
            transport = self._shell_factory(ticket.transport)
            shell = await transport.open_shell(cols, rows, ticket.command)
            await ws.send_text(json.dumps({"type": "status", "state": "connected",
                                           "detail": ticket.title, "session": sid}))
            reason = await self._pump(ws, shell, recorder, user, token, ticket.cluster, stats)
        except TransportError as e:
            reason = f"connection failed: {e}"[:100]
            with contextlib.suppress(Exception):
                await ws.send_text(json.dumps({"type": "status", "state": "closed",
                                               "detail": str(e)[:300]}))
        finally:
            if shell is not None:
                with contextlib.suppress(Exception):
                    await shell.close()
            if recorder:
                recorder.close()
            self._open.pop(sid, None)
            with self.db.session() as s:
                t = s.get(TerminalSession, sid)
                t.ended_at, t.end_reason = _now(), reason[:100]
                t.bytes_in, t.bytes_out = stats["in"], stats["out"]
                s.commit()
            log.info("terminal %s closed (%s)", sid, reason)
            self.purge()
            with contextlib.suppress(Exception):
                await ws.send_text(json.dumps({"type": "status", "state": "closed", "detail": reason}))
                await ws.close()

    async def _pump(self, ws: WebSocket, shell, recorder, user, token, cluster, stats) -> str:
        loop = asyncio.get_running_loop()
        started = last_input = loop.time()
        ended: asyncio.Future[str] = loop.create_future()

        def end(why: str) -> None:
            if not ended.done():
                ended.set_result(why)

        async def from_shell() -> None:
            while True:
                data = await shell.read(65536)
                if not data:
                    return end("the shell ended")
                stats["out"] += len(data)
                if recorder:
                    recorder.event("o", data)
                await ws.send_bytes(data)  # waits while the browser is slow: back-pressure

        async def from_browser() -> None:
            nonlocal last_input
            while True:
                msg = await ws.receive()
                if msg["type"] == "websocket.disconnect":
                    return end("the browser closed the terminal")
                if msg.get("bytes"):
                    data = msg["bytes"]
                    last_input = loop.time()
                    stats["in"] += len(data)
                    if recorder:
                        recorder.event("i", data)
                    shell.write(data)
                elif msg.get("text"):
                    m = json.loads(msg["text"])
                    if m.get("type") == "resize":
                        cols, rows = max(int(m["cols"]), 1), max(int(m["rows"]), 1)
                        shell.resize(cols, rows)
                        if recorder:
                            recorder.event("r", f"{cols}x{rows}")
                    elif m.get("type") == "ping":
                        await ws.send_text(json.dumps({"type": "pong"}))
                    elif m.get("type") == "close":
                        return end("disconnected by the user")

        async def guard() -> None:
            warned = False
            while True:
                await asyncio.sleep(1 if self.settings.idle_s < 600 else 15)
                now = loop.time()
                if now - started >= self.settings.max_s:
                    return end(f"the {self.settings.max_s / 3600:g}-hour limit was reached")
                idle = now - last_input
                if idle >= self.settings.idle_s:
                    return end(f"idle for {self.settings.idle_s / 60:g} minutes")
                if idle >= self.settings.idle_s - 120 and not warned:
                    warned = True
                    await ws.send_text(json.dumps({"type": "status", "state": "idle_warning",
                                                   "detail": "closes in 2 minutes without input"}))
                elif idle < self.settings.idle_s - 120:
                    warned = False
                if self.auth.verify(token) != user:  # logged out, password changed, deleted
                    return end("the login ended")
                if self.autostop is not None:  # an open terminal keeps the cluster up
                    self.autostop.touch(cluster)

        tasks = [asyncio.create_task(c()) for c in (from_shell, from_browser, guard)]
        try:
            done, _ = await asyncio.wait([*tasks, ended], return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t is not ended and t.exception() and not ended.done():
                    e = t.exception()
                    end("the browser closed the terminal" if isinstance(e, WebSocketDisconnect)
                        else f"error: {type(e).__name__}")
            return await ended
        finally:
            for t in tasks:
                t.cancel()

    # -- audit ---------------------------------------------------------------------------

    def sessions(self, user: str, limit: int = 50) -> list[TerminalSession]:
        with self.db.session() as s:
            return list(s.scalars(select(TerminalSession).where(TerminalSession.owner_id == user)
                                  .order_by(TerminalSession.started_at.desc()).limit(limit)))

    def recording(self, user: str, sid: str) -> Path:
        with self.db.session() as s:
            t = s.get(TerminalSession, sid)
        if t is None or t.owner_id != user or not t.recording:
            raise TerminalError(404, "recording not found")
        path = self.dir / t.recording
        if not path.is_file():
            raise TerminalError(404, "the recording was deleted (older than the retention period)")
        return path

    def purge(self) -> int:
        """Delete recordings older than the retention period."""
        days = self.settings.record_days
        if days <= 0 or not self.dir.is_dir():
            return 0
        cutoff = time.time() - timedelta(days=days).total_seconds()
        n = 0
        for f in self.dir.glob("*.cast"):
            if f.stat().st_mtime < cutoff:
                f.unlink()
                n += 1
        return n
