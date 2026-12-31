import sqlite3

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from simkivo_api import auth, cloud, clusters, migrate  # noqa: F401  (register their models)
from simkivo_api.db import Base, Database, Run
from sqlalchemy import create_engine

# Schema as v0.1.0 created it (Base.metadata.create_all), without alembic_version.
V010_SCHEMA = """
CREATE TABLE runs (id VARCHAR(32) NOT NULL, owner_id VARCHAR(64) NOT NULL,
  label VARCHAR(200) NOT NULL, product VARCHAR(50) NOT NULL, params JSON NOT NULL,
  options JSON NOT NULL, cluster VARCHAR(100) NOT NULL, ntasks INTEGER NOT NULL,
  state VARCHAR(20) NOT NULL, job_id VARCHAR(100), workdir VARCHAR(500), kpis JSON NOT NULL,
  build_info JSON NOT NULL, error TEXT, created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL, finished_at DATETIME, PRIMARY KEY (id));
CREATE INDEX ix_runs_state ON runs (state);
CREATE INDEX ix_runs_owner_id ON runs (owner_id);
CREATE INDEX ix_runs_product ON runs (product);
CREATE TABLE chat_sessions (id VARCHAR(32) NOT NULL, owner_id VARCHAR(64) NOT NULL,
  title VARCHAR(200) NOT NULL, model VARCHAR(100) NOT NULL, messages JSON NOT NULL,
  pending JSON, status VARCHAR(20) NOT NULL, usage JSON NOT NULL, created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL, PRIMARY KEY (id));
CREATE INDEX ix_chat_sessions_owner_id ON chat_sessions (owner_id);
CREATE TABLE users (id VARCHAR(64) NOT NULL, password_hash VARCHAR(300) NOT NULL,
  session_version INTEGER NOT NULL, created_at DATETIME NOT NULL, PRIMARY KEY (id));
INSERT INTO runs VALUES ('abc123', 'local', 'Screen D01', 'motorbike_screen', '{"tilt": 30}',
  '{}', 'dev', 4, 'COMPLETED', '7', '/w', '{"Cd": 0.41}', '{}', NULL,
  '2026-12-01 00:00:00', '2026-12-01 01:00:00', '2026-12-01 01:00:00');
"""


def _v010_db(path):
    with sqlite3.connect(path) as conn:
        conn.executescript(V010_SCHEMA)


def test_new_database_is_at_head(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'new.db'}")
    assert migrate.current(db.engine) == migrate.head()
    assert not list(tmp_path.glob("*.bak-*"))


def test_v010_database_is_stamped_and_keeps_data(tmp_path):
    path = tmp_path / "simkivo.db"
    _v010_db(path)
    db = Database(f"sqlite:///{path}")
    assert migrate.current(db.engine) == migrate.head()
    run = db.get("abc123")
    assert run is not None and run.kpis == {"Cd": 0.41} and run.params == {"tilt": 30}
    bak = tmp_path / "simkivo.db.bak-v0.1.0"
    assert bak.is_file() and bak.stat().st_mode & 0o777 == 0o600
    # opening again is a no-op
    Database(f"sqlite:///{path}")
    assert migrate.current(db.engine) == migrate.head()


def test_backup_before_upgrading_an_older_revision(tmp_path):
    path = tmp_path / "simkivo.db"
    _v010_db(path)
    engine = create_engine(f"sqlite:///{path}")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL)")
        conn.exec_driver_sql(f"INSERT INTO alembic_version VALUES ('{migrate.BASELINE}')")
    migrate.upgrade(engine)
    backups = list(tmp_path.glob("simkivo.db.bak-*"))
    assert (backups == [tmp_path / f"simkivo.db.bak-{migrate.BASELINE}"]) == (
        migrate.head() != migrate.BASELINE)


def test_models_match_migrations(tmp_path):
    """A model change without a matching revision fails here."""
    db = Database(f"sqlite:///{tmp_path / 'm.db'}")
    with db.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], diff
    assert Run.__tablename__ in Base.metadata.tables


def test_v010_label_prefix_studies_are_imported(tmp_path):
    path = tmp_path / "simkivo.db"
    _v010_db(path)
    with sqlite3.connect(path) as conn:
        for rid, label in [("s0", "Screen baseline (stock)"), ("s1", "Screen D01 L0.25 R25"),
                           ("s2", "Screen D02 L0.16 R28"), ("x1", "Plain t1.6"),
                           ("y1", "Lonely D01 x=1")]:
            conn.execute(
                "INSERT INTO runs VALUES (?, 'local', ?, 'motorbike_screen', '{}', '{}', 'dev', 4, "
                "'COMPLETED', NULL, NULL, '{}', '{}', NULL, '2026-12-02 00:00:00', "
                "'2026-12-02 00:00:00', NULL)", (rid, label))
    db = Database(f"sqlite:///{path}")
    with db.engine.connect() as conn:
        studies = conn.exec_driver_sql("SELECT id, name, product, baseline_run_id FROM studies").all()
        assert [(s.name, s.product, s.baseline_run_id) for s in studies] == [
            ("Screen", "motorbike_screen", "s0")]
        trial = conn.exec_driver_sql("SELECT id, kind, seq FROM trials").one()
        assert (trial.kind, trial.seq) == ("import", 1)
    ids = ("abc123", "s0", "s1", "s2", "x1", "y1")  # abc123 = "Screen D01" from V010_SCHEMA
    linked = {r: (db.get(r).study_id, db.get(r).trial_id) for r in ids}
    assert {linked[r] for r in ids[:4]} == {(studies[0].id, trial.id)}
    # no prefix, or a group of one: left alone
    assert linked["x1"] == linked["y1"] == (None, None)


def test_studies_keep_the_defaults_they_followed(tmp_path):
    from alembic import command

    engine = create_engine(f"sqlite:///{tmp_path / 's.db'}")
    cfg = migrate._config(engine)
    command.upgrade(cfg, "0022")
    with engine.begin() as conn:
        for sid, product, objectives in [("old", "crashbox", "[]"), ("null", "crashbox", "null"),
                                         ("own", "crashbox", '["mean_force_kN"]'), ("car", "ahmed", "[]")]:
            conn.exec_driver_sql(
                "INSERT INTO studies (id, owner_id, name, product, objectives, description, status, "
                "created_at, updated_at) VALUES (?, 'local', 'x', ?, ?, '', 'active', "
                "'2026-12-01 00:00:00', '2026-12-01 00:00:00')", (sid, product, objectives))
    command.upgrade(cfg, "head")
    db = Database(f"sqlite:///{tmp_path / 's.db'}")
    from simkivo_api.db import Study
    with db.session() as s:
        got = {i: (s.get(Study, i).objectives, s.get(Study, i).objectives_default)
               for i in ("old", "null", "own", "car")}
    legacy = (["absorbed_energy_J", "peak_force_kN"], True)
    assert got == {"old": legacy, "null": legacy, "own": (["mean_force_kN"], False), "car": (["Cd", "Cl"], True)}


def test_crash_runs_get_their_energy_ratios(tmp_path):
    import json

    from alembic import command

    engine = create_engine(f"sqlite:///{tmp_path / 'r.db'}")
    cfg = migrate._config(engine)
    command.upgrade(cfg, "0023")
    old = {"ok": {"absorbed_energy_J": 2460.0, "initial_kinetic_energy_J": 2500.0,
                  "final_impactor_velocity_ms": -1.0},
           "zero": {"absorbed_energy_J": 0.0, "initial_kinetic_energy_J": 0.0},
           "nan": {"absorbed_energy_J": float("nan"), "initial_kinetic_energy_J": 2500.0}, "none": {}}
    with engine.begin() as conn:
        for rid, kpis in old.items():
            conn.exec_driver_sql(
                "INSERT INTO runs (id, owner_id, label, product, params, options, cluster, ntasks, state, "
                "kpis, build_info, created_at, updated_at) VALUES (?, 'local', 'x', 'crashbox', '{}', ?, "
                "'dev', 4, 'COMPLETED', ?, '{}', '2026-12-01 00:00:00', '2026-12-01 00:00:00')",
                (rid, json.dumps({"load": {"velocity_ms": 10.0}}), json.dumps(kpis)))
    command.upgrade(cfg, "head")
    db = Database(f"sqlite:///{tmp_path / 'r.db'}")
    assert db.get("ok").kpis == {**old["ok"], "energy_absorption_ratio": 0.984, "residual_energy_ratio": 0.01,
                                  "crush_complete": 1}
    assert all(not {"energy_absorption_ratio", "residual_energy_ratio"} & set(db.get(r).kpis) for r in ("zero", "nan", "none"))


def test_crash_runs_whose_stored_speed_tells_get_crush_complete(tmp_path):
    import json

    from alembic import command

    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}")
    cfg = migrate._config(engine)
    command.upgrade(cfg, "0025")
    # 0 was rounded to three digits: the impactor may still move, so that run is left without a value
    speeds = {"rebound": -0.001, "moving": 0.001, "rounded": 0.0, "minus_zero": -0.0, "unknown": None}
    with engine.begin() as conn:
        for rid, v in speeds.items():
            conn.exec_driver_sql(
                "INSERT INTO runs (id, owner_id, label, product, params, options, cluster, ntasks, state, "
                "kpis, build_info, created_at, updated_at) VALUES (?, 'local', 'x', 'crashbox', '{}', '{}', "
                "'dev', 4, 'COMPLETED', ?, '{}', '2026-12-01 00:00:00', '2026-12-01 00:00:00')",
                (rid, json.dumps({"final_impactor_velocity_ms": v})))
    command.upgrade(cfg, "head")
    db = Database(f"sqlite:///{tmp_path / 'c.db'}")
    assert {r: db.get(r).kpis.get("crush_complete") for r in speeds} == {
        "rebound": 1, "moving": 0, "rounded": None, "minus_zero": None, "unknown": None}
