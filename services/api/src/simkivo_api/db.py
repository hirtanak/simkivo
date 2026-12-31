"""Run records. SQLite for the personal setup; the schema already carries owner_id for multi-user.

The schema is owned by the Alembic revisions in `migrations/` (see `migrate.py`): a model change
here needs a new revision, which `test_migrations` checks.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    create_engine,
    or_,
    select,
)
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
    # building | submitting | QUEUED (Simkivo's limit) | PENDING | CONFIGURING | RUNNING | fetching |
    # COMPLETED | FAILED ...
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
    # design study and trial (batch) this run belongs to, if any
    study_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    trial_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    # scheduler wall-clock limit for this run (None = the product default)
    walltime: Mapped[str | None] = mapped_column(String(20), nullable=True)
    # why it failed, when known: walltime | memory | node_fail | preempted | nodes | unsatisfiable;
    # ERROR: lost (the cluster stopped answering) | fetch (the results could not be copied)
    failure: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # a retry (fresh case) or resume (same job directory, from the last checkpoint) of this run
    restart_of: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    restart_mode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # shown while the run waits, e.g. cloud nodes whose software setup keeps failing
    notice: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # cluster "auto": how it was chosen ({requested, chosen, candidates, excluded}); None = named
    placement: Mapped[dict | None] = mapped_column(JSON, nullable=True)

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

    def list(self, owner_id: str | None, product: str | None = None, limit: int = 200,
             study_id: str | None = None, trial_id: str | None = None) -> list[Run]:
        """owner_id None: everyone's (only with study_id: a study's runs, whoever ran them)."""
        if owner_id is None and not study_id:
            raise ValueError("listing everyone's runs needs a study")
        with self.session() as s:
            q = select(Run)
            if owner_id is not None:
                q = q.where(Run.owner_id == owner_id)
            if product:
                q = q.where(Run.product == product)
            if study_id:
                q = q.where(Run.study_id == study_id)
            if trial_id:
                q = q.where(Run.trial_id == trial_id)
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
    # LLM provider kind (ollama | anthropic); fixed for the chat's lifetime
    provider: Mapped[str] = mapped_column(String(20), default="ollama", server_default="ollama")
    messages: Mapped[list] = mapped_column(JSON, default=list)
    # tool calls waiting for the user's approval: {"calls": [...]} or None
    pending: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # idle | thinking | waiting_approval | error
    status: Mapped[str] = mapped_column(String(20), default="idle")
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    study_id: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)
    # a study's chat its owner opened to the study's readers (they read it, only the owner writes)
    shared: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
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

    def create(self, owner: str, model: str, study_id: str | None = None,
               provider: str = "ollama") -> ChatSession:
        with self.db.session() as s:
            c = ChatSession(owner_id=owner, model=model, messages=[], usage={}, study_id=study_id,
                            provider=provider)
            s.add(c)
            s.commit()
            s.refresh(c)
            return c

    def get(self, chat_id: str) -> ChatSession | None:
        with self.db.session() as s:
            return s.get(ChatSession, chat_id)

    def list(self, owner: str, limit: int = 50, study_id: str | None = None,
             with_shared: bool = False) -> list[ChatSession]:
        """The user's chats; with_shared (and a study): also the study's chats others shared."""
        with self.db.session() as s:
            mine = ChatSession.owner_id == owner
            q = select(ChatSession).where(or_(mine, ChatSession.shared.is_(True)) if with_shared else mine)
            if study_id:
                q = q.where(ChatSession.study_id == study_id)
            q = q.order_by(ChatSession.updated_at.desc()).limit(limit)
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


def _iso(d: dict[str, Any]) -> dict[str, Any]:
    for k in ("created_at", "updated_at"):
        v = d.get(k)
        if isinstance(v, datetime):
            d[k] = (v if v.tzinfo else v.replace(tzinfo=UTC)).isoformat()
    return d


class Study(Base):
    """A design task (one product, one or two objectives) holding trials and runs."""

    __tablename__ = "studies"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    owner_id: Mapped[str] = mapped_column(String(64), index=True, default="local")
    name: Mapped[str] = mapped_column(String(200))
    product: Mapped[str] = mapped_column(String(50), index=True)
    # KPI keys to optimise, most important first; directions come from the product
    objectives: Mapped[list] = mapped_column(JSON, default=list)
    # the objectives are the product's defaults of the day they were stored, not a user's choice
    objectives_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    baseline_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    description: Mapped[str] = mapped_column(Text, default="")
    # active | done | archived
    status: Mapped[str] = mapped_column(String(20), default="active")
    # spending limit, e.g. {"core_hours": 500} (enforced when trials are submitted)
    budget: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # limits on result KPIs, e.g. [{"kpi": "max_stress_mpa", "op": "<=", "value": 200}]
    constraints: Mapped[list | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now,
                                                 onupdate=_now)

    def to_dict(self) -> dict[str, Any]:
        return _iso({c.name: getattr(self, c.name) for c in self.__table__.columns})


class StudyMember(Base):
    """Who else may see (viewer) or extend (editor) a study: a user or a group."""

    __tablename__ = "study_members"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    study_id: Mapped[str] = mapped_column(String(32), index=True)
    principal_type: Mapped[str] = mapped_column(String(10))  # user | group
    principal: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(10))  # viewer | editor
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    def to_dict(self) -> dict[str, Any]:
        return {"type": self.principal_type, "principal": self.principal, "role": self.role}


class AuditEvent(Base):
    """Who did what, when, through which channel, and how it ended (kept for
    SIMKIVO_AUDIT_RETENTION_DAYS)."""

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    actor: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    via: Mapped[str] = mapped_column(String(10), default="web")  # web | token | mcp | chat | cli
    action: Mapped[str] = mapped_column(String(60), index=True)  # e.g. run.cancel
    target_type: Mapped[str | None] = mapped_column(String(30), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    outcome: Mapped[str] = mapped_column(String(10), default="ok")  # ok | denied | failed
    status: Mapped[int | None] = mapped_column(Integer, nullable=True)  # HTTP status
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    client: Mapped[str | None] = mapped_column(String(64), nullable=True)
    request_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        d = {c.name: getattr(self, c.name) for c in self.__table__.columns}
        ts = d["ts"]
        d["ts"] = (ts if ts.tzinfo else ts.replace(tzinfo=UTC)).isoformat()
        return d


class ApiToken(Base):
    """A personal access token for scripts and MCP clients: `skv_<id>_<secret>`; only the
    secret's SHA-256 is stored."""

    __tablename__ = "api_tokens"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    name: Mapped[str] = mapped_column(String(100))
    secret_hash: Mapped[str] = mapped_column(String(64))
    scopes: Mapped[list] = mapped_column(JSON, default=list)  # read | write | admin
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        d = {c.name: getattr(self, c.name) for c in self.__table__.columns if c.name != "secret_hash"}
        for k in ("created_at", "expires_at", "last_used_at", "revoked_at"):
            v = d[k]
            d[k] = (v if v.tzinfo else v.replace(tzinfo=UTC)).isoformat() if v else None
        return d


class ClusterEvent(Base):
    """A change the cluster monitor saw: the cluster stopped answering or answers again, usable
    nodes came or went, solvers were installed (kept for 30 days)."""

    __tablename__ = "cluster_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    cluster: Mapped[str] = mapped_column(String(64), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # first_reading | status | nodes | solvers | moved
    detail: Mapped[dict] = mapped_column(JSON, default=dict)

    def to_dict(self) -> dict[str, Any]:
        ts = self.ts
        return {"id": self.id, "ts": (ts if ts.tzinfo else ts.replace(tzinfo=UTC)).isoformat(),
                "cluster": self.cluster, "kind": self.kind, "detail": self.detail}


class LlmUsage(Base):
    """One LLM call: tokens, cost and latency (kept when the chat is deleted)."""

    __tablename__ = "llm_usage"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    chat_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    provider: Mapped[str] = mapped_column(String(20))
    model: Mapped[str] = mapped_column(String(100))
    input_tokens: Mapped[int] = mapped_column(Integer, default=0)
    output_tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)


class Trial(Base):
    """One batch of runs inside a study (a DOE, hand-picked designs, or a refinement of an
    earlier trial, which is then its parent)."""

    __tablename__ = "trials"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    study_id: Mapped[str] = mapped_column(String(32), index=True)
    parent_trial_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    seq: Mapped[int] = mapped_column(Integer, default=1)  # T1, T2, ... within the study
    # doe | manual | refine | import
    kind: Mapped[str] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(String(200), default="")
    # what was asked for: ranges/n/seed, the design list, refinement settings, cluster ...
    spec: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    chat_session_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    def to_dict(self) -> dict[str, Any]:
        return _iso({c.name: getattr(self, c.name) for c in self.__table__.columns})


class Surrogate(Base):
    """A model of a study's KPIs fitted to its completed runs (surrogate.py); the fitted model
    itself is a file, `<data>/surrogates/<id>.npz`."""

    __tablename__ = "surrogates"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    study_id: Mapped[str] = mapped_column(String(32), index=True)
    owner_id: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(10))  # gp | nn
    # training | ready | failed
    status: Mapped[str] = mapped_column(String(20), default="training")
    inputs: Mapped[list] = mapped_column(JSON, default=list)  # parameter keys
    ranges: Mapped[dict] = mapped_column(JSON, default=dict)  # parameter -> [lo, hi]
    outputs: Mapped[list] = mapped_column(JSON, default=list)  # KPI keys, objectives first
    objectives: Mapped[list] = mapped_column(JSON, default=list)
    training_run_ids: Mapped[list] = mapped_column(JSON, default=list)
    # {"options", "fixed": {parameter that is no input: value}, "x": the scaled inputs, "left_out":
    # see Studies.left_out}, kept because runs can be deleted; None: made before this was recorded
    trained_on: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # per KPI {n, r2, rmse, err_pct}, from cross-validation
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    cv: Mapped[dict] = mapped_column(JSON, default=dict)  # run id -> {KPI: out-of-fold prediction}
    worker: Mapped[str] = mapped_column(String(100), default="")  # api | local | ssh:<host>
    device: Mapped[str] = mapped_column(String(100), default="")
    seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # while training: the worker's last report, e.g. {"epoch": 40, "epochs": 200, "loss": ...}
    progress: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def to_dict(self) -> dict[str, Any]:
        return _iso({c.name: getattr(self, c.name) for c in self.__table__.columns})


class TrajectoryProgram(Base):
    """An imported trajectory program (an AutoSim simulator) of a study (programs.py). Its code is
    stored, never run in the API; the state that `fit` leaves is the file
    `<data>/programs/<id>/state.json`, the training data `<data>/programs/<id>/train/`."""

    __tablename__ = "trajectory_programs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True,
                                    default=lambda: uuid.uuid4().hex[:12])
    study_id: Mapped[str] = mapped_column(String(32), index=True)
    owner_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(200))
    source: Mapped[str] = mapped_column(String(200), default="")  # e.g. the AutoSim version id
    code: Mapped[str] = mapped_column(Text)
    code_sha256: Mapped[str] = mapped_column(String(64))
    # imported | rejected (static check) | fitting | evaluated | enabled | failed
    status: Mapped[str] = mapped_column(String(20), default="imported")
    static_check: Mapped[dict] = mapped_column(JSON, default=dict)  # {ok, errors, imports}
    # product, fields, scalars (names in the order the program reads them), dt, window, frames,
    # options of the load case, export settings
    input_spec: Mapped[dict] = mapped_column(JSON, default=dict)
    data_version: Mapped[str] = mapped_column(String(64), default="")  # arrays_sha256 of the export
    runtime: Mapped[dict] = mapped_column(JSON, default=dict)  # python / numpy / scipy of the worker
    state_sha256: Mapped[str] = mapped_column(String(64), default="")
    summary: Mapped[str | None] = mapped_column(Text, nullable=True)  # fit's text, if any
    # val / test / acceptance scores by group, the initial-frame and repeat checks
    validation: Mapped[dict] = mapped_column(JSON, default=dict)
    acceptance_studies: Mapped[list] = mapped_column(JSON, default=list)
    # {"groups": {group: {"enabled", "reason", ...}}, "ranges": {scalar: [lo, hi]}}
    scope: Mapped[dict] = mapped_column(JSON, default=dict)
    approval_sha256: Mapped[str] = mapped_column(String(64), default="")
    fit_approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enabled_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enabled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    def to_dict(self, code: bool = False) -> dict[str, Any]:
        d = _iso({c.name: getattr(self, c.name) for c in self.__table__.columns})
        if not code:
            d.pop("code")
        return d
