"""cluster_access and cluster_members: who may use and manage each cluster

Revision ID: 0015
Revises: 0014
"""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "cluster_access",
        sa.Column("cluster", sa.String(100), primary_key=True),
        sa.Column("restricted", sa.Boolean(), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "cluster_members",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("cluster", sa.String(100), nullable=False),
        sa.Column("principal_type", sa.String(10), nullable=False),
        sa.Column("principal", sa.String(200), nullable=False),
        sa.Column("role", sa.String(10), nullable=False),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_cluster_members_cluster", "cluster_members", ["cluster"])


def downgrade() -> None:
    op.drop_index("ix_cluster_members_cluster", "cluster_members")
    op.drop_table("cluster_members")
    op.drop_table("cluster_access")
