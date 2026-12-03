"""Schema migrations (Alembic), applied when the database is opened.

Revisions live in `simkivo_api/migrations/versions`. A database created by v0.1.0 has the tables
but no `alembic_version`; it is stamped with the baseline revision first, then upgraded. Before an
upgrade changes a file database, a copy is kept next to it (`simkivo.db.bak-<revision>`, or `.bak-v0.1.0`).

    uv run simkivo-api db current | upgrade | history
"""

from __future__ import annotations

import shutil
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, inspect

BASELINE = "0001"  # the v0.1.0 schema


def _config(engine: Engine) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", "simkivo_api:migrations")
    cfg.attributes["engine"] = engine
    return cfg


def head() -> str:
    return ScriptDirectory.from_config(_config(None)).get_current_head()  # type: ignore[arg-type]


def current(engine: Engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def _db_file(engine: Engine) -> Path | None:
    db = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or not db or db == ":memory:":
        return None
    p = Path(db)
    return p if p.is_file() else None


def upgrade(engine: Engine) -> str:
    """Bring the schema to the latest revision; returns it."""
    cfg = _config(engine)
    rev = current(engine)
    target = head()
    legacy = rev is None and inspect(engine).has_table("runs")  # v0.1.0 (made by create_all)
    if (rev is not None or legacy) and rev != target and (f := _db_file(engine)):
        bak = f.with_name(f"{f.name}.bak-{rev or 'v0.1.0'}")
        shutil.copy2(f, bak)
        bak.chmod(0o600)  # password hashes and sessions: owner only, whatever the original had
    if legacy:
        command.stamp(cfg, BASELINE)
        rev = BASELINE
    if rev != target:
        command.upgrade(cfg, "head")
    return target


def history() -> list[str]:
    script = ScriptDirectory.from_config(_config(None))  # type: ignore[arg-type]
    return [f"{r.revision} {r.doc}" for r in reversed(list(script.walk_revisions()))]
