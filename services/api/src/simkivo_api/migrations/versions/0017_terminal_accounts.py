"""terminal_accounts, terminal_keys, terminal_clusters: browser terminals as each person's own
Linux account; terminal_sessions.linux_user: the account a session ran as

Revision ID: 0017
Revises: 0016
"""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "terminal_accounts",
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("cluster", sa.String(100), primary_key=True),
        sa.Column("linux_user", sa.String(64), nullable=False),
        sa.Column("uid", sa.Integer(), nullable=True),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "terminal_keys",
        sa.Column("user_id", sa.String(64), primary_key=True),
        sa.Column("key_id", sa.String(32), nullable=False),
        sa.Column("public_key", sa.String(200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "terminal_clusters",
        sa.Column("cluster", sa.String(100), primary_key=True),
        sa.Column("personal", sa.Boolean(), nullable=False),
        sa.Column("updated_by", sa.String(64), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.add_column("terminal_sessions", sa.Column("linux_user", sa.String(64), nullable=True))


def downgrade() -> None:
    op.drop_column("terminal_sessions", "linux_user")
    op.drop_table("terminal_clusters")
    op.drop_table("terminal_keys")
    op.drop_table("terminal_accounts")
