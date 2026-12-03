"""studies and trials; runs and chats link to them; v0.1.0 label-prefix studies imported

Revision ID: 0002
Revises: 0001

v0.1.0 had no study records: `submit_study` labelled runs "<prefix> D01 ..." and
"<prefix> baseline". Each owner/product/prefix group of two or more such runs becomes a study with
one trial of kind "import". Deleting an imported study only unlinks its runs.
"""

import json
import re
import uuid
from datetime import UTC, datetime

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None

LEGACY = re.compile(r"^(?P<prefix>.+?) (?:D\d{2,}\b.*|baseline\b.*)$")


def upgrade() -> None:
    op.create_table(
        "studies",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("owner_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("product", sa.String(50), nullable=False),
        sa.Column("objectives", sa.JSON(), nullable=False),
        sa.Column("baseline_run_id", sa.String(32), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("budget", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_studies_owner_id", "studies", ["owner_id"])
    op.create_index("ix_studies_product", "studies", ["product"])
    op.create_table(
        "trials",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("study_id", sa.String(32), nullable=False),
        sa.Column("parent_trial_id", sa.String(32), nullable=True),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("label", sa.String(200), nullable=False),
        sa.Column("spec", sa.JSON(), nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("chat_session_id", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_trials_study_id", "trials", ["study_id"])
    with op.batch_alter_table("runs") as b:
        b.add_column(sa.Column("study_id", sa.String(32), nullable=True))
        b.add_column(sa.Column("trial_id", sa.String(32), nullable=True))
        b.create_index("ix_runs_study_id", ["study_id"])
        b.create_index("ix_runs_trial_id", ["trial_id"])
    with op.batch_alter_table("chat_sessions") as b:
        b.add_column(sa.Column("study_id", sa.String(32), nullable=True))
        b.create_index("ix_chat_sessions_study_id", ["study_id"])
    _import_legacy(op.get_bind())


def _import_legacy(conn) -> None:
    rows = conn.execute(sa.text(
        "SELECT id, owner_id, product, label, params, created_at FROM runs ORDER BY created_at")).all()
    groups: dict[tuple[str, str, str], list] = {}
    for r in rows:
        if m := LEGACY.match(r.label):
            groups.setdefault((r.owner_id, r.product, m["prefix"]), []).append(r)
    now = datetime.now(UTC)
    for (owner, product, prefix), runs in groups.items():
        if len(runs) < 2:
            continue
        study_id, trial_id = uuid.uuid4().hex[:12], uuid.uuid4().hex[:12]
        base = next((r for r in runs if re.search(r"\bbaseline\b", r.label, re.IGNORECASE)), None)
        created = runs[0].created_at or now
        conn.execute(sa.text(
            "INSERT INTO studies (id, owner_id, name, product, objectives, baseline_run_id, "
            "description, status, budget, created_at, updated_at) VALUES (:id, :owner, :name, "
            ":product, '[]', :base, :desc, 'active', NULL, :created, :now)"),
            {"id": study_id, "owner": owner, "name": prefix, "product": product,
             "base": base.id if base else None, "created": created, "now": now,
             "desc": "Imported from the run labels of v0.1.0."})
        conn.execute(sa.text(
            "INSERT INTO trials (id, study_id, parent_trial_id, seq, kind, label, spec, note, "
            "chat_session_id, created_at) VALUES (:id, :study, NULL, 1, 'import', :label, "
            ":spec, '', NULL, :created)"),
            {"id": trial_id, "study": study_id, "label": f"T1 import: {prefix}", "created": created,
             "spec": json.dumps({"label_prefix": prefix})})
        for r in runs:
            conn.execute(sa.text("UPDATE runs SET study_id = :s, trial_id = :t WHERE id = :id"),
                         {"s": study_id, "t": trial_id, "id": r.id})


def downgrade() -> None:
    with op.batch_alter_table("chat_sessions") as b:
        b.drop_index("ix_chat_sessions_study_id")
        b.drop_column("study_id")
    with op.batch_alter_table("runs") as b:
        b.drop_index("ix_runs_trial_id")
        b.drop_index("ix_runs_study_id")
        b.drop_column("trial_id")
        b.drop_column("study_id")
    op.drop_table("trials")
    op.drop_table("studies")
