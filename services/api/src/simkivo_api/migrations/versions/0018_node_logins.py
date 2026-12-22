"""terminal_node_users, terminal_node_grants: personal terminal accounts that Simkivo makes on
the clusters it created in a cloud

Revision ID: 0018
Revises: 0017
"""

import sqlalchemy as sa
from alembic import op

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "terminal_node_users",
        sa.Column("server", sa.String(64), primary_key=True),
        sa.Column("linux_user", sa.String(64), primary_key=True),
        sa.Column("user_id", sa.String(64), nullable=True),
        sa.Column("retired", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "terminal_node_grants",
        sa.Column("cluster", sa.String(100), primary_key=True),
        sa.Column("linux_user", sa.String(64), primary_key=True),
        sa.Column("server", sa.String(64), nullable=False),
        sa.Column("ended", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("terminal_node_grants")
    op.drop_table("terminal_node_users")
