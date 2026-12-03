"""runs: walltime override, failure reason, retry/resume link

Revision ID: 0003
Revises: 0002
"""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("runs") as b:
        b.add_column(sa.Column("walltime", sa.String(20), nullable=True))
        b.add_column(sa.Column("failure", sa.String(30), nullable=True))
        b.add_column(sa.Column("restart_of", sa.String(32), nullable=True))
        b.add_column(sa.Column("restart_mode", sa.String(10), nullable=True))
        b.create_index("ix_runs_restart_of", ["restart_of"])


def downgrade() -> None:
    with op.batch_alter_table("runs") as b:
        b.drop_index("ix_runs_restart_of")
        for c in ("restart_mode", "restart_of", "failure", "walltime"):
            b.drop_column(c)
