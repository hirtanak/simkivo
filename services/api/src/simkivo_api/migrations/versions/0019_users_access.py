"""users: who gave the administrator role, disabled, last sign-in

Revision ID: 0019
Revises: 0018
"""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("users") as b:
        b.add_column(sa.Column("role_source", sa.String(10), nullable=False, server_default="manual"))
        b.add_column(sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True))
        b.add_column(sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True))
    # API tokens of single sign-on users pause some days after the last sign-in: count from now
    op.execute(sa.text("UPDATE users SET last_login_at = CURRENT_TIMESTAMP WHERE oidc_subject IS NOT NULL"))


def downgrade() -> None:
    with op.batch_alter_table("users") as b:
        for c in ("last_login_at", "disabled_at", "role_source"):
            b.drop_column(c)
