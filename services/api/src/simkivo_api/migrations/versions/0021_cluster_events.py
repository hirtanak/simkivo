"""cluster_events: changes seen by the cluster monitor

Revision ID: 0021
Revises: 0020
"""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cluster_events",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("cluster", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("detail", sa.JSON(), nullable=False),
    )
    op.create_index("ix_cluster_events_ts", "cluster_events", ["ts"])
    op.create_index("ix_cluster_events_cluster", "cluster_events", ["cluster"])


def downgrade() -> None:
    op.drop_index("ix_cluster_events_cluster", "cluster_events")
    op.drop_index("ix_cluster_events_ts", "cluster_events")
    op.drop_table("cluster_events")
