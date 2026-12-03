"""Run records. SQLite for the personal setup; the schema already carries owner_id for multi-user.

The schema is owned by the Alembic revisions in `migrations/` (see `migrate.py`): a model change
here needs a new revision, which `test_migrations` checks.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "ERROR"}


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Run(Base):
    __tablename__ = "runs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    owner_id: Mapped[str] = mapped_column(String(64), index=True, default="local")
    label: Mapped[str] = mapped_column(String(200), default="")
    product: Mapped[str] = mapped_column(String(50), index=True)
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    cluster: Mapped[str] = mapped_column(String(100))
    ntasks: Mapped[int] = mapped_column(Integer, default=4)
    # building | submitting | PENDING | CONFIGURING | RUNNING | fetching | COMPLETED | FAILED ...
    state: Mapped[str] = mapped_column(String(20), default="building", index=True)
    job_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    workdir: Mapped[str | None] = mapped_column(String(500), nullable=True)
    kpis: Mapped[dict] = mapped_column(JSON, default=dict)
    build_info: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now,
                                                 onupdate=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        return {c.name: getattr(self, c.name) for c in self.__table__.columns}

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL


class Database:
    def __init__(self, url: str) -> None:
        self.engine = create_engine(url, connect_args={"check_same_thread": False}
                                    if url.startswith("sqlite") else {})
        from .migrate import upgrade

        upgrade(self.engine)
        self.session = sessionmaker(self.engine, expire_on_commit=False)

    def get(self, run_id: str) -> Run | None:
        with self.session() as s:
            return s.get(Run, run_id)

    def add(self, run: Run) -> Run:
        with self.session() as s:
            s.add(run)
            s.commit()
            s.refresh(run)
            return run

    def update(self, run_id: str, **fields: Any) -> Run:
        with self.session() as s:
            run = s.get(Run, run_id)
            if run is None:
                raise KeyError(run_id)
            for k, v in fields.items():
                setattr(run, k, v)
            if fields.get("state") in TERMINAL and run.finished_at is None:
                run.finished_at = _now()
            s.commit()
            s.refresh(run)
            return run

    def list(self, owner_id: str, product: str | None = None, limit: int = 200) -> list[Run]:
        with self.session() as s:
            q = select(Run).where(Run.owner_id == owner_id)
            if product:
                q = q.where(Run.product == product)
            return list(s.scalars(q.order_by(Run.created_at.desc()).limit(limit)))

    def active(self) -> list[Run]:
        with self.session() as s:
            return list(s.scalars(select(Run).where(Run.state.not_in(TERMINAL))))

    def delete(self, run_id: str) -> None:
        with self.session() as s:
            run = s.get(Run, run_id)
            if run is not None:
                s.delete(run)
                s.commit()


def session_scope(db: Database) -> Session:
    return db.session()


class ChatSession(Base):
    """A conversation. `messages` holds provider-neutral dicts (role, content, tool_calls, ...)."""

    __tablename__ = "chat_sessions"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    owner_id: Mapped[str] = mapped_column(String(64), index=True, default="local")
    title: Mapped[str] = mapped_column(String(200), default="New chat")
    model: Mapped[str] = mapped_column(String(100), default="")
    messages: Mapped[list] = mapped_column(JSON, default=list)
    # tool calls waiting for the user's approval: {"calls": [...]} or None
    pending: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # idle | thinking | waiting_approval | error
    status: Mapped[str] = mapped_column(String(20), default="idle")
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now,
                                                 onupdate=_now)

    def to_dict(self) -> dict[str, Any]:
        d = {c.name: getattr(self, c.name) for c in self.__table__.columns}
        for k in ("created_at", "updated_at"):
            v = d[k]
            if v is not None and v.tzinfo is None:
                v = v.replace(tzinfo=UTC)
            d[k] = v.isoformat() if v else None
        return d


class ChatStore:
    def __init__(self, db: Database) -> None:
        self.db = db

    def create(self, owner: str, model: str) -> ChatSession:
        with self.db.session() as s:
            c = ChatSession(owner_id=owner, model=model, messages=[], usage={})
            s.add(c)
            s.commit()
            s.refresh(c)
            return c

    def get(self, chat_id: str) -> ChatSession | None:
        with self.db.session() as s:
            return s.get(ChatSession, chat_id)

    def list(self, owner: str, limit: int = 50) -> list[ChatSession]:
        with self.db.session() as s:
            q = (select(ChatSession).where(ChatSession.owner_id == owner)
                 .order_by(ChatSession.updated_at.desc()).limit(limit))
            return list(s.scalars(q))

    def all_with_status(self, status: str) -> list[ChatSession]:
        with self.db.session() as s:
            return list(s.scalars(select(ChatSession).where(ChatSession.status == status)))

    def update(self, chat_id: str, **fields: Any) -> ChatSession:
        with self.db.session() as s:
            c = s.get(ChatSession, chat_id)
            if c is None:
                raise KeyError(chat_id)
            for k, v in fields.items():
                setattr(c, k, v)
            s.commit()
            s.refresh(c)
            return c

    def delete(self, chat_id: str) -> None:
        with self.db.session() as s:
            c = s.get(ChatSession, chat_id)
            if c is not None:
                s.delete(c)
                s.commit()
